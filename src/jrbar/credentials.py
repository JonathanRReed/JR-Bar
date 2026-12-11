"""The one place this app reads another application's credential.

Every provider that needs a token comes through here, for three reasons.

**Prompting is a user-visible event.** Reading another application's Keychain
item raises a system dialog naming this app. A background refresh loop that
does that is indistinguishable from malware, and after the first "Deny" it
would ask again on the next tick, forever. A background read is allowed only
after an explicit user action recorded a successful read. An isolated reader
disables Keychain interaction before background access. A denial earns an
escalating cooldown that survives restarts.

**Secrets must not leak into diagnostics.** This module returns a secret to
its caller and does nothing else with it -- no logging, no error text, no
caching to disk, no inclusion in doctor output. Failures are reported as
codes, never as content.

**External credentials are read-only.** JR-Bar may copy a current access token
into its own Keychain-backed store, but it never refreshes or mutates the
credential owned by Claude Code. A single hardened read entry point can be
reviewed once. Ad-hoc reads and third-party Keychain writes cannot.
"""

from __future__ import annotations

import base64
import binascii
import json
import math
import os
import subprocess
import sys
import time
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Final

from .keychain_read import EXIT_INTERACTION_REQUIRED, EXIT_UNAVAILABLE
from .private_io import atomic_private_write, read_private_text

# `security` exits 128 when the user dismisses or denies the access dialog.
_SECURITY_USER_CANCELED = 128
#: One budget per kind of call, because they block on different things.
#: A dialog the user must answer legitimately takes seconds. A background
#: read is noninteractive and must also have a bounded process lifetime.
_SECURITY_PROMPT_TIMEOUT_SECONDS = 30.0
_SECURITY_BACKGROUND_TIMEOUT_SECONDS = 2.0
# A slower foreground success may have needed a one-time Allow dialog.
_SECURITY_QUIET_READ_SECONDS = 1.0
# Codex writes plain JSON; a real one is a few KB. Anything larger is not it.
CODEX_AUTH_MAX_BYTES = 256 * 1024

# A denial is an answer, not an error to retry. Back off hard, and remember
# across restarts -- re-prompting on every launch is how an app gets deleted.
_ACCESS_LOST_RETRY_SECONDS = 300.0

_COOLDOWN_SECONDS = (60.0 * 60.0, 24.0 * 60.0 * 60.0)


class CredentialOutcome(Enum):
    """Why a credential read ended the way it did. Never carries content."""

    OK = "ok"
    NOT_FOUND = "not_found"
    DENIED = "denied"
    COOLING_DOWN = "cooling_down"
    PROMPT_NOT_ALLOWED = "prompt_not_allowed"
    ACCESS_LOST = "access_lost"
    UNAVAILABLE = "unavailable"


@dataclass(frozen=True, slots=True)
class CredentialResult:
    """A read attempt. `secret` is populated only when outcome is OK."""

    outcome: CredentialOutcome
    secret: str | None = None
    retry_at: float | None = None

    def __repr__(self) -> str:  # pragma: no cover - defensive, but cheap
        # Never let a secret reach a traceback, a log line, or a test dump.
        held = "<redacted>" if self.secret is not None else "None"
        return f"CredentialResult(outcome={self.outcome.value}, secret={held})"

    @property
    def ok(self) -> bool:
        return self.outcome is CredentialOutcome.OK and self.secret is not None


@dataclass(frozen=True, slots=True)
class KeychainItem:
    service: str
    account: str | None = None


# Claude Code's own OAuth credential, written by `claude login`.
CLAUDE_CODE_KEYCHAIN = KeychainItem(service="Claude Code-credentials")


def _finite_timestamp(value: object) -> float | None:
    if type(value) not in {int, float}:
        return None
    try:
        stamp = float(value)
    except OverflowError:
        return None
    return stamp if math.isfinite(stamp) else None


def _positive_timestamp(value: object) -> float | None:
    stamp = _finite_timestamp(value)
    return stamp if stamp is not None and stamp > 0.0 else None


