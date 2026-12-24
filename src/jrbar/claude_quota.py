"""Claude subscription quota: the live read, and what its payload means.

`windows_from_payload` stays pure and fixture-testable -- it is where the
schema's growth is absorbed (the flat `five_hour`/`seven_day` keys, the
per-model sub-caps, and the newer `limits[]` array with scoped weekly limits).

`fetch_windows` performs the actual read against the same OAuth usage endpoint
Claude Code itself uses, presenting a current access token. It does not
discover, renew, or mutate that externally owned credential: obtaining one
requires user consent and belongs to `credentials`, which never raises a
Keychain dialog on a background timer. Called without a token this still fails
closed, exactly as before.

Errors here carry reason *codes*, never response bodies. The body can contain
account identifiers, and these strings surface in the UI and in doctor output.
"""

from __future__ import annotations

import json
import math
import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Final

from .reset_policy import _finite_number

MAX_CLAUDE_WINDOWS = 32
CLAUDE_REMOTE_QUOTA_UNSUPPORTED = "claude_remote_quota_unsupported"
CLAUDE_REMOTE_QUOTA_UNAUTHORIZED = "claude_remote_quota_unauthorized"
#: A 403: the server knows the token and refuses it this endpoint (a sign-in
#: that was not granted the profile scope usage needs). Retrying the same
#: token cannot work, so it is told apart from a server error.
CLAUDE_REMOTE_QUOTA_FORBIDDEN = "claude_remote_quota_forbidden"
CLAUDE_REMOTE_QUOTA_RATE_LIMITED = "claude_remote_quota_rate_limited"
CLAUDE_REMOTE_QUOTA_SERVER_ERROR = "claude_remote_quota_server_error"
CLAUDE_REMOTE_QUOTA_NETWORK = "claude_remote_quota_network"
CLAUDE_REMOTE_QUOTA_NO_WINDOWS = "claude_remote_quota_no_windows"
#: A 400/401 that is NOT invalid_grant: the request or the client was
#: refused, which says nothing about whether the sign-in still works.
CLAUDE_USAGE_URL = "https://api.anthropic.com/api/oauth/usage"
CLAUDE_OAUTH_BETA_HEADER = "oauth-2025-04-20"
#: Used when no installed Claude Code version can be read. Re-pinned
#: 2026-10-07 to the version on the owner's Mac (2.1.292).
CLAUDE_CODE_VERSION_FALLBACK = "2.1.292"
_VERSION_SHAPE = re.compile(r"\d{1,3}\.\d{1,3}\.\d{1,5}\Z")
_VERSION_REREAD_SECONDS = 300.0
_installed_version_memo: tuple[float, str | None] | None = None
# 10, not 30: this endpoint answers in well under a second when it
# answers at all, and the one time it hung for the full window the user
# was staring at "Last known value" for half a minute AFTER a reconnect
# click had already said "refreshing now" (live, 2026-08-26). A hung
# read that resolves 20 seconds sooner retries 20 seconds sooner.
CLAUDE_USAGE_TIMEOUT_SECONDS = 10.0
CLAUDE_USAGE_MAX_BYTES = 1024 * 1024
_PRODUCT_MODEL_LABELS = {
    "claude-opus": "Opus",
    "opus": "Opus",
    "claude-sonnet": "Sonnet",
    "sonnet": "Sonnet",
    "fable": "Fable",
}


class ClaudeQuotaUnavailableError(RuntimeError):
    pass


@dataclass(frozen=True, slots=True)
class ClaudeOAuthCredential:
    """Claude Code's own OAuth credential, as it stores it."""

    access_token: str
    expires_at: float | None = None
    subscription_type: str | None = None

    def __repr__(self) -> str:  # pragma: no cover - defensive
        return (
            "ClaudeOAuthCredential("
            f"subscription_type={self.subscription_type!r}, token=<redacted>)"
        )

    def is_expired(self, now: float) -> bool:
        return self.expires_at is not None and now >= self.expires_at


