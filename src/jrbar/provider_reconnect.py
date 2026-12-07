"""Honest reconnect: probe, repair, and REPORT provider connections.

Reconnect used to be three different lies. Grok's button returned a
hard-coded sentence and mutated nothing. Claude's re-stored whatever
token the Keychain already held -- expired or not -- and announced
"connected." Codex had no branch at all, so the click opened a window.
And every message was routed to a sink that is empty until Settings has
been opened once, so even the lies were invisible.

The contract here (borrowed from CodexBar's probe records and T3 Code's
connection supervisor, the two ecosystems this fork tracks):

  * every reconnect ends in a RepairResult whose message the caller MUST
    render -- silence is impossible by construction;
  * background repair never prompts (the Keychain invariant in
    credentials.py stands: a dialog only on a path the user just took);
  * an auth failure is TERMINAL until the credential source visibly
    changes -- watch the file fingerprint, don't hammer the endpoint;
  * a transient failure backs off exponentially and is forgotten on the
    first success.

Everything in this module is deterministic and AppKit-free so it tests
without a host app.
"""

from __future__ import annotations

import json
import math
import os
import re
import shutil
import time
from collections.abc import Callable
from dataclasses import dataclass
from enum import Enum
from pathlib import Path

from .product_identity import PRODUCT_DISPLAY_NAME
from .provider_instances import ProviderInstanceKey


#: Where each provider's OWN tooling keeps its sign-in: the files the
#: collector itself reads. A change to one means "the person just signed in
#: somewhere", the one event that bypasses every backoff gate. A provider
#: missing here signs in only through JR-Bar (a stored key, a browser
#: session), so there is no file to watch and a sign-in failure retries on
#: the slow schedule instead (``note_failure``).
def _codex_auth(home: Path) -> tuple[Path, ...]:
    from .provider_homes import primary_codex_home

    return (primary_codex_home(home=home) / "auth.json",)


def _claude_credentials(home: Path) -> tuple[Path, ...]:
    return (home / ".claude" / ".credentials.json",)


def _grok_auth(home: Path) -> tuple[Path, ...]:
    from .provider_auth_paths import grok_auth_path

    return (grok_auth_path(home),)


def _gemini_auth(home: Path) -> tuple[Path, ...]:
    # The Gemini CLI writes this file when the person signs in and JR-Bar
    # never rewrites it, so a change here is always the CLI's own.
    # Antigravity reads it only to name the account: its sign-in lives in the
    # Antigravity app, so Antigravity is not watched here and retries hourly.
    from .provider_auth_paths import gemini_auth_path

    return (gemini_auth_path(home),)


def _cursor_state(home: Path) -> tuple[Path, ...]:
    return (home / "Library" / "Application Support" / "Cursor" / "User" / "globalStorage" / "state.vscdb",)


def _opencode_auth(home: Path) -> tuple[Path, ...]:
    from .provider_homes import opencode_data_root

    return (opencode_data_root(home=home) / "auth.json",)


def _kimi_credentials(home: Path) -> tuple[Path, ...]:
    from .provider_auth_paths import kimi_code_home

    return (kimi_code_home(home) / "credentials" / "kimi-code.json",)


def _kilo_auth(home: Path) -> tuple[Path, ...]:
    from .provider_auth_paths import kilo_auth_path

    return (kilo_auth_path(home),)


def _kiro_database(home: Path) -> tuple[Path, ...]:
    from .provider_usage_kiro import kiro_database_path

    try:
        return (kiro_database_path(home=home),)
    except ValueError:  # a malformed KIRO_DATA_DIR: Kiro itself cannot sign in there
        return ()


CREDENTIAL_SOURCES: dict[str, Callable[[Path], tuple[Path, ...]]] = {
    "codex": _codex_auth,
    "claude": _claude_credentials,
    "grok": _grok_auth,
    "gemini": _gemini_auth,
    "cursor": _cursor_state,
    "opencode": _opencode_auth,
    "kimi": _kimi_credentials,
    "kilo": _kilo_auth,
    "kiro": _kiro_database,
}


def credential_source_paths(home: Path, provider_id: str) -> tuple[Path, ...]:
    """The sign-in files this provider's own tool writes, or () when it
    signs in only through JR-Bar."""
    source = CREDENTIAL_SOURCES.get(provider_id)
    return () if source is None else source(Path(home))


def watches_credentials(provider_id: str) -> bool:
    """Whether a sign-in this provider's own tool makes can be seen without
    asking its server: a file it writes, or its Keychain item."""
    return provider_id in CREDENTIAL_SOURCES or provider_id in KEYCHAIN_SOURCE_SERVICES


#: Transient-failure ladder, seconds. CodexBar uses 5 min doubling to a
#: 6 h cap; this app repaints a menu, not a dashboard, so the cap stays
#: at an hour -- long enough to stop hammering, short enough that a
#: recovered outage is noticed the same afternoon.
TRANSIENT_BACKOFF_SECONDS: tuple[float, ...] = (300.0, 600.0, 1200.0, 2400.0, 3600.0)

CODEX_SESSIONS_SUBPATH = ".codex/sessions"
#: How recent a rollout has to be before "run Codex" advice would just
#: be noise. Mirrors CODEX_READING_STALE_SECONDS (6 h) in the collector.
CODEX_FRESH_SECONDS = 6 * 60 * 60.0


class RepairOutcome(Enum):
    """What one reconnect attempt actually did. Never silent."""

    REPAIRED = "repaired"  # a credential changed; a refresh will differ
    ALREADY_HEALTHY = "already_healthy"  # nothing to fix; refresh anyway
    NEEDS_PROVIDER_REFRESH = "needs_provider_refresh"  # provider owns renewal
    NEEDS_SIGN_IN = "needs_sign_in"  # only the user's own tool can fix it
    BLOCKED = "blocked"  # consent/cooldown stands in the way
    UNAVAILABLE = "unavailable"  # the probe itself failed


@dataclass(frozen=True, slots=True)
class RepairResult:
    provider_id: str
    outcome: RepairOutcome
    #: User-facing, complete sentence, safe to render verbatim.
    message: str
    #: True when a stored credential was added, replaced, or cleared --
    #: the caller should force a refresh of this provider.
    changed: bool = False


# ---------------------------------------------------------------------------
# Credential-source fingerprints: "did the user just sign in somewhere?"


