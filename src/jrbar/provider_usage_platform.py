"""Pure provider-accounting domain model and source selection policy."""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, replace
from enum import Enum
from typing import Final

from .provider_instances import ProviderInstanceError, ProviderInstanceKey
from .wording import quota_used_from_remaining

_PROVIDER_ID = re.compile(r"[a-z][a-z0-9-]{0,31}\Z")
_LANE_ID = re.compile(r"[a-z0-9][a-z0-9._:-]{0,127}\Z")
_SOURCE_INSTANCE_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._~:-]{0,63}\Z")
_MAX_LANES: Final = 64
#: The longest window a lane may state: a year. Anything longer is a
#: misread number, not a quota period.
MAX_WINDOW_MINUTES: Final = 366 * 24 * 60
#: A window this long is a weekly one, whatever the lane is called: six to
#: eight days, so a "7d" lane and a "weekly" lane are judged alike.
WEEKLY_WINDOW_MINUTES: Final = (6 * 24 * 60, 8 * 24 * 60)
DEFAULT_SOURCE_INSTANCE_ID: Final = "default"


#: The reason a snapshot carries while a provider's usage read is off: a
#: ``needs_consent`` state with nothing to retry, so it is never "degraded".
USAGE_OFF_REASON: Final = "usage_not_turned_on"

#: What `jrbar providers status` and the menu say for it.
USAGE_OFF_WORDS: Final = "off (not turned on)"


class ProviderSourceState(str, Enum):
    DISABLED = "disabled"
    READY = "ready"
    NEEDS_CONSENT = "needs_consent"
    NEEDS_SIGN_IN = "needs_sign_in"
    SOURCE_NOT_FOUND = "source_not_found"
    UNAVAILABLE = "unavailable"
    RATE_LIMITED = "rate_limited"
    STALE = "stale"
    ERROR = "error"
    UNSUPPORTED = "unsupported"


_ACTIONABLE_STATES = frozenset(
    {
        ProviderSourceState.NEEDS_CONSENT,
        ProviderSourceState.NEEDS_SIGN_IN,
        ProviderSourceState.SOURCE_NOT_FOUND,
        ProviderSourceState.UNAVAILABLE,
        ProviderSourceState.RATE_LIMITED,
        ProviderSourceState.ERROR,
    }
)


@dataclass(frozen=True, slots=True)
class ProviderDescriptor:
    provider_id: str
    label: str
    source_order: tuple[str, ...]
    supports_browser_sources: bool
    supports_local_tokens: bool
    supports_quota: bool
    #: True when every reading this provider's collector makes names the
    #: account it was read for (a private ``account_discriminator``). For
    #: such a provider a reading WITHOUT one proves nothing about the
    #: account, so it is never compared with, kept for or restored over any
    #: other reading (``same_account``). False for a provider that names its
    #: account only sometimes or never; its readings follow the same rule by
    #: whatever they do name.
    names_account: bool = False

    def __post_init__(self) -> None:
        if (
            not isinstance(self.provider_id, str)
            or _PROVIDER_ID.fullmatch(self.provider_id) is None
            or not isinstance(self.label, str)
            or not self.label.strip()
            or type(self.source_order) is not tuple
            or not self.source_order
            or len(self.source_order) != len(set(self.source_order))
            or not all(
                isinstance(source, str)
                and _LANE_ID.fullmatch(source) is not None
                for source in self.source_order
            )
            or type(self.supports_browser_sources) is not bool
            or type(self.supports_local_tokens) is not bool
            or type(self.supports_quota) is not bool
            or type(self.names_account) is not bool
        ):
            raise ValueError("invalid provider descriptor")