def credential_from_keychain_payload(raw: object) -> ClaudeOAuthCredential | None:
    """Parse the Keychain blob Claude Code writes. Absence is not an error."""
    if not isinstance(raw, str) or not raw.strip():
        return None
    try:
        payload = json.loads(raw)
    except ValueError:
        return None
    if not isinstance(payload, dict):
        return None
    oauth = payload.get("claudeAiOauth")
    if not isinstance(oauth, dict):
        return None
    token = oauth.get("accessToken")
    if not isinstance(token, str) or not token.strip():
        return None
    raw_expiry = oauth.get("expiresAt")
    expires_at: float | None = None
    if not isinstance(raw_expiry, bool) and isinstance(raw_expiry, (int, float)):
        value = float(raw_expiry)
        if math.isfinite(value) and value > 0.0:
            # Claude Code stores milliseconds since the epoch.
            expires_at = value / 1000.0 if value > 1e11 else value
    subscription = oauth.get("subscriptionType")
    return ClaudeOAuthCredential(
        access_token=token.strip(),
        expires_at=expires_at,
        subscription_type=subscription if isinstance(subscription, str) else None,
    )


def credential_needs_sign_in(raw: object) -> bool:
    """True when Claude Code holds a refresh token but no usable access token.

    Observed on the owner's machine: `accessToken` empty, `expiresAt` 0, a
    valid `refreshToken` present. Claude Code mints access tokens on demand
    rather than caching them.

    JR-Bar treats this as an action for Claude Code itself. It never
    consumes the refresh token or changes Claude Code's Keychain item.
    This predicate only answers "is the stored access token usable as-is".
    """
    if not isinstance(raw, str) or not raw.strip():
        return False
    try:
        payload = json.loads(raw)
    except ValueError:
        return False
    if not isinstance(payload, dict):
        return False
    oauth = payload.get("claudeAiOauth")
    if not isinstance(oauth, dict):
        return False
    token = oauth.get("accessToken")
    has_access = isinstance(token, str) and bool(token.strip())
    refresh = oauth.get("refreshToken")
    has_refresh = isinstance(refresh, str) and bool(refresh.strip())
    return has_refresh and not has_access


def request_via_apple_stack(
    url: str,
    *,
    method: str,
    headers: dict[str, str],
    body: bytes | None = None,
    timeout: float,
) -> tuple[int, bytes]:
    """One bounded, ephemeral NSURLSession request with same-origin redirects."""
    from .native_apple_http import request

    try:
        return request(url, method=method, headers=headers, body=body, timeout=timeout)
    except (OSError, ValueError, RuntimeError) as exc:
        raise ClaudeQuotaUnavailableError(CLAUDE_REMOTE_QUOTA_NETWORK) from exc


def _installed_claude_version(*, now: float | None = None) -> str | None:
    """The Claude Code version the newest ``sessions/<pid>.json`` names.

    Read from Claude's own files with no process started, remembered for five
    minutes, and accepted only in the shape ``N.N.N``.
    """
    global _installed_version_memo
    moment = time.monotonic() if now is None else now
    memo = _installed_version_memo
    if memo is not None and moment - memo[0] < _VERSION_REREAD_SECONDS:
        return memo[1]
    version = None
    try:
        from .process_registry import _claude_sessions_dir

        newest = sorted(
            _claude_sessions_dir().glob("*.json"),
            key=lambda path: path.stat().st_mtime,
            reverse=True,
        )[:8]
        for path in newest:
            try:
                if path.stat().st_size > 8 * 1024:
                    continue
                candidate = json.loads(path.read_text(encoding="utf-8")).get("version")
            except (OSError, ValueError, AttributeError):
                continue
            if isinstance(candidate, str) and _VERSION_SHAPE.match(candidate):
                version = candidate
                break
    except OSError:
        version = None
    _installed_version_memo = (moment, version)
    return version


def _claude_code_user_agent() -> str:
    """Identify as the Claude Code whose credential we are presenting: its
    installed version when it can be read, else the packaged one."""
    return f"claude-code/{_installed_claude_version() or CLAUDE_CODE_VERSION_FALLBACK}"


def _is_json_error(body: bytes) -> bool:
    """True when ``body`` is a JSON error object, the shape the API refuses with.

    Judged only by shape and never repeated: the body can name an account.
    """
    if not body or len(body) > 64 * 1024:
        return False
    try:
        payload = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return False
    return isinstance(payload, dict) and (
        payload.get("type") == "error" or isinstance(payload.get("error"), (dict, str))
    )