#: Providers whose sign-in lives in the Keychain rather than a file.
#: Their fingerprint has to come from the item's ATTRIBUTES, or a
#: terminal gate can never lift (2026-08-27: this machine has no
#: ~/.claude/.credentials.json at all, so Claude's fingerprint was
#: None -> None forever and `claude login` was invisible to the gate).
KEYCHAIN_SOURCE_SERVICES: dict[str, str] = {"claude": "Claude Code-credentials"}

#: The attributes probe is cheap but not free; CodexBar throttles its
#: equivalent check to 60s and so do we.
_KEYCHAIN_FINGERPRINT_TTL_SECONDS = 60.0
_KEYCHAIN_FINGERPRINT_CACHE: dict[str, tuple[float, tuple]] = {}


def _keychain_metadata_allowed(service: str) -> bool:
    from .credentials import KeychainConsentLedger, _keychain_is_unlocked
    from .providers import default_state_dir

    ledger = KeychainConsentLedger(default_state_dir() / "keychain-consent.json")
    return ledger.security_grant(service) and _keychain_is_unlocked()


def keychain_fingerprint(service: str, *, now: float | None = None, fresh: bool = False, cached_only: bool = False) -> tuple:
    """Modification/creation stamps of a Keychain item, no secret read.

    `security find-generic-password` WITHOUT -w returns attributes only,
    so it requests no password access. A prior user-granted security read
    and a noninteractive unlocked check are still required before spawning.
    ``fresh`` skips the 60 s cache for one look (the sign-in fix asks "did
    Claude Code just renew its item?") and stores the answer, so the
    terminal gate sees the same change on its next look.
    """
    import subprocess
    import time as _time

    stamp = _time.monotonic() if now is None else float(now)
    cached = _KEYCHAIN_FINGERPRINT_CACHE.get(service)
    if cached_only:
        return cached[1] if cached is not None else ()
    if not fresh and cached is not None and stamp - cached[0] < _KEYCHAIN_FINGERPRINT_TTL_SECONDS:
        return cached[1]
    if not _keychain_metadata_allowed(service):
        parts = cached[1] if cached is not None else ()
        _KEYCHAIN_FINGERPRINT_CACHE[service] = (stamp, parts)
        return parts
    parts: tuple = ()
    try:
        completed = subprocess.run(
            ["/usr/bin/security", "find-generic-password", "-s", service],
            capture_output=True,
            text=True,
            timeout=5.0,
            check=False,
        )
        if completed.returncode == 0:
            found: dict[str, str] = {}
            for line in (completed.stdout or "").splitlines():
                stripped = line.strip()
                for key in ("mdat", "cdat"):
                    if stripped.startswith(f'"{key}"'):
                        _, _, value = stripped.partition("=")
                        found[key] = value.strip().strip('"')
            parts = (("keychain", service, found.get("mdat"), found.get("cdat")),)
    except (OSError, subprocess.SubprocessError):
        parts = ()
    _KEYCHAIN_FINGERPRINT_CACHE[service] = (stamp, parts)
    return parts


def credential_fingerprint(home: Path, provider_id: str, *, fresh: bool = False, cached_only: bool = False) -> tuple | None:
    """A cheap identity for the provider's credential source.

    None means "no source exists at all". Any change in the tuple -- a
    file appearing, growing or being rewritten, or a Keychain item being
    re-saved by the tool that owns it -- is the signal that re-trying a
    terminally-failed provider is worth it again.
    """
    parts: list[tuple] = []
    for path in credential_source_paths(Path(home), provider_id):
        try:
            info = path.stat()
        except OSError:
            continue
        parts.append((path.name, int(info.st_mtime_ns), int(info.st_size), int(info.st_ino)))
    service = KEYCHAIN_SOURCE_SERVICES.get(provider_id)
    if service:
        parts.extend(keychain_fingerprint(service, fresh=fresh, cached_only=cached_only))
    return tuple(parts) or None


# ---------------------------------------------------------------------------
# Grok: the CLI owns the sign-in; JR-Bar's job is to read it honestly.


def grok_auth_status(home: Path, now: float) -> tuple[str, str | None]:
    """('ok'|'expired'|'missing'|'unsupported', email) for CLI quota auth.

    'expired' means the file exists and parses but holds no entry that
    is still valid -- the one case where "run `grok login`" is the right
    advice. 'missing' covers absent AND unreadable, because both have
    the same remedy.
    """
    from .provider_auth_paths import grok_auth_path
    from .provider_usage_collectors import _read_grok_auth

    path = grok_auth_path(Path(home))
    read = _read_grok_auth(Path(home), now)
    if read.credential is not None:
        return "ok", read.credential[1]
    if read.unsupported_scope:
        return "unsupported", None
    try:
        exists = path.is_file() and not path.is_symlink()
    except OSError:
        exists = False
    return ("expired" if exists else "missing"), None