_PROVIDER_DESCRIPTORS: Final = (
    ProviderDescriptor(
        "codex",
        "Codex",
        ("codex-auth", "codex-rollouts", "codex-app-server"),
        False,
        True,
        True,
    ),
    ProviderDescriptor(
        "claude",
        "Claude",
        ("claude-keychain", "claude-oauth", "claude-transcripts"),
        # No Claude collector reads a browser session.
        False,
        True,
        True,
        # The account is the email in ~/.claude.json, salted and hashed.
        names_account=True,
    ),
    ProviderDescriptor(
        "cursor",
        "Cursor",
        ("cursor-app-auth", "cursor-account-api", "cursor-browser"),
        True,
        False,
        True,
    ),
    ProviderDescriptor(
        "devin",
        "Devin",
        ("devin-keychain", "devin-browser", "devin-account-api"),
        True,
        False,
        True,
    ),
    ProviderDescriptor(
        "grok",
        "Grok",
        ("grok-auth", "grok-rpc", "grok-billing"),
        # No Grok collector reads a browser session.
        False,
        True,
        True,
        # The account is the email on the CLI sign-in, salted and hashed.
        names_account=True,
    ),
    ProviderDescriptor(
        "antigravity",
        "Antigravity",
        ("antigravity-app", "agy-cli", "agy-server", "antigravity-oauth"),
        False,
        # Antigravity keeps no token history on this Mac.
        False,
        True,
    ),
    ProviderDescriptor(
        "opencode",
        "OpenCode",
        # OpenCode Go's usage endpoint is the only quota source; the local
        # database gives token totals only.
        ("opencode-go-api", "opencode-db"),
        False,
        True,
        True,
        names_account=True,
    ),
    ProviderDescriptor(
        "factory",
        "Factory",
        ("factory-web-session", "factory-api-key", "factory-billing-limits", "factory-subscription-usage"),
        False,
        False,
        True,
        # The account is the user and organization ids on the sign-in.
        names_account=True,
    ),
    ProviderDescriptor(
        "openai-api",
        "OpenAI API",
        ("openai-admin-key", "openai-usage-api"),
        False,
        # Its token totals come from OpenAI's servers, not from this Mac.
        False,
        # The organization usage API reports tokens and cost, never a quota
        # window, so the card says "no quota source" rather than an empty meter.
        False,
    ),
    # Kimi and Kilo track credential provenance. Kiro names its profile.
    ProviderDescriptor(
        "kimi", "Kimi Code", ("kimi-code-api", "kimi-web", "kimi-cli"), False, False, True,
        names_account=True,
    ),
    ProviderDescriptor(
        "kilo", "Kilo", ("kilo-cli", "kilo-api"), False, False, True,
        names_account=True,
    ),
    ProviderDescriptor(
        "kiro", "Kiro", ("kiro-cli-api",), False, False, True,
        names_account=True,
    ),
)


def provider_descriptors() -> tuple[ProviderDescriptor, ...]:
    return _PROVIDER_DESCRIPTORS


def provider_descriptor(provider_id: str) -> ProviderDescriptor:
    for descriptor in _PROVIDER_DESCRIPTORS:
        if descriptor.provider_id == provider_id:
            return descriptor
    raise ValueError(f"unsupported native provider: {provider_id}")


@dataclass(frozen=True, slots=True)
class UsageLane:
    provider_id: str
    lane_id: str
    label: str
    remaining_percent: float | None
    reset_at: float | None
    scope: str
    model: str | None
    feature: str | None
    bindable: bool
    source_id: str
    #: How long this lane's window is, in minutes, when the provider says so
    #: or the parser knows it (a 5-hour window, a 7-day window, a billing
    #: period with a stated start and end). Pace and the weekly-reset rule
    #: read the period from here, not from the lane's name. None means the
    #: length is unknown, and nothing is inferred from it.
    window_minutes: float | None = None

    def __post_init__(self) -> None:
        if (
            _PROVIDER_ID.fullmatch(self.provider_id or "") is None
            or _LANE_ID.fullmatch(self.lane_id or "") is None
            or not isinstance(self.label, str)
            or not self.label.strip()
            or not isinstance(self.scope, str)
            or not self.scope.strip()
            or not isinstance(self.source_id, str)
            or _LANE_ID.fullmatch(self.source_id) is None
            or type(self.bindable) is not bool
        ):
            raise ValueError("invalid usage lane")
        if self.remaining_percent is not None and (
            isinstance(self.remaining_percent, bool)
            or not isinstance(self.remaining_percent, (int, float))
            or not math.isfinite(float(self.remaining_percent))
            or not 0.0 <= float(self.remaining_percent) <= 100.0
        ):
            raise ValueError("remaining_percent must be between 0 and 100")
        if self.reset_at is not None and (
            isinstance(self.reset_at, bool)
            or not isinstance(self.reset_at, (int, float))
            or not math.isfinite(float(self.reset_at))
            or float(self.reset_at) < 0.0
        ):
            raise ValueError("reset_at must be a finite nonnegative timestamp")
        if self.window_minutes is not None and (
            isinstance(self.window_minutes, bool)
            or not isinstance(self.window_minutes, (int, float))
            or not math.isfinite(float(self.window_minutes))
            or not 0.0 < float(self.window_minutes) <= MAX_WINDOW_MINUTES
        ):
            raise ValueError("window_minutes must be a positive length of at most a year")
        if self.model is not None and (
            not isinstance(self.model, str) or not self.model.strip()
        ):
            raise ValueError("model must be a nonempty string")
        if self.feature is not None and (
            not isinstance(self.feature, str) or not self.feature.strip()
        ):
            raise ValueError("feature must be a nonempty string")
        object.__setattr__(
            self,
            "remaining_percent",
            None if self.remaining_percent is None else float(self.remaining_percent),
        )
        object.__setattr__(
            self,
            "reset_at",
            None if self.reset_at is None else float(self.reset_at),
        )
        object.__setattr__(
            self,
            "window_minutes",
            None if self.window_minutes is None else float(self.window_minutes),
        )