def fetch_windows(
    *,
    access_token: str | None = None,
    requester=None,
    timeout: float = CLAUDE_USAGE_TIMEOUT_SECONDS,
) -> list[dict]:
    """Read the live per-window quota for a Claude subscription.

    Called with no credential this still fails closed, exactly as before --
    the caller is responsible for obtaining consent and a token first (see
    `credentials.read_keychain_secret`, which never prompts in background).

    Failures raise with a reason *code*, never a server body: the response can
    contain account identifiers, and this string reaches the UI and doctor.
    """
    if not isinstance(access_token, str) or not access_token.strip():
        raise ClaudeQuotaUnavailableError(CLAUDE_REMOTE_QUOTA_UNSUPPORTED)

    # This call carries a bearer token, so it must not follow a redirect
    # to another host, and it must use the platform network stack.
    transport = requester or request_via_apple_stack
    try:
        status, body = transport(
            CLAUDE_USAGE_URL,
            method="GET",
            headers={
                "Authorization": f"Bearer {access_token.strip()}",
                "Accept": "application/json",
                "Content-Type": "application/json",
                "anthropic-beta": CLAUDE_OAUTH_BETA_HEADER,
                "User-Agent": _claude_code_user_agent(),
            },
            timeout=timeout,
        )
    except ClaudeQuotaUnavailableError:
        raise
    except Exception:
        raise ClaudeQuotaUnavailableError(CLAUDE_REMOTE_QUOTA_NETWORK) from None
    if status == 401:
        raise ClaudeQuotaUnavailableError(CLAUDE_REMOTE_QUOTA_UNAUTHORIZED)
    if status == 403 and _is_json_error(body):
        # Only the API's own JSON refusal (a `permission_error`) says this
        # sign-in may not read usage. A 403 with any other body, such as a
        # proxy's or Cloudflare's HTML page, is not the API speaking and
        # stays a transient failure below.
        raise ClaudeQuotaUnavailableError(CLAUDE_REMOTE_QUOTA_FORBIDDEN)
    if status == 429:
        raise ClaudeQuotaUnavailableError(CLAUDE_REMOTE_QUOTA_RATE_LIMITED)
    if status != 200:
        raise ClaudeQuotaUnavailableError(CLAUDE_REMOTE_QUOTA_SERVER_ERROR)

    if len(body) > CLAUDE_USAGE_MAX_BYTES:
        raise ClaudeQuotaUnavailableError(CLAUDE_REMOTE_QUOTA_SERVER_ERROR)
    try:
        payload = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise ClaudeQuotaUnavailableError(CLAUDE_REMOTE_QUOTA_SERVER_ERROR) from None

    windows = windows_from_payload(payload)
    if not windows:
        raise ClaudeQuotaUnavailableError(CLAUDE_REMOTE_QUOTA_NO_WINDOWS)
    return windows


#: Claude's own words for a plan, mapped to the words its UI shows. Read from
#: ``~/.claude.json``'s ``oauthAccount`` block, which Claude Code refreshes on
#: sign-in and profile fetch; captured 2026-09-10::
#:
#:   {"oauthAccount": {"organizationType": "claude_max",
#:                     "organizationRateLimitTier": "default_claude_max_20x",
#:                     "userRateLimitTier": null, "seatTier": null, ...}}
#:
#: The usage endpoint itself states no plan at all (its top-level keys are
#: only windows, ``limits``, ``spend`` and ``extra_usage``), so this file is
#: the only non-prompting source for it. An unrecognised tier is title-cased
#: rather than dropped: a new plan name should still reach the card.
_CLAUDE_PLAN_LABELS: Final = {
    "claude_pro": "Pro",
    "claude_max": "Max",
    "claude_team": "Team",
    "claude_enterprise": "Enterprise",
    "default_claude_pro": "Pro",
    "default_claude_max_5x": "Max 5x",
    "default_claude_max_20x": "Max 20x",
    "default_claude_team": "Team",
    "default_claude_enterprise": "Enterprise",
    "pro": "Pro",
    "max": "Max",
    "max_5x": "Max 5x",
    "max_20x": "Max 20x",
    "team": "Team",
    "enterprise": "Enterprise",
}