class KeychainConsentLedger:
    """Remembers denials so a refused prompt is not asked again on a timer."""

    def __init__(self, path: Path) -> None:
        self.path = Path(path)

    def _read(self) -> dict:
        try:
            payload = json.loads(read_private_text(self.path, max_bytes=64 * 1024))
        except (OSError, ValueError):
            return {}
        return payload if isinstance(payload, dict) else {}

    def retry_at(self, service: str, now: float) -> float | None:
        """When this service may be prompted for again, or None if now."""
        entry = self._read().get(service)
        if not isinstance(entry, dict):
            return None
        deadline = _finite_timestamp(entry.get("retry_at"))
        return deadline if deadline is not None and deadline > now else None

    def record_denial(self, service: str, now: float) -> float:
        payload = self._read()
        entry = payload.get(service)
        denials = 0
        if isinstance(entry, dict):
            try:
                denials = max(0, int(entry.get("denials", 0)))
            except (TypeError, ValueError):
                denials = 0
        index = min(denials, len(_COOLDOWN_SECONDS) - 1)
        deadline = now + _COOLDOWN_SECONDS[index]
        payload[service] = {"denials": denials + 1, "retry_at": deadline}
        try:
            atomic_private_write(self.path, json.dumps(payload, separators=(",", ":")))
        except OSError:
            pass
        return deadline

    def record_success(self, service: str, now: float, *, security: bool | None = None) -> None:
        """A read succeeded: retain permission for noninteractive attempts.

        Direct reads prohibit interaction at the operating-system API.
        For the system tool, True records a quick foreground success,
        False revokes its grant, and None preserves an existing grant.
        A denial or timed-out system-tool read clears both grants.
        """
        payload = self._read()
        old = payload.get(service, {})
        if not isinstance(old, dict):
            old = {}
        entry = {"granted_at": float(now)}
        security_stamp = (
            _positive_timestamp(old.get("security_granted_at"))
            if security is None
            else (float(now) if security else None)
        )
        if security_stamp is not None:
            entry["security_granted_at"] = security_stamp
        payload[service] = entry
        try:
            atomic_private_write(self.path, json.dumps(payload, separators=(",", ":")))
        except OSError:
            pass

    def standing_grant(self, service: str) -> bool:
        entry = self._read().get(service)
        if not isinstance(entry, dict):
            return False
        return _positive_timestamp(entry.get("granted_at")) is not None

    def security_grant(self, service: str) -> bool:
        entry = self._read().get(service, {})
        if not isinstance(entry, dict):
            return False
        return _positive_timestamp(entry.get("security_granted_at")) is not None

    def access_lost(self, service: str) -> bool:
        entry = self._read().get(service)
        return isinstance(entry, dict) and "access_lost_at" in entry

    def record_access_lost(self, service: str, now: float, *, revoke_security: bool = False) -> float:
        payload = self._read()
        old = payload.get(service, {})
        deadline = now + _ACCESS_LOST_RETRY_SECONDS
        entry = {"access_lost_at": float(now), "retry_at": deadline}
        # Losing the direct reader's ACL does not revoke the system tool.
        old_security = _positive_timestamp(old.get("security_granted_at")) if isinstance(old, dict) else None
        if not revoke_security and old_security is not None:
            entry["security_granted_at"] = old_security
        payload[service] = entry
        try:
            atomic_private_write(self.path, json.dumps(payload, separators=(",", ":")))
        except OSError:
            pass

        return deadline

    def clear(self, service: str) -> None:
        payload = self._read()
        if payload.pop(service, None) is None:
            return
        try:
            atomic_private_write(self.path, json.dumps(payload, separators=(",", ":")))
        except OSError:
            pass


def _run_keychain_reader(
    item: KeychainItem,
    *,
    timeout: float = _SECURITY_PROMPT_TIMEOUT_SECONDS,
    allow_prompt: bool,
) -> subprocess.CompletedProcess:
    # The frozen daemon supports -m too. Both paths use the same signed reader.
    arguments = [sys.executable, "-m", "jrbar.keychain_read", "--service", item.service]
    if item.account:
        arguments += ["--account", item.account]
    if allow_prompt:
        arguments.append("--allow-prompt")
    return subprocess.run(
        arguments,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )


def _run_security_reader(item: KeychainItem, *, timeout: float) -> subprocess.CompletedProcess:
    # Claude Code writes with this system tool. Its trust survives an item
    # replacement that removes the grant to our isolated direct reader.
    arguments = ["/usr/bin/security", "find-generic-password", "-s", item.service, "-w"]
    if item.account:
        arguments += ["-a", item.account]
    return subprocess.run(arguments, capture_output=True, text=True, timeout=timeout, check=False)