def same_account(before: ProviderUsageSnapshot, after: ProviderUsageSnapshot) -> bool:
    """Whether two readings of one provider were read for the same account.

    The one rule every usage consumer applies before it compares, keeps or
    restores a reading against another: threshold crossings, reset detection
    and confirmation, the edge baseline, the last good reading and saved
    state. A reading from a different account never alerts against, merges
    with or restores over another account's reading.

    - The private account names (``account_discriminator``) must be equal:
      two different ones are two accounts, and a named reading cannot be
      tied to an unnamed one.
    - The display labels (``account_label``) must be equal too: a reading
      that says it is for another email is for another account.
    - A provider whose descriptor says it names its account on every reading
      (``names_account``) proves nothing with an unnamed reading, so such a
      reading matches nothing.

    A provider that names no account at all (no discriminator, no label) is
    therefore one account per source instance, which is all it can show.
    """
    if before.identity != after.identity:
        return False
    return accounts_match(
        after.provider_id,
        before.account_discriminator,
        before.account_label,
        after.account_discriminator,
        after.account_label,
    )


def accounts_match(
    provider_id: str,
    before_discriminator: str | None,
    before_label: str | None,
    after_discriminator: str | None,
    after_label: str | None,
) -> bool:
    """``same_account`` on the account fields alone, for records (a saved
    reset candidate) that carry the fields but not a whole snapshot."""
    if before_discriminator != after_discriminator or before_label != after_label:
        return False
    return after_discriminator is not None or not provider_descriptor(provider_id).names_account


def may_carry_forward(previous: ProviderUsageSnapshot, failure: ProviderUsageSnapshot) -> bool:
    """Whether a failed read may show ``previous`` as its last good reading,
    marked stale.

    ``same_account`` for a read that failed: the private account names must
    be equal, and a provider that always names its account carries nothing
    for a failure that names none. A failure seldom learns the account's
    display name, so a missing label says nothing; a label that differs
    names another account, and that account never shows these numbers.
    """
    if previous.identity != failure.identity:
        return False
    if previous.account_discriminator != failure.account_discriminator:
        return False
    if failure.provider_id == "codex" and failure.reason_code == "account_identity_unavailable":
        return False
    if failure.account_discriminator is None and provider_descriptor(failure.provider_id).names_account:
        return False
    return failure.account_label is None or failure.account_label == previous.account_label


def names_an_account(snapshot: ProviderUsageSnapshot) -> bool:
    """Whether a reading says which account it is for at all."""
    return snapshot.account_discriminator is not None or snapshot.account_label is not None


def account_display_label(value: object) -> str | None:
    """Keep names; discard URL paths, generated ids and placeholder labels."""
    if not isinstance(value, str) or not value.strip():
        return None
    label = value.strip()
    if len(label) > 200 or any(ord(char) < 32 or ord(char) == 127 for char in label):
        return None
    lowered = label.lower()
    if lowered.startswith(("org/", "organizations/", "org-", "org_", "your-organization", "your-workspace")):
        return None
    if re.fullmatch(r"[0-9a-fA-F-]{8,}", label) or re.search(r"[-_][0-9a-fA-F]{8,}$", label):
        return None
    return label