def repair_grok_credential(
    credential_store,
    *,
    home: Path,
    now: float,
    server_rejected: bool = False,
    source_instance_id: str = "default",
) -> RepairResult:
    """Make the collector's next read match reality. Background-safe.

    The historical wedge: once ~/.grok/auth.json aged out, the collector
    fell back to a stored `grok/token` copy that nothing could clear, so
    the same rejected token was retried forever. When the CLI holds a
    LIVE session, the stored copy is at best redundant and at worst that
    wedge -- clear it and let the file win.
    """
    if source_instance_id != "default":
        try:
            read = credential_store.get_for_instance(ProviderInstanceKey("grok", source_instance_id), "token")
            available = bool(getattr(read, "available", False) and getattr(read, "secret", None))
        except Exception:
            available = False
        return RepairResult(
            "grok",
            RepairOutcome.ALREADY_HEALTHY if available and not server_rejected else RepairOutcome.NEEDS_SIGN_IN,
            "This Grok profile uses its own stored sign-in. "
            + ("Refreshing usage now." if available and not server_rejected
               else "Update this profile's credential, then refresh usage."),
        )
    status, email = grok_auth_status(home, now)
    if status == "unsupported":
        return RepairResult(
            "grok", RepairOutcome.UNAVAILABLE,
            "This CLI sign-in is not a supported Grok quota source. Add a separate "
            "Grok quota profile in Settings; the CLI sign-in will be kept.",
        )
    if status == "ok":
        cleared = False
        try:
            cleared = bool(credential_store.delete("grok", "token"))
        except Exception:
            cleared = False
        who = f" as {email}" if email else ""
        if server_rejected:
            # The SERVER is the authority on a token, not the file's own
            # expiry stamp. This exact file token is what the collector
            # sends, and the collector's last answer was 401 -- so
            # "signed in, refreshing now" was a politer version of the
            # old lie (clicked live, three times, 2026-08-26). Only
            # `grok login` can mint a fresh one; the credential-file
            # watch retries the moment it changes.
            return RepairResult(
                "grok",
                RepairOutcome.NEEDS_SIGN_IN,
                f"The grok CLI holds a sign-in{who}, but the server is "
                "rejecting it (revoked or rotated). Run `grok login` in a "
                f"terminal — {PRODUCT_DISPLAY_NAME} retries automatically the moment the "
                "CLI saves a fresh sign-in.",
                changed=cleared,
            )
        return RepairResult(
            "grok",
            RepairOutcome.REPAIRED if cleared else RepairOutcome.ALREADY_HEALTHY,
            f"Grok is signed in via the grok CLI{who} — refreshing usage now.",
            changed=cleared,
        )
    if status == "expired":
        return RepairResult(
            "grok",
            RepairOutcome.NEEDS_SIGN_IN,
            "The grok CLI's sign-in has expired. Run `grok login` in a "
            f"terminal — {PRODUCT_DISPLAY_NAME} picks it up automatically within a minute.",
        )
    return RepairResult(
        "grok",
        RepairOutcome.NEEDS_SIGN_IN,
        "No grok CLI sign-in was found. Install the grok CLI and run "
        f"`grok login` — {PRODUCT_DISPLAY_NAME} reads its sign-in automatically.",
    )


# ---------------------------------------------------------------------------
# Claude: Claude Code owns renewal; JR-Bar only copies a current access token.


def _named_claude_repair(credential_store, source_instance_id: str, *, now: float, server_rejected: bool) -> RepairResult:
    """Inspect a profile's own sign-in without importing Claude Code's account."""
    key = ProviderInstanceKey("claude", source_instance_id)
    try:
        read = credential_store.get_for_instance(key, "oauth-token")
        available = bool(getattr(read, "available", False) and getattr(read, "secret", None))
        expiry = credential_store.get_for_instance(key, "oauth-expires-at")
        has_expiry = getattr(expiry, "available", False) and getattr(expiry, "secret", None) is not None
        stale = bool(has_expiry and claude_token_is_stale(
            credential_store, now=now, margin=0.0, source_instance_id=source_instance_id
        ))
    except Exception:
        available, stale = False, True
    healthy = available and not stale and not server_rejected
    return RepairResult(
        "claude",
        RepairOutcome.ALREADY_HEALTHY if healthy else RepairOutcome.NEEDS_SIGN_IN,
        "This Claude profile uses its own stored sign-in. "
        + ("Refreshing usage now." if healthy else "Update this profile's credential, then refresh usage."),
    )


def repair_claude_credential(
    credential_store,
    *,
    now: float,
    keychain_payload_reader: Callable[[], object],
    source_instance_id: str = "default",
    server_rejected: bool = False,
    clear_unchanged_rest: bool = True,
) -> RepairResult:
    """User-initiated Claude reconnect that cannot claim a false success.

    `keychain_payload_reader` returns the raw Keychain blob (str), or a
    CredentialOutcome-shaped sentinel via exceptions handled by the
    caller; here it must return `str | None` where None means the read
    itself was refused (consent, cooldown, missing). The caller maps
    those refusals to messages BEFORE calling this -- this function owns
    only the "we hold a payload, is it a working sign-in?" question.
    """
    if source_instance_id != "default":
        return _named_claude_repair(
            credential_store, source_instance_id, now=now, server_rejected=server_rejected
        )
    from .claude_quota import (
        credential_from_keychain_payload,
        credential_needs_sign_in,
    )

    raw = keychain_payload_reader()
    if raw is None:
        return RepairResult(
            "claude",
            RepairOutcome.UNAVAILABLE,
            "Claude Code's sign-in was not found in the Keychain.",
        )
    credential = credential_from_keychain_payload(raw)
    if credential_needs_sign_in(raw) or (
        credential is not None and credential.is_expired(now)
    ):
        return RepairResult(
            "claude",
            RepairOutcome.NEEDS_PROVIDER_REFRESH,
            "Claude Code owns this sign-in. Run `claude` once so Claude Code "
            "can mint a current access token, then click Reconnect Claude. "
            "JR-Bar never consumes the refresh token or changes Claude "
            "Code's Keychain item.",
        )
    if credential is None:
        return RepairResult(
            "claude",
            RepairOutcome.NEEDS_SIGN_IN,
            "Claude Code's stored sign-in is empty or unreadable. Run "
            "`claude` and sign in there, then click Reconnect Claude.",
        )
    from .provider_usage_codex_claude import clear_claude_auth_rest

    stored = None
    instance_key = None
    try:
        if source_instance_id == "default":
            read = credential_store.get("claude", "oauth-token")
        else:
            instance_key = ProviderInstanceKey("claude", source_instance_id)
            read = credential_store.get_for_instance(instance_key, "oauth-token")
        stored = read.secret if getattr(read, "available", False) else None
    except Exception:
        stored = None
    if stored == credential.access_token:
        if server_rejected:
            return RepairResult(
                "claude",
                RepairOutcome.NEEDS_PROVIDER_REFRESH,
                "Claude's server rejected this sign-in. Claude Code must renew it "
                "before usage can reconnect.",
            )
        if clear_unchanged_rest:
            clear_claude_auth_rest(source_instance_id=source_instance_id)
        _remember_claude_expiry(
            credential_store, credential.expires_at, source_instance_id=source_instance_id
        )
        return RepairResult(
            "claude",
            RepairOutcome.ALREADY_HEALTHY,
            "Claude usage was already connected with a current sign-in — "
            "refreshing now.",
        )
    if instance_key is None:
        credential_store.set("claude", "oauth-token", credential.access_token)
    else:
        credential_store.set_for_instance(
            instance_key,
            "oauth-token",
            credential.access_token,
        )
    _remember_claude_expiry(
        credential_store, credential.expires_at, source_instance_id=source_instance_id
    )
    clear_claude_auth_rest(source_instance_id=source_instance_id)
    return RepairResult(
        "claude",
        RepairOutcome.REPAIRED,
        "Claude usage connected with a fresh sign-in — refreshing now.",
        changed=True,
    )