def _keychain_is_unlocked() -> bool:
    """Inspect lock status in an isolated process with interaction disabled."""
    try:
        result = subprocess.run(
            [sys.executable, "-m", "jrbar.keychain_read", "--check-unlocked"],
            capture_output=True, timeout=_SECURITY_BACKGROUND_TIMEOUT_SECONDS, check=False,
        )
        return result.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def read_keychain_secret(
    item: KeychainItem, *, allow_prompt: bool,
    ledger: KeychainConsentLedger | None = None, now: float | None = None,
    runner=None, security_runner=None,
) -> CredentialResult:
    """Read only after consent. Each reader needs its own foreground grant."""
    reference = time.time() if now is None else float(now)
    lost = ledger is not None and ledger.access_lost(item.service)
    if ledger is not None:
        retry_at = ledger.retry_at(item.service, reference)
        if retry_at is not None and not (allow_prompt and lost):
            outcome = CredentialOutcome.ACCESS_LOST if lost else CredentialOutcome.COOLING_DOWN
            return CredentialResult(outcome, retry_at=retry_at)
    security_granted = ledger is not None and ledger.security_grant(item.service)
    if not allow_prompt and not (ledger is not None and (
        ledger.standing_grant(item.service) or security_granted
    )):
        return CredentialResult(CredentialOutcome.ACCESS_LOST if lost else CredentialOutcome.PROMPT_NOT_ALLOWED)

    def denial():
        deadline = ledger.record_denial(item.service, reference) if ledger is not None else None
        return CredentialResult(CredentialOutcome.DENIED, retry_at=deadline)

    def access_lost(*, revoke_security: bool = False):
        deadline = ledger.record_access_lost(
            item.service, reference, revoke_security=revoke_security,
        ) if ledger is not None else None
        return CredentialResult(CredentialOutcome.ACCESS_LOST, retry_at=deadline)

    timeout = _SECURITY_PROMPT_TIMEOUT_SECONDS if allow_prompt else _SECURITY_BACKGROUND_TIMEOUT_SECONDS
    use_security = (item == CLAUDE_CODE_KEYCHAIN
                    and (runner is None or security_runner is not None)
                    and (allow_prompt or security_granted))
    if use_security:
        if not allow_prompt and not _keychain_is_unlocked():
            return access_lost()
        started = time.monotonic()
        try:
            completed = (security_runner or _run_security_reader)(item, timeout=timeout)
        except subprocess.TimeoutExpired:
            # A killed consent dialog is never followed by another reader.
            return denial() if allow_prompt else access_lost(revoke_security=True)
        except (OSError, subprocess.SubprocessError):
            return CredentialResult(CredentialOutcome.UNAVAILABLE) if allow_prompt else access_lost(revoke_security=True)
        if completed is not None:
            secret = (completed.stdout or "").strip()
            if completed.returncode == 0 and 0 < len(secret.encode("utf-8")) <= CODEX_AUTH_MAX_BYTES:
                if ledger is not None:
                    # Only a quick foreground read can arm the system tool.
                    # A slow read may have succeeded through one-time Allow.
                    security = time.monotonic() - started < _SECURITY_QUIET_READ_SECONDS if allow_prompt else None
                    ledger.record_success(item.service, reference, security=security)
                return CredentialResult(CredentialOutcome.OK, secret=secret)
            error = (completed.stderr or "").lower()
            if completed.returncode in (_SECURITY_USER_CANCELED, EXIT_INTERACTION_REQUIRED) or any(
                word in error for word in ("interaction", "user cancel", "user canceled", "user cancelled", "denied")
            ):
                return denial()
        # The tool may already have shown a dialog. Never try another reader.
        return CredentialResult(CredentialOutcome.NOT_FOUND) if allow_prompt else access_lost(revoke_security=True)
    try:
        completed = runner(item) if runner is not None else _run_keychain_reader(
            item, allow_prompt=allow_prompt, timeout=timeout,
        )
    except (OSError, subprocess.SubprocessError):
        return CredentialResult(CredentialOutcome.UNAVAILABLE)
    if completed.returncode == 0:
        secret = (completed.stdout or "").strip()
        if not secret or len(secret.encode("utf-8")) > CODEX_AUTH_MAX_BYTES:
            return CredentialResult(CredentialOutcome.NOT_FOUND)
        if ledger is not None:
            ledger.record_success(item.service, reference)
        return CredentialResult(CredentialOutcome.OK, secret=secret)
    if completed.returncode == EXIT_UNAVAILABLE:
        return CredentialResult(CredentialOutcome.UNAVAILABLE)
    if completed.returncode == EXIT_INTERACTION_REQUIRED and not allow_prompt:
        return access_lost()
    if completed.returncode in (_SECURITY_USER_CANCELED, EXIT_INTERACTION_REQUIRED):
        return denial()
    return CredentialResult(CredentialOutcome.NOT_FOUND)