def claude_plan_label(value: object) -> str | None:
    """One Claude tier word rendered the way Claude's own UI renders it."""
    if not isinstance(value, str) or not value.strip():
        return None
    normalized = "_".join(value.strip().lower().replace("-", "_").split())[:64]
    known = _CLAUDE_PLAN_LABELS.get(normalized)
    if known is not None:
        return known
    trimmed = normalized.removeprefix("default_").removeprefix("claude_")
    known = _CLAUDE_PLAN_LABELS.get(trimmed)
    if known is not None:
        return known
    return " ".join(part.capitalize() for part in trimmed.split("_") if part)[:64] or None


def account_facts_from_claude_config(
    home: Path | None = None,
) -> tuple[str | None, str | None]:
    """Provider plan plus private account continuity from one local read."""
    from .provider_account_identity import claude_account_metadata

    base = Path.home() if home is None else Path(home)
    raw_plan, discriminator = claude_account_metadata(base)
    return claude_plan_label(raw_plan), discriminator


def _product_model_label(model: object) -> str | None:
    if not isinstance(model, dict):
        return None
    candidates = (model.get("id"), model.get("display_name"))
    for candidate in candidates:
        if not isinstance(candidate, str):
            continue
        normalized = "-".join(candidate.strip().lower().split())
        label = _PRODUCT_MODEL_LABELS.get(normalized)
        if label is not None:
            return label
    return None


def _monthly_spend_window(payload: dict) -> dict | None:
    def percent(used: object, limit: object) -> float | None:
        if type(used) in (int, float) and type(limit) in (int, float):
            if 0 <= used <= 2**63 - 1 and 0 < limit <= 2**63 - 1:
                return 100.0 if used >= limit else used / limit * 100
        return None

    spend = payload.get("spend")
    if isinstance(spend, dict) and spend.get("enabled") is True:
        used = spend.get("used")
        limit = spend.get("limit")
        if isinstance(used, dict) and isinstance(limit, dict):
            currency = used.get("currency")
            exponent = used.get("exponent")
            if (
                isinstance(currency, str) and currency.strip() and currency == limit.get("currency")
                and type(exponent) is int and exponent >= 0 and exponent == limit.get("exponent")
            ):
                utilization = percent(used.get("amount_minor"), limit.get("amount_minor"))
                if utilization is not None:
                    return {"utilization": utilization, "resets_at": spend.get("resets_at")}

    extra = payload.get("extra_usage")
    if not isinstance(extra, dict) or extra.get("is_enabled") is not True:
        return None
    limit = extra.get("monthly_limit")
    if type(limit) not in (int, float) or not 0 < limit <= 2**63 - 1:
        return None
    utilization = percent(extra.get("used_credits"), limit)
    if utilization is None:
        utilization = extra.get("utilization")
    if type(utilization) not in (int, float) or not 0 <= utilization < math.inf:
        return None
    return {"utilization": utilization, "resets_at": extra.get("resets_at")}


def _paid_usage_open(payload: dict) -> bool | None:
    """Whether Claude keeps answering on paid usage past the plan's windows.

    Usage that is on with no monthly limit counts as open, although it has no
    window to show. None when the payload says neither on nor off.
    """
    spend, extra = payload.get("spend"), payload.get("extra_usage")
    stated = (
        spend.get("enabled") if isinstance(spend, dict) else None,
        extra.get("is_enabled") if isinstance(extra, dict) else None,
    )
    if True in stated:
        budget = _monthly_spend_window(payload)
        return budget is None or budget["utilization"] < 100
    return False if False in stated else None