def _remember_claude_expiry(
    credential_store,
    expires_at: float | None,
    *,
    source_instance_id: str = "default",
) -> None:
    """Persist the access token's lifetime beside the token itself.

    Without it the collector cannot know the token is stale and only
    learns so from a 401 -- which surfaces to the owner as a "reconnect"
    row once every token lifetime (2026-08-27 report). Best effort: a
    store that refuses the write just returns us to reactive behavior.
    """
    if expires_at is None:
        return
    try:
        if source_instance_id == "default":
            credential_store.set(
                "claude", "oauth-expires-at", str(int(float(expires_at)))
            )
        else:
            credential_store.set_for_instance(
                ProviderInstanceKey("claude", source_instance_id),
                "oauth-expires-at",
                str(int(float(expires_at))),
            )
    except Exception:
        pass


def claude_token_is_stale(
    credential_store,
    *,
    now: float,
    margin: float = 300.0,
    source_instance_id: str = "default",
) -> bool:
    """True when the stored Claude token is expired or nearly so.

    A missing or unreadable stamp counts as stale so the collector may
    re-read Claude Code's item under an existing standing grant. It does
    not authorize JR-Bar to renew or mutate that external credential.
    """
    try:
        if source_instance_id == "default":
            read = credential_store.get("claude", "oauth-expires-at")
        else:
            read = credential_store.get_for_instance(
                ProviderInstanceKey("claude", source_instance_id),
                "oauth-expires-at",
            )
        raw = read.secret if getattr(read, "available", False) else None
        if raw is None:
            return True
        expires_at = float(raw)
        return not math.isfinite(expires_at) or float(now) + float(margin) >= expires_at
    except Exception:
        return True


def sync_claude_credential_in_background(
    credential_store,
    *,
    home: Path,
    now: float,
    source_instance_id: str = "default",
) -> bool:
    """Copy a current Claude access token under an existing grant.

    Reads the Keychain WITHOUT prompt allowance -- the read only runs
    when a prior consented read recorded a standing grant, so no dialog
    can surprise the user from a background thread. It never consumes a
    refresh token and never mutates Claude Code's Keychain item. True
    means JR-Bar's own stored access token changed.
    """
    # The global Claude Code item has no named-profile identity or grant.
    if source_instance_id != "default":
        return False
    del home  # signature symmetry with the other background repairs
    try:
        from .credentials import (
            CLAUDE_CODE_KEYCHAIN,
            KeychainConsentLedger,
            read_keychain_secret,
        )
        from .providers import default_state_dir

        result = read_keychain_secret(
            CLAUDE_CODE_KEYCHAIN,
            allow_prompt=False,
            ledger=KeychainConsentLedger(
                default_state_dir() / "keychain-consent.json"
            ),
        )
        if not result.ok or result.secret is None:
            return False
        repair = repair_claude_credential(
            credential_store,
            now=now,
            keychain_payload_reader=lambda: result.secret,
            source_instance_id=source_instance_id,
            clear_unchanged_rest=False,
        )
        return bool(repair.changed)
    except Exception:
        return False


# ---------------------------------------------------------------------------
# Codex: nothing to repair -- report what the evidence actually says.


def newest_codex_rollout_age(home: Path, now: float) -> float | None:
    """Seconds since the newest rollout transcript, or None when none exist.

    Walks only the dated tail of ~/.codex/sessions (year/month/day
    directories, newest first), without walking the full archive. Compare
    modification times across that tail because an older session can resume.
    """
    root = Path(home) / CODEX_SESSIONS_SUBPATH
    try:
        years = sorted(
            (entry for entry in root.iterdir() if entry.is_dir()),
            key=lambda entry: entry.name,
            reverse=True,
        )
    except OSError:
        return None
    newest: float | None = None
    for year in years[:2]:
        try:
            months = sorted(
                (entry for entry in year.iterdir() if entry.is_dir()),
                key=lambda entry: entry.name,
                reverse=True,
            )
        except OSError:
            continue
        for month in months[:2]:
            try:
                days = sorted(
                    (entry for entry in month.iterdir() if entry.is_dir()),
                    key=lambda entry: entry.name,
                    reverse=True,
                )
            except OSError:
                continue
            for day in days[:7]:
                try:
                    for candidate in day.iterdir():
                        if candidate.suffix != ".jsonl":
                            continue
                        try:
                            mtime = candidate.stat().st_mtime
                        except OSError:
                            continue
                        if newest is None or mtime > newest:
                            newest = mtime
                except OSError:
                    continue
    return None if newest is None else max(0.0, now - newest)