@dataclass(frozen=True, slots=True)
class ProviderUsageSnapshot:
    provider_id: str
    account_label: str | None
    observed_at: float
    state: ProviderSourceState
    reason_code: str | None
    action_label: str | None
    lanes: tuple[UsageLane, ...]
    input_tokens: int
    cached_input_tokens: int
    output_tokens: int
    model_count: int
    estimated_cost_usd: float | None
    cache_savings_usd: float | None
    credits_remaining: float | None
    incident: str | None
    source_instance_id: str = DEFAULT_SOURCE_INSTANCE_ID
    #: The plan the PROVIDER says this account is on, in the provider's own
    #: words ("pro", "max_20x", "team"). Which windows an account has is a
    #: property of its plan -- a ChatGPT Pro account's Codex limit has only a
    #: weekly window, a Plus account's has a 5-hour one too -- so the plan is
    #: carried as a fact rather than inferred from which lanes happened to
    #: arrive. None means no source stated it; it is never guessed.
    account_plan: str | None = None
    #: Unused limit-reset credits the provider says this account holds (a
    #: Codex reset credit), counted read-only: JR-Bar never redeems one.
    #: None when no source stated a count.
    reset_credits: int | None = None
    #: Private stable account scope. None means the collector cannot prove
    #: continuity, so caches and reset detectors must not bridge observations.
    account_discriminator: str | None = None
    #: When the numbers on this snapshot (the lanes, the tokens, the cost)
    #: were actually read, in epoch seconds. ``observed_at`` is when the
    #: daemon last ASKED: a retained stale reading is re-stamped with the
    #: failed poll's time so retry gates and reset detectors see the attempt,
    #: which would make hours-old numbers look minutes old. None means the
    #: numbers were read at ``observed_at`` (every live reading); it is set
    #: only when an older reading is carried forward, and never invented.
    read_at: float | None = None
    token_history_state: str | None = None
    #: Whether this account keeps working on paid usage once a plan window is
    #: empty: True while that is on with room left, False when the provider
    #: says it is off or used up, None when it said neither. Only a live
    #: reading carries it; it is not saved or sent to another Mac.
    paid_usage_open: bool | None = None

    def __post_init__(self) -> None:
        provider_descriptor(self.provider_id)
        object.__setattr__(self, "account_label", account_display_label(self.account_label))
        if self.token_history_state not in (None, "ready", "stale", "building", "failed", "disk_full", "damaged", "over_cap"):
            raise ValueError("invalid token history state")
        if self.reset_credits is not None and (
            type(self.reset_credits) is not int or not 0 <= self.reset_credits <= 10_000
        ):
            raise ValueError("reset_credits must be a small nonnegative integer")
        try:
            instance_key = ProviderInstanceKey(
                self.provider_id,
                self.source_instance_id,
            )
        except ProviderInstanceError as exc:
            raise ValueError("invalid provider usage snapshot instance") from exc
        if (
            isinstance(self.observed_at, bool)
            or not isinstance(self.observed_at, (int, float))
            or not math.isfinite(float(self.observed_at))
            or float(self.observed_at) < 0.0
            or type(self.state) is not ProviderSourceState
            or not isinstance(self.source_instance_id, str)
            or _SOURCE_INSTANCE_ID.fullmatch(self.source_instance_id) is None
            or type(self.lanes) is not tuple
            or (
                self.account_discriminator is not None
                and (
                    not isinstance(self.account_discriminator, str)
                    or _LANE_ID.fullmatch(self.account_discriminator) is None
                )
            )
            or (
                self.account_plan is not None
                and (
                    not isinstance(self.account_plan, str)
                    or not self.account_plan.strip()
                    or len(self.account_plan) > 64
                )
            )
            or len(self.lanes) > _MAX_LANES
            or not all(
                type(lane) is UsageLane and lane.provider_id == self.provider_id
                for lane in self.lanes
            )
        ):
            raise ValueError("invalid provider usage snapshot")
        if len({lane.lane_id for lane in self.lanes}) != len(self.lanes):
            raise ValueError("duplicate usage lane")
        counts = (
            self.input_tokens,
            self.cached_input_tokens,
            self.output_tokens,
            self.model_count,
        )
        if any(type(value) is not int or value < 0 for value in counts):
            raise ValueError("usage counts must be nonnegative integers")
        for name in ("estimated_cost_usd", "cache_savings_usd", "credits_remaining"):
            value = getattr(self, name)
            if value is not None and (
                isinstance(value, bool)
                or not isinstance(value, (int, float))
                or not math.isfinite(float(value))
                or float(value) < 0.0
            ):
                raise ValueError(f"{name} must be a finite nonnegative value")
        # Not held to `read_at <= observed_at`: a clock that stepped back
        # must not make a saved snapshot unconstructible. The wire clamps it.
        if self.read_at is not None and (
            isinstance(self.read_at, bool)
            or not isinstance(self.read_at, (int, float))
            or not math.isfinite(float(self.read_at))
            or float(self.read_at) < 0.0
        ):
            raise ValueError("read_at must be a finite nonnegative time")
        if self.state in _ACTIONABLE_STATES and not (
            isinstance(self.action_label, str) and self.action_label.strip()
        ):
            raise ValueError("actionable provider state requires an action")
        if self.state is ProviderSourceState.READY and self.reason_code is not None:
            raise ValueError("ready provider state cannot carry a failure reason")
        if self.state is ProviderSourceState.STALE and not self.lanes:
            raise ValueError("stale provider state requires last-known-good lanes")
        if self.reason_code is not None and (
            not isinstance(self.reason_code, str)
            or _LANE_ID.fullmatch(self.reason_code) is None
        ):
            raise ValueError("invalid provider reason code")
        object.__setattr__(self, "observed_at", float(self.observed_at))
        if self.read_at is not None:
            object.__setattr__(self, "read_at", float(self.read_at))
        object.__setattr__(
            self,
            "source_instance_id",
            instance_key.source_instance_id.value,
        )

    @property
    def identity(self) -> tuple[str, str]:
        """The exact non-display key for this provider usage snapshot."""
        return self.provider_id, self.source_instance_id

    @property
    def effective_read_at(self) -> float:
        """When these numbers were read: ``read_at``, else ``observed_at``."""
        return self.observed_at if self.read_at is None else self.read_at