def windows_from_payload(payload: object) -> list[dict]:
    """Pure and fixture-testable, tolerant of the schema's growth: known
    top-level windows plus the newer ``limits[]`` array. A last record with
    no window says whether paid usage is open, when the payload does."""
    if not isinstance(payload, dict):
        return []
    windows: list[dict] = []

    def add(
        label: str,
        entry: object,
        semantic_minutes: int | None = None,
        *,
        percent_key: str = "utilization",
    ) -> bool:
        if not isinstance(entry, dict) or len(windows) >= MAX_CLAUDE_WINDOWS:
            return False
        # Three states, and the endpoint distinguishes all three.
        #   absent  -- the key is null ("seven_day_opus": null); `add` is
        #              never reached, so no window and no lane.
        #   unknown -- the window object is there and carries no percentage
        #              key at all: present, no reading. Carried as None.
        #   stated  -- a finite number.
        # A percentage key holding a MALFORMED value is dropped, which is
        # also what lets an aliased key ("seven_day_routines") fall through
        # to its live sibling ("seven_day_cowork") instead of shadowing it.
        utilization = _finite_number(entry.get(percent_key))
        if utilization is None and percent_key in entry:
            return False
        raw_minutes = entry.get("window_minutes")
        minutes = _finite_number(raw_minutes)
        if isinstance(raw_minutes, bool) or not isinstance(raw_minutes, (int, float)):
            seconds = _finite_number(entry.get("limit_window_seconds", entry.get("window_seconds")))
            if seconds is not None:
                minutes = seconds / 60.0
        if minutes is None:
            minutes = semantic_minutes
        windows.append(
            {
                "label": label,
                "utilization": None if utilization is None else max(0.0, min(100.0, utilization)),
                "window_minutes": max(1, int(round(minutes))) if minutes is not None and minutes > 0.0 else None,
                "resets_at": (
                    entry.get("resets_at", entry.get("reset_at"))
                    if not isinstance(
                        entry.get("resets_at", entry.get("reset_at")), bool
                    )
                    and isinstance(
                        entry.get("resets_at", entry.get("reset_at")),
                        (str, int, float),
                    )
                    else None
                ),
            }
        )
        return True

    add("5-hour", payload.get("five_hour"), 5 * 60)
    add("weekly", payload.get("seven_day"), 7 * 24 * 60)
    add("Sonnet only", payload.get("seven_day_sonnet"), 7 * 24 * 60)
    add("Opus only", payload.get("seven_day_opus"), 7 * 24 * 60)
    limits = payload.get("limits")
    if isinstance(limits, list):
        seen_scopes: set[str] = set()
        for entry in limits:
            if not isinstance(entry, dict):
                continue
            kind = entry.get("kind")
            group = entry.get("group")
            if kind is None and group is None:
                scope = entry.get("scope")
                label = None
                if isinstance(scope, dict):
                    model = scope.get("model")
                    label = _product_model_label(model)
                if label is None:
                    raw_name = entry.get("name")
                    label = _PRODUCT_MODEL_LABELS.get(
                        "-".join(raw_name.strip().lower().split())
                        if isinstance(raw_name, str)
                        else ""
                    )
                add(label or "limit", entry)
                continue
            if kind != "weekly_scoped" or group != "weekly":
                continue
            scope = entry.get("scope")
            model = scope.get("model") if isinstance(scope, dict) else None
            if not isinstance(model, dict):
                continue
            name = _product_model_label(model)
            model_id = model.get("id")
            normalized_id = (
                "-".join(model_id.strip().lower().split())
                if isinstance(model_id, str)
                else ""
            )
            normalized = normalized_id or (name or "").lower()
            if (
                not name
                or normalized in {"all-models", "all_models"}
                or normalized.endswith("-all-models")
                or name.lower() == "all models"
                or normalized in seen_scopes
            ):
                continue
            seen_scopes.add(normalized)
            add(
                f"{name} only",
                entry,
                7 * 24 * 60,
                percent_key="percent",
            )

    for key in (
        "seven_day_routines",
        "seven_day_claude_routines",
        "claude_routines",
        "routines",
        "routine",
        "seven_day_cowork",
        "cowork",
    ):
        if add("Daily Routines", payload.get(key), 7 * 24 * 60):
            break

    add("Monthly spend", _monthly_spend_window(payload))
    scoped = payload.get("model_scoped")
    if isinstance(scoped, list):
        existing = {window["label"].casefold() for window in windows}
        for entry in scoped[:MAX_CLAUDE_WINDOWS]:
            if not isinstance(entry, dict):
                continue
            name = entry.get("display_name")
            if not isinstance(name, str) or not re.fullmatch(r"[\w][\w .+-]{0,63}", name.strip()):
                continue
            name = name.strip()
            label = f"{_product_model_label(entry) or name} only"
            if label.casefold() in existing:
                continue
            if entry.get("utilization") is None:
                entry = {key: value for key, value in entry.items() if key != "utilization"}
            if add(label, entry, 7 * 24 * 60):
                existing.add(label.casefold())
    paid = _paid_usage_open(payload)
    if windows and paid is not None:
        windows.append({"label": "Paid usage", "paid_usage_open": paid})
    return windows