def codex_activity_report(home: Path, now: float) -> str:
    """The honest sentence behind Codex's reconnect/refresh action.

    Codex usage is read from the CLI's own transcripts, so 'reconnect'
    can only ever mean 'go look again'. What broke trust was the app
    saying 'run Codex to refresh' to a user who had JUST run Codex --
    because their run never completed a turn, so no transcript was
    written. Name the newest evidence and its age instead.
    """
    root = Path(home) / CODEX_SESSIONS_SUBPATH
    if not root.is_dir():
        return (
            "No Codex CLI transcripts were found. Install the Codex CLI, "
            "run one prompt to completion, and Codex usage appears on the "
            "next refresh."
        )
    age = newest_codex_rollout_age(home, now)
    if age is None:
        return (
            "The Codex CLI is installed but has no completed sessions yet. "
            "Run one prompt to completion (opening and closing Codex is "
            "not enough — a reply must finish), then usage appears on the "
            "next refresh."
        )
    if age <= CODEX_FRESH_SECONDS:
        minutes = max(1, int(age // 60))
        return (
            f"Codex activity from {minutes} min ago was found — "
            "rescanning now."
        )
    hours = age / 3600.0
    when = f"{int(hours)} h" if hours < 48 else f"{int(hours // 24)} d"
    return (
        f"The newest completed Codex session is {when} old, so the usage "
        "shown is that old too. Run one Codex prompt to completion — a "
        f"reply must finish, not just open — and {PRODUCT_DISPLAY_NAME} rescans within "
        "two minutes."
    )


# ---------------------------------------------------------------------------
# Failure gates: terminal-until-credentials-change, transient-with-backoff.


@dataclass(frozen=True, slots=True)
class FailureGate:
    """Per-provider retry state. Immutable; the runtime swaps whole values."""

    #: Monotonic-ish wall clock before which background collects skip.
    retry_at: float = 0.0
    #: How many transient failures in a row (indexes the ladder).
    strikes: int = 0
    #: Fingerprint captured when the failure was TERMINAL (auth). While
    #: the source still matches, retrying cannot succeed; when it stops
    #: matching, the user signed in and the gate lifts immediately.
    terminal_fingerprint: tuple | None = None
    terminal: bool = False


def note_failure(
    gate: FailureGate,
    *,
    now: float,
    terminal: bool,
    fingerprint: tuple | None,
) -> FailureGate:
    if terminal:
        # An auth failure retries when the credential source fingerprint
        # changes (a file, or a Keychain item's attributes for Claude). A
        # provider with nothing to watch (fingerprint None) has no such
        # signal, so it retries once `retry_at` passes: one request an hour,
        # never a loop. A forced refresh from a click always bypasses the
        # gate.
        return FailureGate(
            retry_at=now + TRANSIENT_BACKOFF_SECONDS[-1],
            strikes=gate.strikes,
            terminal_fingerprint=fingerprint,
            terminal=True,
        )
    strikes = min(gate.strikes + 1, len(TRANSIENT_BACKOFF_SECONDS))
    return FailureGate(
        retry_at=now + TRANSIENT_BACKOFF_SECONDS[strikes - 1],
        strikes=strikes,
    )


def should_collect(
    gate: FailureGate,
    *,
    now: float,
    fingerprint: tuple | None,
    forced: bool,
) -> bool:
    """May this provider's collector run right now?

    Forced (user-initiated) collects always run. A terminal gate lifts
    the moment the credential source fingerprint differs from the one
    captured at failure time; with no source to watch, then or now, it
    lifts at ``retry_at`` instead. A transient gate waits out its ladder.
    """
    if forced:
        return True
    if gate.terminal:
        if fingerprint != gate.terminal_fingerprint:
            return True
        return fingerprint is None and now >= gate.retry_at
    return now >= gate.retry_at


# ---------------------------------------------------------------------------
# Connection-loss transitions: the edge that earns one attention cue.

_HEALTHY_STATES = frozenset({"ready", "stale"})
_LOST_STATES = frozenset({"needs_sign_in", "unavailable", "error", "rate_limited"})
#: A stale-served snapshot with one of these reason codes is a live
#: failure wearing old numbers: for any provider with last-known-good,
#: the runtime converts failures to STALE, so without this the
#: healthy->lost edge never exists for an established provider.
_LOST_STALE_REASONS = frozenset({"authentication_required", "usage_permission_missing"})


def _connection_loss_scope(snapshot) -> str | None:
    from urllib.parse import quote

    provider_id = getattr(snapshot, "provider_id", None)
    if provider_id is None:
        return None
    instance = getattr(snapshot, "source_instance_id", "default")
    return provider_id if instance == "default" else f"{provider_id}:{quote(instance, safe='')}"


def connection_loss_transitions(
    previous_snapshots,
    snapshots,
    *,
    seen_keys: frozenset[str] = frozenset(),
) -> tuple[tuple[str, str, str], ...]:
    """(dedupe_key, provider_id, state_value) for each profile that WAS
    healthy and now is not. Edge-triggered: a profile that stays broken
    produces nothing new, and the dedupe key includes the failing state
    so sign-out and rate-limit each announce once."""
    def _lost_kind(snapshot) -> str | None:
        state = getattr(getattr(snapshot, "state", None), "value", None)
        if state in _LOST_STATES:
            return state
        if (
            state == "stale"
            and getattr(snapshot, "reason_code", None) in _LOST_STALE_REASONS
        ):
            return str(snapshot.reason_code)
        return None

    def _healthy(snapshot) -> bool:
        state = getattr(getattr(snapshot, "state", None), "value", None)
        return state in _HEALTHY_STATES and _lost_kind(snapshot) is None

    previous_by_id = {
        _connection_loss_scope(snapshot): snapshot
        for snapshot in previous_snapshots
    }
    events: list[tuple[str, str, str]] = []
    for snapshot in snapshots:
        provider_id = getattr(snapshot, "provider_id", None)
        lost = _lost_kind(snapshot)
        if provider_id is None or lost is None:
            continue
        scope = _connection_loss_scope(snapshot)
        before = previous_by_id.get(scope)
        if before is None or not _healthy(before):
            continue
        key = f"{scope}:{lost}"
        if key in seen_keys:
            continue
        events.append((key, provider_id, lost))
    return tuple(events)


# ---------------------------------------------------------------------------
# Codex live probe: `codex app-server` JSON-RPC, user-initiated only.


def _resolved_codex_binary(codex_binary: str) -> str | None:
    """Resolve Codex without depending on launchd's intentionally small PATH."""

    candidate = str(codex_binary).strip()
    if not candidate:
        return None
    if os.path.sep in candidate:
        return candidate if os.access(candidate, os.X_OK) else None
    # Only absolute PATH entries: a relative one (or an empty one, which
    # means the current directory) would run whatever sits in the folder the
    # daemon happens to be in.
    inherited = [
        entry for entry in os.environ.get("PATH", "").split(os.pathsep) if os.path.isabs(entry)
    ]
    search_dirs = [
        os.pathsep.join(inherited),
        "/opt/homebrew/bin",
        "/usr/local/bin",
        str(Path.home() / ".local" / "bin"),
        "/Applications/Codex.app/Contents/Resources",
        "/Applications/ChatGPT.app/Contents/Resources",
    ]
    return shutil.which(
        candidate,
        path=os.pathsep.join(part for part in search_dirs if part),
    )


def codex_app_server_probe(
    *,
    codex_binary: str = "codex",
    timeout_seconds: float = 12.0,
    runner=None,
) -> dict | None:
    """Ask a read-only `codex app-server` for auth + rate limits.

    Returns None when the CLI is missing or the handshake fails, else::

        {"authenticated": bool | None, "plan": str | None,
         "account_id": str | None, "windows": [<normalized window>, ...],
         "limit_ids": (str, ...), "used_percent": float | None,
         "resets_at": float | None, "window_minutes": int | None,
         "version": str | None}

    ``used_percent`` / ``resets_at`` / ``window_minutes`` describe the
    ACCOUNT family's primary window and are kept for callers that predate
    ``windows``.

    The exact shape ``account/rateLimits/read`` answers with, captured from
    codex-cli 0.153.4 on a ChatGPT Pro account (2026-09-10)::

        {"rateLimits": {
            "limitId": "codex", "limitName": null,
            "primary":   {"usedPercent": 100, "windowDurationMins": 10080,
                          "resetsAt": 1789440279},
            "secondary": null,
            "credits": {"hasCredits": false, "unlimited": false, "balance": "0"},
            "planType": "pro", "rateLimitReachedType": "rate_limit_reached"},
         "rateLimitsByLimitId": {
            "codex": {...same...},
            "codex_bengalfox": {
               "limitId": "codex_bengalfox", "limitName": "GPT-5.3-Codex-Spark",
               "primary":   {"usedPercent": 100, "windowDurationMins": 300,
                             "resetsAt": 1789078256},
               "secondary": {"usedPercent": 85, "windowDurationMins": 10080,
                             "resetsAt": 1789501977},
               "planType": "pro"}},
         "accountId": "…", "rateLimitResetCredits": {...},
         "rateLimitUpsell": {...}}

    Two things in there are load-bearing. ``secondary: null`` under the
    ``codex`` family is Codex STATING that this plan's account limit has no
    second window -- Pro has a weekly ceiling and no 5-hour one -- so nothing
    may synthesize a 5-hour lane for it. And ``codex_bengalfox`` is a
    model-scoped sub-cap that reuses the same ``primary``/``secondary`` key
    names, so its 300-minute ``primary`` must never be read as the account's
    5-hour ceiling. Both are carried through as ``limit_id`` on each window.
    """
    import queue
    import subprocess
    import threading
    import time

    requests = (
        json.dumps(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "clientInfo": {"name": "jrbar", "version": "1.0"}
                },
            }
        )
        + "\n"
        + json.dumps({"jsonrpc": "2.0", "method": "initialized"})
        + "\n"
        + json.dumps(
            {"jsonrpc": "2.0", "id": 2, "method": "account/rateLimits/read"}
        )
        + "\n"
        # `account/read` REQUIRES a params member: without one the server
        # answers -32600 "Invalid request: missing field `params`" and
        # `authenticated` stayed None forever.
        + json.dumps(
            {"jsonrpc": "2.0", "id": 3, "method": "account/read", "params": {}}
        )
        + "\n"
    )

    def _default_runner() -> str | None:
        process = None
        try:
            resolved_binary = _resolved_codex_binary(codex_binary)
            if resolved_binary is None:
                return None
            process = subprocess.Popen(
                [resolved_binary, "-s", "read-only", "-a", "never", "app-server"],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True,
                bufsize=1,
            )
            if process.stdin is None or process.stdout is None:
                return None
            process.stdin.write(requests)
            process.stdin.flush()

            lines: queue.Queue[str | None] = queue.Queue()

            def _read_stdout() -> None:
                try:
                    for line in process.stdout:
                        lines.put(line)
                finally:
                    lines.put(None)

            threading.Thread(
                target=_read_stdout,
                name="JRBarCodexProbeRead",
                daemon=True,
            ).start()
            deadline = time.monotonic() + max(0.1, float(timeout_seconds))
            captured: list[str] = []
            reply_ids: set[int] = set()
            while time.monotonic() < deadline and not {2, 3}.issubset(reply_ids):
                remaining = max(0.01, deadline - time.monotonic())
                try:
                    line = lines.get(timeout=remaining)
                except queue.Empty:
                    break
                if line is None:
                    break
                captured.append(line)
                try:
                    payload = json.loads(line)
                except ValueError:
                    continue
                identifier = payload.get("id") if isinstance(payload, dict) else None
                if isinstance(identifier, int):
                    reply_ids.add(identifier)
            return "".join(captured)
        except (OSError, subprocess.SubprocessError, ValueError):
            return None
        finally:
            if process is not None:
                try:
                    if process.stdin is not None:
                        process.stdin.close()
                except Exception:
                    pass
                try:
                    process.terminate()
                    process.wait(timeout=2.0)
                except Exception:
                    try:
                        process.kill()
                    except Exception:
                        pass

    stdout = (runner or _default_runner)()
    if stdout is None:
        return None
    replies: dict[int, dict] = {}
    version: str | None = None
    for line in stdout.splitlines()[:200]:
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            payload = json.loads(line)
        except ValueError:
            continue
        if not isinstance(payload, dict):
            continue
        identifier = payload.get("id")
        if isinstance(identifier, int):
            result = payload.get("result")
            replies[identifier] = result if isinstance(result, dict) else {}
    if 1 not in replies:
        return None
    agent = replies[1].get("userAgent")
    if isinstance(agent, str) and "/" in agent:
        version = agent.split("/", 1)[1].split(" ", 1)[0] or None
    used_percent: float | None = None
    resets_at: float | None = None
    window_minutes: int | None = None
    plan: str | None = None
    account_id: str | None = None
    windows: list[dict] = []
    limit_ids: list[str] = []
    rate_limits = replies.get(2, {})
    limits = rate_limits.get("rateLimits") if isinstance(rate_limits, dict) else None
    if isinstance(rate_limits, dict):
        raw_account = rate_limits.get("accountId", rate_limits.get("account_id"))
        if isinstance(raw_account, str) and raw_account.strip():
            account_id = raw_account.strip()[:128]
    if isinstance(limits, dict):
        primary = limits.get("primary")
        if isinstance(primary, dict):
            candidate = primary.get("used_percent", primary.get("usedPercent"))
            if isinstance(candidate, (int, float)) and not isinstance(candidate, bool):
                used_percent = float(candidate)
            reset = primary.get("resets_at", primary.get("resetsAt"))
            if isinstance(reset, (int, float)) and not isinstance(reset, bool):
                resets_at = float(reset)
            duration = primary.get(
                "window_minutes",
                primary.get("windowDurationMins"),
            )
            if isinstance(duration, (int, float)) and not isinstance(duration, bool) and math.isfinite(duration):
                window_minutes = max(1, int(duration))
    # Every family the account has, normalized through the one function that
    # owns Codex window semantics. The account family comes first so its
    # windows win any downstream first-match rule.
    families: list[dict] = []
    by_id = rate_limits.get("rateLimitsByLimitId")
    if isinstance(limits, dict):
        if isinstance(by_id, dict) and "codex" in by_id and not (
            limits.get("limitId") or limits.get("limit_id")
        ):
            limits = {**limits, "limitId": "codex"}
        families.append(limits)
    if isinstance(by_id, dict):
        seen = {
            limits.get("limitId", limits.get("limit_id"))
            if isinstance(limits, dict)
            else None
        }
        for key, family in tuple(by_id.items())[:16]:
            if not isinstance(family, dict):
                continue
            identity = family.get("limitId", family.get("limit_id")) or key
            if not isinstance(identity, str) or not identity.strip() or identity in seen:
                continue
            seen.add(identity)
            families.append({**family, "limitId": identity})
    for family in families:
        if plan is None:
            raw_plan = family.get("planType", family.get("plan_type"))
            if isinstance(raw_plan, str) and raw_plan.strip():
                plan = raw_plan.strip()[:64]
        identity = family.get("limitId", family.get("limit_id"))
        if isinstance(identity, str) and identity.strip():
            limit_ids.append(identity.strip()[:128])
        from .usage_stats import codex_windows_from_limits

        for window in codex_windows_from_limits(family)[:32]:
            window["source_id"] = "codex-app-server"
            windows.append(window)
        spend = family.get("individualLimit")
        if isinstance(spend, dict) and identity in (None, "codex"):
            cap = spend.get("limit")
            remaining = spend.get("remainingPercent")
            if (
                isinstance(cap, str)
                and len(cap) <= 64
                and re.fullmatch(r"[0-9]+(?:\.[0-9]+)?", cap)
                and type(remaining) in (int, float)
                and 0 <= remaining <= 100
            ):
                windows.append({
                    "label": "Monthly spend" if spend.get("unit") == "usd" else "Monthly credit limit",
                    "used_percent": 100 - remaining,
                    "resets_at": spend.get("resetsAt"),
                    "limit_id": identity,
                    "source_id": "codex-app-server",
                })
        if len(windows) >= 32:
            break
    # Unused Codex limit-reset credits, a count only (never redeemed here).
    reset_credits: int | None = None
    credits_block = rate_limits.get("rateLimitResetCredits") if isinstance(rate_limits, dict) else None
    if isinstance(credits_block, dict):
        count = credits_block.get("availableCount", credits_block.get("available_count"))
        if isinstance(count, int) and not isinstance(count, bool) and 0 <= count <= 10_000:
            reset_credits = count
    authenticated: bool | None = None
    account = replies.get(3)
    if account is not None:
        has_account = bool(account.get("account") or account.get("email"))
        requires = account.get("requiresOpenaiAuth")
        if has_account:
            authenticated = True
        elif isinstance(requires, bool) and requires:
            authenticated = False
    return {
        "authenticated": authenticated,
        "plan": plan,
        "account_id": account_id,
        "windows": windows,
        "limit_ids": tuple(limit_ids),
        "used_percent": used_percent,
        "resets_at": resets_at,
        "window_minutes": window_minutes,
        "version": version,
        "reset_credits": reset_credits,
    }