def _model_from_lane(lane_id: str, label: str) -> str | None:
    text = f"{lane_id} {label}".lower()
    for model in ("fable", "opus", "sonnet", "spark", "gemini", "gpt"):
        if model in text:
            return model
    return None


def normalize_dynamic_lane(
    *,
    provider_id: str,
    lane_id: str,
    label: str,
    remaining_percent: float | None,
    reset_at: float | None,
    source_id: str,
    known_lane_ids: set[str] | frozenset[str],
    scope: str = "all",
    model: str | None = None,
    feature: str | None = None,
    window_minutes: float | None = None,
) -> UsageLane:
    known = lane_id in known_lane_ids
    clean_label = label.strip()[:64] or lane_id[:64]
    inferred_model = model or _model_from_lane(lane_id, clean_label)
    return UsageLane(
        provider_id=provider_id,
        lane_id=lane_id,
        label=clean_label,
        remaining_percent=remaining_percent,
        reset_at=reset_at,
        scope=scope,
        model=inferred_model,
        feature=feature,
        bindable=known,
        source_id=source_id,
        window_minutes=window_minutes,
    )


def is_weekly_window(lane: UsageLane) -> bool:
    """Whether this lane's own window is a week long.

    Read from the lane's stated window, so Factory's ``standard-7d`` and
    Antigravity's ``gemini-weekly`` count alike. A lane that states no
    window falls back to the canonical ids a reading saved before lanes
    carried their window used.
    """
    minutes = lane_window_minutes(lane)
    if minutes is None:
        return False
    low, high = WEEKLY_WINDOW_MINUTES
    return low <= minutes <= high


def lane_window_minutes(lane: object) -> float | None:
    """The lane's window length in minutes, or None when it is unknown.

    The lane's own ``window_minutes`` wins. A lane read before lanes carried
    their window (a saved reading, a peer on an older build) falls back to
    the canonical ids every parser used for those windows.
    """
    stated = getattr(lane, "window_minutes", None)
    if isinstance(stated, (int, float)) and not isinstance(stated, bool) and stated > 0:
        return float(stated)
    return LEGACY_WINDOW_MINUTES_BY_LANE_ID.get(getattr(lane, "lane_id", ""))


#: The window lengths older readings imply by their lane id alone. Only a
#: fallback for lanes that do not state their window: a new parser states it
#: on the lane instead of adding a row here.
LEGACY_WINDOW_MINUTES_BY_LANE_ID: Final = {
    "five-hour": 5 * 60,
    "weekly": 7 * 24 * 60,
    "weekly-opus": 7 * 24 * 60,
    "weekly-sonnet": 7 * 24 * 60,
    "fable-only": 7 * 24 * 60,
    "monthly": 30 * 24 * 60,
    "daily": 24 * 60,
    "gemini-weekly": 7 * 24 * 60,
    "claude-gpt-weekly": 7 * 24 * 60,
}