@dataclass(frozen=True, slots=True)
class CodexTokens:
    access_token: str
    account_id: str | None
    refresh_token: str | None
    last_refresh: str | None
    #: ChatGPT plan word as OpenAI states it ("pro", "plus", "team",
    #: "business"), read from the id_token's own claims. Which Codex windows
    #: an account has follows from this: a Pro account's Codex limit is a
    #: weekly ceiling with no 5-hour window, a Plus account's has both.
    plan_type: str | None = None
    account_label: str | None = None

    def __repr__(self) -> str:  # pragma: no cover - defensive
        return "CodexTokens(<redacted>)"


def default_codex_auth_path() -> Path:
    override = os.environ.get("CODEX_HOME")
    base = Path(override).expanduser() if override else Path.home() / ".codex"
    return base / "auth.json"


#: The namespaced claim OpenAI puts ChatGPT account facts under inside the
#: Codex id_token. Captured 2026-09-10 from codex-cli 0.153.4's auth.json:
#: {"https://api.openai.com/auth": {"chatgpt_plan_type": "pro",
#:  "chatgpt_account_id": "...", "organizations": [...]}, ...}
CODEX_ID_TOKEN_AUTH_CLAIM: Final = "https://api.openai.com/auth"


def _codex_id_claims(id_token: object) -> dict | None:
    """Display claims from the local Codex ID token, or None.

    The token is read, never verified: it is a local file Codex itself wrote
    and only display and plan fields are used. No
    trust decision hangs on this value.
    """
    if not isinstance(id_token, str) or id_token.count(".") != 2:
        return None
    body = id_token.split(".")[1]
    if len(body) > 8192:
        return None
    padded = body + "=" * (-len(body) % 4)
    try:
        claims = json.loads(base64.urlsafe_b64decode(padded.encode("ascii")))
    except (ValueError, TypeError, binascii.Error, UnicodeDecodeError):
        return None
    if not isinstance(claims, dict):
        return None
    return claims


def chatgpt_plan_type(id_token: object) -> str | None:
    claims = _codex_id_claims(id_token) or {}
    auth = claims.get(CODEX_ID_TOKEN_AUTH_CLAIM)
    plan = auth.get("chatgpt_plan_type") if isinstance(auth, dict) else None
    return plan.strip()[:64] if isinstance(plan, str) and plan.strip() else None


def codex_account_label(id_token: object) -> str | None:
    claims = _codex_id_claims(id_token) or {}
    for key in ("email", "name"):
        value = claims.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()[:160]
    return None


def read_codex_tokens(path: Path | None = None) -> CodexTokens | None:
    """Read Codex's OAuth tokens from its own config. No prompt, no Keychain."""
    target = default_codex_auth_path() if path is None else Path(path)
    try:
        payload = json.loads(read_private_text(target, max_bytes=CODEX_AUTH_MAX_BYTES))
    except (OSError, ValueError):
        return None
    if not isinstance(payload, dict):
        return None
    tokens = payload.get("tokens")
    if not isinstance(tokens, dict):
        return None
    access_token = tokens.get("access_token")
    if not isinstance(access_token, str) or not access_token.strip():
        return None
    account_id = tokens.get("account_id")
    refresh_token = tokens.get("refresh_token")
    last_refresh = payload.get("last_refresh")
    return CodexTokens(
        access_token=access_token.strip(),
        account_id=account_id if isinstance(account_id, str) else None,
        refresh_token=refresh_token if isinstance(refresh_token, str) else None,
        last_refresh=last_refresh if isinstance(last_refresh, str) else None,
        plan_type=chatgpt_plan_type(tokens.get("id_token")),
        account_label=codex_account_label(tokens.get("id_token")),
    )