# ---------------------------------------------------------------------------
# "Re-sign in": a user-clicked re-pull of whatever sign-in the provider's
# own tooling holds. Works whether or not the card is carrying a staged
# action label -- the Usage Center button is always there, so the answer
# is always there.


@dataclass(frozen=True, slots=True)
class ResignInResult:
    """What one re-sign-in click did. Never silent."""

    provider_id: str
    #: Complete sentence, safe to render verbatim.
    message: str
    #: Set when the honest remedy is a page only the user can sign in to.
    sign_in_url: str | None = None
    #: True when a stored credential changed -- the caller force-refreshes.
    changed: bool = False
    #: What the re-read found, for the providers whose own tooling can say
    #: (Claude, Grok); ``None`` for the others. ``provider_sign_in`` decides
    #: its next step from it, never from the sentence.
    outcome: RepairOutcome | None = None


def reconnect_provider(
    provider_id: str,
    source_instance_id: str = "default",
    *,
    reason_code: str | None = None,
    credential_store=None,
    home: Path | None = None,
    now: float | None = None,
    keychain_payload_reader: Callable[[], object] | None = None,
    clipboard_reader: Callable[[], str] | None = None,
    session_importer=None,
) -> ResignInResult:
    """One clicked "Re-sign in": re-pull the provider's sign-in and report.

    JR-Bar can only re-read what the provider's own tooling holds -- the
    Keychain item Claude Code keeps, the grok CLI's auth file, a consented
    browser session, a key on the clipboard. When the sign-in itself is
    what lapsed, the message names the provider's own remedy (``grok
    login``, the ``gemini`` CLI, a sign-in page) rather than claiming a
    reconnect nothing performed. The caller owns the forced refresh and
    the outcome watch.
    """
    from .provider_usage_platform import provider_descriptor

    descriptor = provider_descriptor(provider_id)
    stamp = float(time.time() if now is None else now)
    root = Path.home() if home is None else home
    store = credential_store
    if store is None:
        from .provider_credential_store import ProviderCredentialStore

        store = ProviderCredentialStore()

    if provider_id == "claude":
        if source_instance_id != "default":
            repair = _named_claude_repair(
                store, source_instance_id, now=stamp,
                server_rejected=reason_code in {"authentication_required", "claude_keychain_access_lost"},
            )
            return ResignInResult(provider_id, repair.message, outcome=repair.outcome)
        reader = keychain_payload_reader
        if reader is None:
            try:
                from .credentials import (
                    CLAUDE_CODE_KEYCHAIN,
                    CredentialOutcome,
                    KeychainConsentLedger,
                    read_keychain_secret,
                )
                from .providers import default_state_dir

                # User-initiated: the click is the path the user just
                # took, so a consent prompt is allowed here.
                result = read_keychain_secret(
                    CLAUDE_CODE_KEYCHAIN,
                    allow_prompt=True,
                    now=stamp,
                    ledger=KeychainConsentLedger(
                        default_state_dir() / "keychain-consent.json"
                    ),
                )
            except Exception as exc:
                return ResignInResult(
                    provider_id,
                    f"Could not read the Claude Code sign-in: {exc}",
                    outcome=RepairOutcome.UNAVAILABLE,
                )
            if not result.ok:
                declined = result.outcome in (
                    CredentialOutcome.DENIED,
                    CredentialOutcome.COOLING_DOWN,
                )
                message = "Claude Code's sign-in was not found in the Keychain."
                if declined:
                    minutes = max(1, math.ceil(((result.retry_at or stamp) - stamp) / 60))
                    hours, minutes = divmod(minutes, 60)
                    parts = []
                    if hours:
                        parts.append(f"{hours} hour{'s' if hours != 1 else ''}")
                    if minutes:
                        parts.append(f"{minutes} minute{'s' if minutes != 1 else ''}")
                    wait = " and ".join(parts)
                    message = (
                        f"Keychain access was declined or timed out. Wait {wait}, "
                        "then click Fix sign-in and choose Always Allow."
                    )
                return ResignInResult(
                    provider_id,
                    message,
                    outcome=RepairOutcome.BLOCKED if declined else RepairOutcome.UNAVAILABLE,
                )
            secret = result.secret

            def reader() -> str:
                return secret
        try:
            repair = repair_claude_credential(
                store,
                now=stamp,
                keychain_payload_reader=reader,
                source_instance_id=source_instance_id,
                server_rejected=reason_code in {"authentication_required", "claude_keychain_access_lost"},
            )
        except Exception as exc:
            return ResignInResult(
                provider_id,
                f"Could not re-read the Claude Code sign-in: {exc}",
                outcome=RepairOutcome.UNAVAILABLE,
            )
        return ResignInResult(
            provider_id,
            repair.message,
            changed=repair.changed,
            outcome=repair.outcome,
        )

    if provider_id == "grok":
        try:
            repair = repair_grok_credential(
                store,
                home=root,
                now=stamp,
                server_rejected=reason_code in {"authentication_required", "claude_keychain_access_lost"},
                source_instance_id=source_instance_id,
            )
            return ResignInResult(
                provider_id,
                repair.message,
                changed=repair.changed,
                outcome=repair.outcome,
            )
        except Exception:
            return ResignInResult(
                provider_id,
                f"Run `grok login` in a terminal — {PRODUCT_DISPLAY_NAME} reads the "
                "CLI's sign-in automatically on the refresh this click started.",
                outcome=RepairOutcome.NEEDS_SIGN_IN,
            )

    if provider_id == "codex":
        # Codex's sign-in belongs to its CLI; the honest re-pull is a
        # rescan that names the evidence it found.
        try:
            return ResignInResult(provider_id, codex_activity_report(root, stamp))
        except Exception:
            return ResignInResult(provider_id, "Rescanning Codex CLI activity now.")

    if provider_id == "devin":
        from .provider_browser_access import BrowserImportError, _run_session_import

        imported = None
        try:
            imported = _run_session_import(provider_id, source_instance_id, store, session_importer)
        except BrowserImportError as error:
            return ResignInResult(provider_id, str(error), outcome=RepairOutcome.UNAVAILABLE)
        except Exception:
            return ResignInResult(provider_id, "Devin browser import failed. Choose the profile again in Settings > Providers, then Import again.", outcome=RepairOutcome.UNAVAILABLE)
        if imported is not None:
            return ResignInResult(provider_id, imported, changed=True)
        return ResignInResult(
            provider_id,
            "Devin's sign-in lives in your browser session. Sign in at "
            "app.devin.ai in the browser and profile you granted, then "
            "click 'Import Devin browser session' on the same card — or "
            "copy an API key and use that import.",
            sign_in_url="https://app.devin.ai",
        )

    if provider_id == "openai-api":
        try:
            from .provider_browser_access import _clipboard_text, plausible_token

            text = (clipboard_reader or _clipboard_text)()
        except Exception:
            text = ""
        cleaned = text.strip()
        if cleaned and plausible_token(cleaned):
            try:
                if source_instance_id == "default":
                    store.set("openai-api", "admin-key", cleaned)
                else:
                    store.set_for_instance(
                        ProviderInstanceKey("openai-api", source_instance_id),
                        "admin-key",
                        cleaned,
                    )
            except Exception as exc:
                return ResignInResult(
                    provider_id,
                    f"Could not store the OpenAI Admin key: {exc}",
                )
            return ResignInResult(
                provider_id,
                "OpenAI Admin key stored — refreshing usage now.",
                changed=True,
            )
        return ResignInResult(
            provider_id,
            "Copy an OpenAI ADMIN key (platform.openai.com → Settings → "
            "Admin keys), then click Fix sign-in again — "
            f"{PRODUCT_DISPLAY_NAME} reads it from the clipboard only when you click.",
        )

    if provider_id == "gemini":
        return ResignInResult(
            provider_id,
            "Gemini's sign-in belongs to the gemini CLI. Run `gemini` once "
            "in a terminal and complete its sign-in — "
            f"{PRODUCT_DISPLAY_NAME} re-reads ~/.gemini/oauth_creds.json on the "
            "refresh this click started.",
        )
    if provider_id == "antigravity":
        return ResignInResult(
            provider_id,
            "Antigravity's usage comes from its local service. Open the "
            "Antigravity app (or run `agy` in a terminal) so its endpoint "
            f"is running — {PRODUCT_DISPLAY_NAME} reads it on the refresh this "
            "click started.",
        )
    if provider_id == "opencode":
        return ResignInResult(
            provider_id,
            "OpenCode's sign-in belongs to its own CLI (`opencode auth "
            f"login`). {PRODUCT_DISPLAY_NAME} re-reads its local auth on the "
            "refresh this click started.",
        )
    if provider_id == "cursor":
        return ResignInResult(
            provider_id,
            "Cursor's sign-in belongs to the Cursor app — sign in there "
            f"and {PRODUCT_DISPLAY_NAME} re-reads it on the refresh this "
            "click started.",
            sign_in_url="https://cursor.com/settings",
        )
    return ResignInResult(
        provider_id,
        f"Refreshing {descriptor.label} — its sign-in is managed by its "
        "own app or CLI.",
    )


__all__ = [
    "CODEX_FRESH_SECONDS",
    "CREDENTIAL_SOURCES",
    "TRANSIENT_BACKOFF_SECONDS",
    "FailureGate",
    "RepairOutcome",
    "RepairResult",
    "ResignInResult",
    "codex_activity_report",
    "codex_app_server_probe",
    "connection_loss_transitions",
    "credential_fingerprint",
    "credential_source_paths",
    "grok_auth_status",
    "newest_codex_rollout_age",
    "note_failure",
    "reconnect_provider",
    "repair_claude_credential",
    "repair_grok_credential",
    "should_collect",
    "watches_credentials",
]