def select_authoritative_snapshot(
    candidates: tuple[ProviderUsageSnapshot, ...],
    *,
    last_known_good: ProviderUsageSnapshot | None = None,
) -> ProviderUsageSnapshot:
    if type(candidates) is not tuple or not candidates:
        if last_known_good is None:
            raise ValueError("provider source selection requires a candidate")
        return replace(
            last_known_good,
            state=ProviderSourceState.STALE,
            reason_code="source_unavailable",
            action_label="Retry",
        )
    provider_ids = {candidate.provider_id for candidate in candidates}
    if len(provider_ids) != 1:
        raise ValueError("provider source candidates must share one provider")

    for candidate in candidates:
        if candidate.state is ProviderSourceState.READY:
            return candidate

    for candidate in candidates:
        if candidate.state is ProviderSourceState.STALE:
            return candidate

    for candidate in candidates:
        # "This account has no quota" is an answer, not a failed read: old
        # lanes are not a stale reading of something that exists.
        if candidate.state is ProviderSourceState.UNSUPPORTED:
            return candidate

    if last_known_good is not None:
        if last_known_good.provider_id not in provider_ids:
            raise ValueError("last-known-good provider does not match candidates")
        failure = candidates[0]
        return replace(
            last_known_good,
            observed_at=failure.observed_at,
            # The attempt failed now; the numbers are as old as they were.
            read_at=last_known_good.effective_read_at,
            state=ProviderSourceState.STALE,
            reason_code=failure.reason_code or "source_unavailable",
            action_label=failure.action_label or "Retry",
        )

    return candidates[0]


#: A Codex window with no turn in it yet: see ``without_codex_placeholder``.
CODEX_PLACEHOLDER_REASON: Final = "reading_evidence_missing"
#: How far short of a whole window a placeholder's reset may fall: the
#: provider's clock, the request and the rounding of its timestamps.
CODEX_PLACEHOLDER_TOLERANCE_SECONDS: Final = 120.0


def without_codex_placeholder(
    snapshot: ProviderUsageSnapshot,
    previous: ProviderUsageSnapshot | None,
) -> ProviderUsageSnapshot:
    """Replace Codex's answer for a window nobody has started.

    Until the first turn Codex sends "0% used" with a reset one whole window
    from now, whatever the account really has left. That number counts only
    when ``previous``, the last good reading of the same account, explains
    it: the window it measured has run out its time, or was already full.
    Otherwise the last reading of that window stays and the snapshot is
    stale, or, with no such reading, the window has none.
    """
    if snapshot.provider_id != "codex":
        return snapshot
    read_at = snapshot.effective_read_at
    before = {} if previous is None else {
        lane.lane_id: lane
        for lane in previous.lanes
        if lane.remaining_percent is not None
    }
    lanes = []
    held = False
    for lane in snapshot.lanes:
        minutes = lane_window_minutes(lane)
        if (
            lane.remaining_percent == 100.0
            and lane.reset_at is not None
            and minutes is not None
            and lane.reset_at - read_at >= minutes * 60.0 - CODEX_PLACEHOLDER_TOLERANCE_SECONDS
        ):
            prior = before.get(lane.lane_id)
            if prior is None:
                lane = replace(lane, remaining_percent=None, reset_at=None)
            elif prior.remaining_percent < 99.5 and (prior.reset_at is None or prior.reset_at > read_at):
                lane = prior
                held = True
        lanes.append(lane)
    if tuple(lanes) == snapshot.lanes:
        return snapshot
    if not held:
        return replace(snapshot, lanes=tuple(lanes))
    return replace(
        snapshot,
        lanes=tuple(lanes),
        # One row is that old, so the card may not claim to be newer.
        read_at=previous.effective_read_at,
        state=ProviderSourceState.STALE,
        reason_code=CODEX_PLACEHOLDER_REASON,
        action_label="Retry",
    )


def most_constrained_lane(
    snapshot: ProviderUsageSnapshot,
    *,
    now: float | None = None,
) -> UsageLane | None:
    """The bindable, measured lane with the least headroom.

    With ``now``, a lane whose reset has passed (``reset_at <= now``) is not
    eligible: it describes a window that is over, so however full it last
    read it is no constraint on the window running now. A lane with no reset
    time is never lapsed. Without ``now`` every measured lane competes, which
    is what the reset watch and the menu rows want: they need the lapsed lane
    to time the next read and to say "reset passed".
    """
    eligible = tuple(
        lane
        for lane in snapshot.lanes
        if lane.bindable
        and lane.remaining_percent is not None
        and (now is None or lane.reset_at is None or lane.reset_at > now)
    )
    return min(eligible, key=lambda lane: lane.remaining_percent) if eligible else None


def is_invented_antigravity_lane(
    provider_id: object,
    lane_id: object,
    source_id: object,
) -> bool:
    """The "Antigravity CLI 100% left" lane older builds made up.

    Nothing ever measured it: it came from the Gemini CLI's sign-in file, not
    from Antigravity's quota server, and it was saved to disk. Real Antigravity
    lanes come from the app or CLI. Takes the three ids so a saved-file
    row (a plain dict) and a ``UsageLane`` are judged by one rule.
    """
    return (
        provider_id == "antigravity"
        and lane_id == "cli"
        and source_id == "antigravity-oauth"
    )


def is_invented_antigravity_reading(snapshot: ProviderUsageSnapshot) -> bool:
    """A snapshot carrying the lane no server ever measured."""
    return any(
        is_invented_antigravity_lane(snapshot.provider_id, lane.lane_id, lane.source_id)
        for lane in snapshot.lanes
    )


def provider_usage_identity(snapshot: ProviderUsageSnapshot) -> tuple[str, str]:
    """Return the composite identity used by stores, sync, and projections."""
    if type(snapshot) is not ProviderUsageSnapshot:
        raise ValueError("invalid provider usage snapshot")
    return snapshot.identity


def provider_status_line(snapshot: ProviderUsageSnapshot) -> str:
    label = provider_descriptor(snapshot.provider_id).label
    state_text = {
        ProviderSourceState.DISABLED: "off",
        ProviderSourceState.READY: "ready",
        ProviderSourceState.NEEDS_CONSENT: "permission required",
        ProviderSourceState.NEEDS_SIGN_IN: "sign-in required",
        ProviderSourceState.SOURCE_NOT_FOUND: "source not found",
        ProviderSourceState.UNAVAILABLE: "unavailable",
        ProviderSourceState.RATE_LIMITED: "temporarily rate limited",
        ProviderSourceState.STALE: "stale",
        ProviderSourceState.ERROR: "error",
        ProviderSourceState.UNSUPPORTED: "unsupported",
    }[snapshot.state]
    if snapshot.reason_code == USAGE_OFF_REASON:
        state_text = USAGE_OFF_WORDS
    if snapshot.state in {ProviderSourceState.READY, ProviderSourceState.STALE}:
        lane = most_constrained_lane(snapshot)
        if lane is not None:
            state_text = f"{lane.label} {quota_used_from_remaining(lane.remaining_percent)}"
            if snapshot.state is ProviderSourceState.STALE:
                state_text += " · stale"
    return f"{label} · {state_text}"


def failure_snapshot(
    provider_id: str,
    *,
    observed_at: float,
    state: ProviderSourceState,
    reason: str,
    action: str,
) -> ProviderUsageSnapshot:
    """A snapshot that carries a reason and a fix and no reading."""
    return ProviderUsageSnapshot(
        provider_id=provider_id,
        account_label=None,
        observed_at=observed_at,
        state=state,
        reason_code=reason,
        action_label=action,
        lanes=(),
        input_tokens=0,
        cached_input_tokens=0,
        output_tokens=0,
        model_count=0,
        estimated_cost_usd=None,
        cache_savings_usd=None,
        credits_remaining=None,
        incident=None,
    )


__all__ = [
    "CODEX_PLACEHOLDER_REASON",
    "DEFAULT_SOURCE_INSTANCE_ID",
    "USAGE_OFF_REASON",
    "USAGE_OFF_WORDS",
    "ProviderDescriptor",
    "ProviderSourceState",
    "ProviderUsageSnapshot",
    "UsageLane",
    "accounts_match",
    "failure_snapshot",
    "is_invented_antigravity_lane",
    "is_invented_antigravity_reading",
    "is_weekly_window",
    "lane_window_minutes",
    "may_carry_forward",
    "most_constrained_lane",
    "names_an_account",
    "normalize_dynamic_lane",
    "provider_descriptor",
    "provider_descriptors",
    "provider_status_line",
    "provider_usage_identity",
    "same_account",
    "select_authoritative_snapshot",
    "without_codex_placeholder",
]
