"""Bounded parsers that map provider-owned usage payloads into JR-Bar facts."""

from __future__ import annotations

import re
from dataclasses import replace
from typing import Any

from .models import parse_utc_datetime
from .provider_usage_platform import (
    ProviderSourceState,
    ProviderUsageSnapshot,
    UsageLane,
    normalize_dynamic_lane,
)
from .reset_policy import _finite_number as _number

_MILLISECONDS_EPOCH_THRESHOLD = 100_000_000_000.0


def _reset_epoch(value: object) -> float | None:
    number = _number(value)
    if number is not None:
        if number < 0.0:
            return None
        # Milliseconds when it could not be seconds (year 5138 and later).
        return number / 1000.0 if number >= _MILLISECONDS_EPOCH_THRESHOLD else number
    if not isinstance(value, str) or len(value) > 128:
        return None
    parsed = parse_utc_datetime(value)
    if parsed is None:
        return None
    epoch = parsed.timestamp()
    return epoch if epoch >= 0.0 else None


def _used_percent(value: object) -> float | None:
    if not isinstance(value, dict):
        return None
    # "utilization" is what claude_quota.windows_from_payload emits (the
    # OAuth endpoint's own name for used-percent). parse_claude_usage
    # read only "used_percent" for months: every lane's remaining was
    # None and the menu row degraded to "Claude · ready" with no numbers.
    for key in ("used_percent", "usedPercent", "usagePercent", "percentUsed", "utilization"):
        number = _number(value.get(key))
        if number is not None:
            return max(0.0, min(100.0, number))
    used = _number(value.get("used"))
    limit = _number(value.get("limit"))
    if used is not None and limit is not None and limit > 0.0:
        return max(0.0, min(100.0, used / limit * 100.0))
    return None


def _remaining_from_entry(value: object) -> float | None:
    used = _used_percent(value)
    return None if used is None else 100.0 - used


def _distinct_lanes(lanes: list[UsageLane]) -> tuple[UsageLane, ...]:
    """One lane per id, so one repeated window cannot discard a whole reading.

    A provider can name one window twice: Claude's ``seven_day_sonnet`` and
    the same model's weekly cap in ``limits[]``, or two Gemini buckets for
    one model. A snapshot with two lanes of one id is refused outright, and
    the refusal threw away every other lane with it.

    The first lane keeps the id. A later lane that reads exactly the same
    (same remaining percentage, same reset) is the same window again and is
    dropped. A later lane that reads differently is a different window under
    a clashing name: it is kept, under the id with ``-2``, ``-3`` ... and a
    label that says so, and it is never bindable, so it can be seen but can
    never stand in for the first as the account's ceiling.
    """
    kept: list[UsageLane] = []
    taken: set[str] = set()
    #: The lanes kept under each id the provider asked for, renamed or not.
    seen: dict[str, list[UsageLane]] = {}
    for lane in lanes:
        group = seen.setdefault(lane.lane_id, [])
        if any(
            item.remaining_percent == lane.remaining_percent
            and item.reset_at == lane.reset_at
            for item in group
        ):
            continue
        shown = lane
        if lane.lane_id in taken:
            number = 2
            while True:
                suffix = f"-{number}"
                lane_id = f"{lane.lane_id[: 128 - len(suffix)]}{suffix}"
                if lane_id not in taken:
                    break
                number += 1
            shown = replace(
                lane,
                lane_id=lane_id,
                label=f"{lane.label} ({number})",
                bindable=False,
            )
        taken.add(shown.lane_id)
        group.append(shown)
        kept.append(shown)
    return tuple(kept)


def _snapshot(
    provider_id: str,
    *,
    observed_at: float,
    lanes: tuple[UsageLane, ...] = (),
    account_label: str | None = None,
    account_plan: str | None = None,
    account_discriminator: str | None = None,
    input_tokens: int = 0,
    cached_input_tokens: int = 0,
    output_tokens: int = 0,
    model_count: int = 0,
    estimated_cost_usd: float | None = None,
    cache_savings_usd: float | None = None,
    credits_remaining: float | None = None,
    incident: str | None = None,
) -> ProviderUsageSnapshot:
    return ProviderUsageSnapshot(
        provider_id=provider_id,
        account_label=account_label,
        account_plan=account_plan,
        account_discriminator=account_discriminator,
        observed_at=observed_at,
        state=ProviderSourceState.READY,
        reason_code=None,
        action_label=None,
        # Every parser builds its reading here, so one window a provider
        # names twice can never refuse the whole reading.
        lanes=_distinct_lanes(list(lanes)),
        input_tokens=input_tokens,
        cached_input_tokens=cached_input_tokens,
        output_tokens=output_tokens,
        model_count=model_count,
        estimated_cost_usd=estimated_cost_usd,
        cache_savings_usd=cache_savings_usd,
        credits_remaining=credits_remaining,
        incident=incident,
    )


#: The limit families whose ``primary``/``secondary`` name the ACCOUNT's own
#: Codex windows. Mirrors ``usage_stats.CODEX_ACCOUNT_LIMIT_IDS``; kept here
#: so this module stays importable on its own.
CODEX_ACCOUNT_LIMIT_IDS = frozenset({"codex"})


#: The length of each named period, in minutes.
PERIOD_MINUTES = {
    "five-hour": 5 * 60,
    "daily": 24 * 60,
    "weekly": 7 * 24 * 60,
    "monthly": 30 * 24 * 60,
}


def _window_minutes(stated: float | None, period: str | None) -> float | None:
    """A lane's window length: what the provider stated, else the length of
    the period the parser recognised (``five-hour``, ``daily``, ``weekly``,
    ``monthly``), else None. Never guessed from anything else."""
    from .provider_usage_platform import MAX_WINDOW_MINUTES

    if stated is not None and 0.0 < stated <= MAX_WINDOW_MINUTES:
        return float(stated)
    return None if period is None else PERIOD_MINUTES.get(period)


def _ascii_slug(value: str, fallback: str) -> str:
    """Lowercase letters, digits and single hyphens, at most 48 characters:
    always a valid piece of a lane id, whatever a provider names a group."""
    slug = re.sub(r"[^a-z0-9]+", "-", value.lower())[:48].strip("-")
    return slug or fallback


def _slug(value: str, fallback: str) -> str:
    slug = "-".join(
        part for part in value.lower().replace("_", "-").replace(".", "-").split() if part
    )
    slug = "".join(char for char in slug if char.isalnum() or char in "-.:")[:96].strip("-")
    return slug or fallback


def _codex_product_name(entry: dict, raw_label: str) -> str:
    """The short product name for a model-scoped Codex sub-cap.

    Real payloads name these families as model ids -- ``limitName``
    ``"GPT-5.3-Codex-Spark"`` under ``limitId`` ``"codex_bengalfox"``. The
    row has to read "Spark Weekly", not the whole model id, so the trailing
    word wins when the name is a hyphenated model id.
    """
    for key in ("limit_name", "limit_id"):
        value = entry.get(key)
        if not isinstance(value, str) or not value.strip():
            continue
        name = value.strip()[:128]
        parts = [part for part in name.replace("_", "-").split("-") if part]
        if len(parts) > 2 and parts[-1].isalpha():
            return parts[-1].capitalize() if parts[-1].islower() else parts[-1]
        return name
    return raw_label


def parse_codex_usage(
    *,
    windows: list[dict] | tuple[dict, ...],
    observed_at: float,
    input_tokens: int = 0,
    cached_input_tokens: int = 0,
    output_tokens: int = 0,
    model_count: int = 0,
    estimated_cost_usd: float | None = None,
    cache_savings_usd: float | None = None,
    account_label: str | None = None,
    account_plan: str | None = None,
    source_id: str = "codex-rollouts",
) -> ProviderUsageSnapshot:
    """Codex windows -> lanes. Three states, never two.

    A window the payload does not carry produces NO lane (Codex states
    absence explicitly: ``"secondary": null`` on a plan whose account limit
    has only a weekly window). A window that is present and states no
    percentage produces a lane whose ``remaining_percent`` is ``None`` --
    unknown, which downstream renders as "no reading", not as spent. Only a
    stated percentage produces a number, and 0 % remaining then means the
    window really is exhausted.
    """
    lanes: list[UsageLane] = []
    credits_remaining: float | None = None
    for index, entry in enumerate(tuple(windows)[:64]):
        if not isinstance(entry, dict):
            continue
        balance = _number(entry.get("credits_balance"))
        if balance is not None:
            # Banked credits: a balance, not a window -- no lane.
            credits_remaining = balance
            continue
        raw_label = str(entry.get("label") or f"limit-{index + 1}").strip()
        minutes = _number(entry.get("window_minutes"))
        normalized = raw_label.lower()
        limit_id = entry.get("limit_id")
        # Which family this window belongs to decides whether it may claim an
        # ACCOUNT lane. Every family uses the same primary/secondary key
        # names, so a Spark sub-cap's `primary` (300 minutes) reads exactly
        # like an account 5-hour ceiling -- and did, on a Pro account whose
        # account limit has no 5-hour window at all, as a red "5-hour · 100%"
        # that never moved because that lane never existed.
        account_family = entry.get("account_limit") is not False and (
            not isinstance(limit_id, str)
            or not limit_id
            or limit_id in CODEX_ACCOUNT_LIMIT_IDS
        )
        # For POSITIONAL labels the DURATION names the window. After the
        # Codex/ChatGPT account merge the CLI reports the WEEKLY window
        # as "primary" (window_minutes 10080, no 5-hour at all on Pro),
        # and the old primary->five-hour rule labeled a week's budget
        # "5-hour" -- usage that "never updates" because the real lane
        # never existed. Product-scoped labels ("Spark Weekly") keep
        # their own dynamic lanes untouched.
        positional = normalized in {
            "primary",
            "secondary",
            "limit",
            f"limit-{index + 1}",
        }
        horizon: tuple[str, str] | None = None
        if minutes is not None and 240.0 <= minutes <= 360.0:
            horizon = ("five-hour", "5-hour")
        elif minutes is not None and 10000.0 <= minutes <= 10200.0:
            horizon = ("weekly", "Weekly")
        elif minutes is not None and 28 * 1440 <= minutes <= 31 * 1440:
            horizon = ("monthly", "Monthly")
        elif minutes is None and normalized in {"primary", "5-hour", "five-hour"}:
            horizon = ("five-hour", "5-hour")
        elif minutes is None and normalized in {"secondary", "weekly"}:
            horizon = ("weekly", "Weekly")

        if account_family and positional and horizon is not None:
            lane_id, label = horizon
        elif account_family and normalized in {"monthly spend", "monthly credit limit"}:
            lane_id, label = "monthly-spend", raw_label
        elif account_family and not positional and horizon is not None and normalized in {
            "5-hour",
            "five-hour",
            "weekly",
        }:
            lane_id, label = horizon
        elif not account_family:
            # A model- or product-scoped sub-cap keeps its own dynamic lane,
            # named after the product so no row can be mistaken for the
            # account's ceiling.
            product = _codex_product_name(entry, raw_label)
            suffix = horizon[0] if horizon is not None else _slug(raw_label, f"limit-{index + 1}")
            suffix_label = horizon[1] if horizon is not None else raw_label
            lane_id = _slug(f"{product} {suffix}", f"limit-{index + 1}")
            label = f"{product} {suffix_label}".strip()
        else:
            lane_id = _slug(raw_label, f"limit-{index + 1}")
            label = raw_label
        used = _number(entry.get("used_percent"))
        remaining = None if used is None else max(0.0, min(100.0, 100.0 - used))
        lane_source = entry.get("source_id")
        lanes.append(
            normalize_dynamic_lane(
                provider_id="codex",
                lane_id=lane_id,
                label=label,
                remaining_percent=remaining,
                reset_at=_reset_epoch(entry.get("resets_at", entry.get("reset_at"))),
                source_id=(
                    lane_source
                    if isinstance(lane_source, str) and lane_source.strip()
                    else source_id
                ),
                known_lane_ids={"five-hour", "weekly"},
                window_minutes=_window_minutes(minutes, horizon[0] if horizon is not None else None),
            )
        )
    return _snapshot(
        "codex",
        observed_at=observed_at,
        lanes=_distinct_lanes(lanes),
        account_label=account_label,
        account_plan=account_plan,
        input_tokens=input_tokens,
        cached_input_tokens=cached_input_tokens,
        output_tokens=output_tokens,
        model_count=model_count,
        estimated_cost_usd=estimated_cost_usd,
        cache_savings_usd=cache_savings_usd,
        credits_remaining=credits_remaining,
    )


def parse_claude_usage(
    *,
    windows: list[dict] | tuple[dict, ...],
    observed_at: float,
    input_tokens: int = 0,
    cached_input_tokens: int = 0,
    output_tokens: int = 0,
    model_count: int = 0,
    estimated_cost_usd: float | None = None,
    cache_savings_usd: float | None = None,
    account_label: str | None = None,
    account_plan: str | None = None,
    account_discriminator: str | None = None,
) -> ProviderUsageSnapshot:
    """Claude windows -> lanes, with the same three states as Codex.

    ``windows_from_payload`` emits nothing for a window the account does not
    have (the endpoint writes those as ``null``: ``"seven_day_opus": null``),
    and a ``utilization`` of ``None`` for a window that is present and states
    no number. Only a stated number becomes a percentage.
    """
    lanes: list[UsageLane] = []
    for index, entry in enumerate(tuple(windows)[:64]):
        if not isinstance(entry, dict):
            continue
        label = str(entry.get("label") or f"Limit {index + 1}").strip()
        normalized = label.lower().replace("_", "-")
        if normalized in {"5-hour", "five-hour"}:
            lane_id = "five-hour"
        elif normalized in {"weekly", "seven-day", "7-day"}:
            lane_id = "weekly"
            label = "Weekly"
        else:
            lane_id = "-".join(part for part in normalized.split() if part)[:128]
        used = _used_percent(entry)
        lanes.append(
            normalize_dynamic_lane(
                provider_id="claude",
                lane_id=lane_id or f"limit-{index + 1}",
                label=label,
                remaining_percent=(
                    None if used is None else max(0.0, min(100.0, 100.0 - used))
                ),
                reset_at=_reset_epoch(entry.get("resets_at", entry.get("reset_at"))),
                source_id="claude-oauth",
                known_lane_ids={"five-hour", "weekly", "weekly-opus", "weekly-sonnet"},
                window_minutes=_window_minutes(
                    _number(entry.get("window_minutes")),
                    lane_id if lane_id in {"five-hour", "weekly"} else None,
                ),
            )
        )
    return _snapshot(
        "claude",
        observed_at=observed_at,
        lanes=_distinct_lanes(lanes),
        account_label=account_label,
        account_plan=account_plan,
        account_discriminator=account_discriminator,
        input_tokens=input_tokens,
        cached_input_tokens=cached_input_tokens,
        output_tokens=output_tokens,
        model_count=model_count,
        estimated_cost_usd=estimated_cost_usd,
        cache_savings_usd=cache_savings_usd,
    )


def parse_cursor_usage(payload: object, *, observed_at: float) -> ProviderUsageSnapshot:
    if not isinstance(payload, dict):
        raise ValueError("invalid Cursor usage payload")
    reset_value = payload.get("billingCycleEnd", payload.get("billing_cycle_end"))
    if isinstance(reset_value, str) and re.fullmatch(r"[0-9]{10,16}", reset_value):
        reset_value = int(reset_value)
    reset = _reset_epoch(reset_value)
    start_value = payload.get("billingCycleStart", payload.get("billing_cycle_start"))
    if isinstance(start_value, str) and re.fullmatch(r"[0-9]{10,16}", start_value):
        start_value = int(start_value)
    cycle_start = _reset_epoch(start_value)
    cycle_minutes = (
        _window_minutes((reset - cycle_start) / 60.0, None)
        if reset is not None and cycle_start is not None and reset > cycle_start
        else None
    )
    plan = payload.get("planUsage", payload.get("plan"))
    dashboard = plan if isinstance(plan, dict) else {}
    split_dashboard = "autoPercentUsed" in dashboard or "apiPercentUsed" in dashboard
    definitions = (
        ("included-plan", "Included plan", "totalPercentUsed", plan),
        (
            "auto-composer",
            "Auto + Composer",
            "autoPercentUsed",
            payload.get("autoComposerUsage", payload.get("auto_composer")),
        ),
        ("api-models", "API models", "apiPercentUsed", payload.get("apiUsage", payload.get("api"))),
    )
    lanes = []
    for lane_id, label, key, entry in definitions:
        used = _number(dashboard.get(key))
        if used is None:
            if not isinstance(entry, dict):
                continue
            used = _used_percent(entry)
            if lane_id == "included-plan" and split_dashboard and used is None and key not in dashboard:
                continue
        lanes.append(UsageLane(
            provider_id="cursor",
            lane_id=lane_id,
            label=label,
            remaining_percent=None if used is None else max(0.0, min(100.0, 100 - used)),
            reset_at=reset,
            scope="all",
            model=None,
            feature=lane_id,
            bindable=True,
            source_id="cursor-account-api",
            window_minutes=cycle_minutes,
        ))
    extra_cents = _number(
        payload.get("extraUsageCents", payload.get("extra_usage_cents"))
    )
    account = payload.get("account")
    account_label = (
        str(account.get("email")).strip()
        if isinstance(account, dict) and account.get("email")
        else None
    )
    # Cursor names the plan on the account block ("membershipType": "pro").
    raw_plan = None
    for source in (account if isinstance(account, dict) else {}, payload):
        for key in ("membershipType", "membership_type", "plan", "planName", "tier"):
            candidate = source.get(key) if isinstance(source, dict) else None
            if isinstance(candidate, str) and candidate.strip():
                raw_plan = candidate.strip()[:64]
                break
        if raw_plan is not None:
            break
    return _snapshot(
        "cursor",
        observed_at=observed_at,
        lanes=tuple(lanes),
        account_label=account_label,
        account_plan=raw_plan,
        estimated_cost_usd=(
            max(0.0, extra_cents) / 100.0 if extra_cents is not None else None
        ),
    )


def _devin_used_percent(value: object) -> float | None:
    """Devin reports a window's USED share, either as 0-100 or as a 0-1
    fraction. Below 1 is read as a fraction, matching the reference
    client -- an account at "0.8" is at 80%, not at 0.8%."""
    number = _number(value)
    if number is None:
        return None
    scaled = number * 100.0 if 0.0 < number < 1.0 else number
    return max(0.0, min(100.0, scaled))


def parse_devin_usage(payload: object, *, observed_at: float) -> ProviderUsageSnapshot:
    if not isinstance(payload, dict):
        raise ValueError("invalid Devin usage payload")
    lanes: list[UsageLane] = []
    for lane_id, label in (("daily", "Daily"), ("weekly", "Weekly")):
        entry = payload.get(lane_id)
        if not isinstance(entry, dict):
            entry = payload.get(f"{lane_id}Usage")
        if not isinstance(entry, dict):
            # The shape the endpoint actually returns is FLAT --
            # {"daily_percentage": 80, "daily_reset_at": "..."} -- not a
            # nested per-window object. Reading only the nested shape
            # meant a correctly authenticated Devin card still showed
            # zero lanes, so the API-key dance could not have paid off
            # even when someone completed it.
            if f"{lane_id}_percentage" not in payload:
                # The key is absent: this account has no such window. A key
                # that is PRESENT but unreadable is a window with no reading,
                # and keeps its lane below with remaining_percent None.
                continue
            flat_percent = payload.get(f"{lane_id}_percentage")
            flat_reset = payload.get(f"{lane_id}_reset_at")
            entry = {"used_percent": _devin_used_percent(flat_percent), "resets_at": flat_reset}
        lanes.append(
            UsageLane(
                provider_id="devin",
                lane_id=lane_id,
                label=label,
                remaining_percent=_remaining_from_entry(entry),
                reset_at=_reset_epoch(
                    entry.get("resets_at", entry.get("reset_at"))
                ),
                scope="all",
                model=None,
                feature=None,
                bindable=True,
                source_id="devin-account-api",
                window_minutes=_window_minutes(None, lane_id),
            )
        )
    organization = payload.get("organization")
    if isinstance(organization, dict):
        label = organization.get("name") or organization.get("display_name")
    else:
        label = payload.get("organization_name") or payload.get("workspace_name") or organization
    plan = payload.get("plan", payload.get("subscription_plan"))
    return _snapshot(
        "devin",
        observed_at=observed_at,
        lanes=tuple(lanes),
        account_label=label or None,
        account_plan=(
            str(plan).strip()[:64] if isinstance(plan, str) and plan.strip() else None
        ),
    )


def _grok_percent(payload: dict[str, Any]) -> float | None:
    config = payload.get("config")
    if isinstance(config, dict):
        direct = _number(config.get("creditUsagePercent"))
        if direct is not None:
            return max(0.0, min(100.0, direct))
    used_container = payload.get("onDemandUsed")
    cap_container = payload.get("onDemandCap")
    used = _number(used_container.get("val")) if isinstance(used_container, dict) else None
    cap = _number(cap_container.get("val")) if isinstance(cap_container, dict) else None
    if used is not None and cap is not None and cap > 0.0:
        return max(0.0, min(100.0, used / cap * 100.0))
    return None


def parse_grok_usage(payload: object, *, observed_at: float) -> ProviderUsageSnapshot:
    if not isinstance(payload, dict):
        raise ValueError("invalid Grok usage payload")
    config = payload.get("config") if isinstance(payload.get("config"), dict) else {}
    reset = _reset_epoch(
        config.get("currentPeriod", {}).get("end")
        if isinstance(config.get("currentPeriod"), dict)
        else config.get("billingPeriodEnd")
    )
    if reset is None:
        reset = _reset_epoch(config.get("billingPeriodEnd"))
    period = config.get("currentPeriod") if isinstance(config.get("currentPeriod"), dict) else {}
    period_start = _reset_epoch(period.get("start", config.get("billingPeriodStart")))
    period_minutes = (
        _window_minutes((reset - period_start) / 60.0, None)
        if reset is not None and period_start is not None and reset > period_start
        else None
    )
    cycle_seconds = None if reset is None else reset - observed_at
    if cycle_seconds is not None and 4 * 86400 <= cycle_seconds <= 10 * 86400:
        label = "Weekly"
    elif cycle_seconds is not None and 20 * 86400 <= cycle_seconds <= 45 * 86400:
        label = "Monthly"
    else:
        label = "Credits"
    used = _grok_percent(payload)
    lane = UsageLane(
        provider_id="grok",
        lane_id="credits",
        label=label,
        remaining_percent=None if used is None else 100.0 - used,
        reset_at=reset,
        scope="all",
        model=None,
        feature="credits",
        bindable=True,
        source_id="grok-billing",
        window_minutes=period_minutes,
    )
    raw_plan = config.get("planName", config.get("tier", payload.get("plan")))
    # SuperGrok's usage-limit reset coupons usually live on a separate
    # grok.com billing call JR-Bar does not make; a count is read only when
    # this payload itself carries one.
    coupons = payload.get("remainingResets", config.get("remainingResets"))
    reset_credits = (
        len(coupons) if isinstance(coupons, list) and len(coupons) <= 10_000
        else coupons if isinstance(coupons, int) and not isinstance(coupons, bool) and 0 <= coupons <= 10_000
        else None
    )
    return replace(_grok_snapshot(payload, lane, raw_plan, observed_at), reset_credits=reset_credits)


def _grok_snapshot(payload: dict, lane: UsageLane, raw_plan: object, observed_at: float) -> ProviderUsageSnapshot:
    return _snapshot(
        "grok",
        observed_at=observed_at,
        lanes=(lane,),
        account_label=str(payload.get("email")).strip() if payload.get("email") else None,
        account_plan=(
            str(raw_plan).strip()[:64]
            if isinstance(raw_plan, str) and raw_plan.strip()
            else None
        ),
    )


def _antigravity_stated_cadence(value: object) -> str | None:
    """``weekly`` or ``five-hour`` when a bucket's ``window`` field says so."""
    if not isinstance(value, str):
        return None
    text = value.strip().lower().replace("_", "-")
    if text in {"weekly", "week", "7d", "7-day", "seven-day"}:
        return "weekly"
    if text in {"5h", "5-hour", "five-hour", "five-hours"}:
        return "five-hour"
    return None


def parse_antigravity_usage(
    payload: object,
    *,
    observed_at: float,
    account_label: str | None = None,
    input_tokens: int = 0,
    output_tokens: int = 0,
    source_id: str = "antigravity-app",
) -> ProviderUsageSnapshot:
    if not isinstance(payload, dict):
        raise ValueError("invalid Antigravity usage payload")
    command = payload.get("command")
    cli_response = isinstance(command, dict) and command.get("name") == "usage"
    if cli_response and payload.get("status", "SUCCESS") != "SUCCESS":
        raise ValueError("Antigravity usage command failed")
    response = command.get("data") if cli_response else payload.get("response", payload)
    groups = response.get("groups") if isinstance(response, dict) else None
    if not isinstance(groups, list):
        raise ValueError("Antigravity payload has no quota groups")
    lanes: list[UsageLane] = []
    #: Which group first claimed each pool. A second group that maps to the
    #: same pool ("Gemini Pro" and "Gemini Flash") is a different limit, so
    #: it keeps its own lanes under its own name instead of clashing.
    pool_owner: dict[str, str] = {}
    for group in groups[:16]:
        if not isinstance(group, dict):
            continue
        display_name = str(group.get("displayName") or group.get("name") or "").strip()[:64]
        group_name = display_name.lower()
        buckets = group.get("buckets")
        if not isinstance(buckets, list):
            continue
        for bucket in buckets[:16]:
            if not isinstance(bucket, dict):
                continue
            bucket_name = str(bucket.get("displayName") or bucket.get("name") or "")
            bucket_id = str(bucket.get("bucketId") or bucket.get("id") or bucket_name)
            stated = _antigravity_stated_cadence(bucket.get("window"))
            if cli_response and not bucket_id and stated is None:
                continue
            bucket_text = f"{bucket_id} {bucket_name}".lower()
            pool_text = f"{group_name} {bucket_text}"
            bindable = True
            if re.search(r"(?<![a-z0-9])argon(?![a-z0-9])", pool_text):
                prefix, scope, model = "Gemini 4 Argon", "gemini-argon", "gemini-4-argon"
            elif "gemini" in group_name:
                prefix, scope, model = "Gemini", "gemini", None
            elif "claude" in group_name or "gpt" in group_name:
                prefix, scope, model = "Claude + GPT", "claude-gpt", None
            else:
                # A group this parser does not know is still a real limit:
                # shown under its own name, never driving the lights.
                prefix = display_name or "Other models"
                scope = "other-" + _ascii_slug(group_name, "models")
                model, bindable = None, False
            owner = pool_owner.setdefault(scope, group_name)
            if owner != group_name and display_name:
                prefix = display_name
                scope = f"{scope}-{_ascii_slug(group_name, 'group')}"
                bindable = False
            # The bucket's own `window` field is the cadence when it states one;
            # a name like "Limit Remaining" says nothing about length.
            if scope == "gemini-argon" and bucket.get("window") and stated is None:
                continue
            if stated == "weekly" or (stated is None and "week" in bucket_text):
                window = "weekly"
                window_label = "Weekly"
            elif stated == "five-hour":
                window = "five-hour"
                window_label = "5-Hour"
            elif stated is None and "session" in bucket_name.lower():
                window = "session"
                window_label = "Session"
            elif scope.startswith("other-") and not re.search(
                r"(?<![a-z0-9])(?:5|five)[\s_-]*h(?:ours?)?(?![a-z0-9])", bucket_text
            ):
                window = "unknown-" + _ascii_slug(bucket_id.lower(), "quota")
                window_label = ""
            elif scope == "gemini-argon" and not re.search(
                r"(?<![a-z0-9])(?:5|five)[\s_-]*h(?:ours?)?(?![a-z0-9])", bucket_text
            ):
                continue
            else:
                window = "five-hour"
                window_label = "5-Hour"
            remaining_container = bucket.get("remaining")
            fraction = (
                _number(remaining_container.get("remainingFraction"))
                if isinstance(remaining_container, dict)
                else _number(bucket.get("remainingFraction", bucket.get("remaining_fraction")))
            )
            lanes.append(
                UsageLane(
                    provider_id="antigravity",
                    lane_id=f"{scope}-{window}",
                    label=f"{prefix} {window_label}".rstrip(),
                    remaining_percent=(
                        None
                        if fraction is None
                        else max(0.0, min(100.0, fraction * 100.0))
                    ),
                    reset_at=_reset_epoch(
                        bucket.get("resetTime", bucket.get("reset_time", bucket.get("reset_at")))
                    ),
                    scope=scope,
                    model=model,
                    feature=None,
                    bindable=bindable,
                    source_id=source_id,
                    window_minutes=_window_minutes(None, window),
                )
            )
    if cli_response and not lanes:
        raise ValueError("Antigravity usage command returned no quota readings")
    raw_plan = (
        response.get("planName", response.get("tier"))
        if isinstance(response, dict)
        else None
    )
    return _snapshot(
        "antigravity",
        observed_at=observed_at,
        lanes=tuple(lanes),
        account_label=(
            str(response.get("accountEmail")).strip()
            if isinstance(response, dict) and response.get("accountEmail")
            else account_label
        ),
        account_plan=(
            str(raw_plan).strip()[:64]
            if isinstance(raw_plan, str) and raw_plan.strip()
            else None
        ),
        input_tokens=input_tokens,
        output_tokens=output_tokens,
    )


def _openai_usage_rows(document: object) -> list[dict]:
    if not isinstance(document, dict) or not isinstance(document.get("data"), list):
        raise ValueError("invalid OpenAI API usage page")
    if document.get("has_more", False) is not False or len(document["data"]) > 366:
        raise ValueError("incomplete OpenAI API usage page")
    rows: list[dict] = []
    for bucket in document["data"]:
        if not isinstance(bucket, dict) or not isinstance(bucket.get("results"), list):
            raise ValueError("invalid OpenAI API usage bucket")
        if len(bucket["results"]) > 1024 or not all(isinstance(row, dict) for row in bucket["results"]):
            raise ValueError("invalid OpenAI API usage results")
        rows.extend(bucket["results"])
    return rows


def _openai_token_count(value: object) -> int:
    number = _number(value)
    if number is None or number < 0 or not number.is_integer():
        raise ValueError("invalid OpenAI API token count")
    return int(number)


def parse_openai_api_usage(
    payload: object,
    *,
    observed_at: float,
) -> ProviderUsageSnapshot:
    if not isinstance(payload, dict):
        raise ValueError("invalid OpenAI API usage payload")
    input_tokens = 0
    cached_input_tokens = 0
    output_tokens = 0
    models: set[str] = set()
    for row in _openai_usage_rows(payload.get("usage")):
        total_input = _openai_token_count(row.get("input_tokens"))
        cached_input = _openai_token_count(row.get("input_cached_tokens", 0))
        if cached_input > total_input:
            raise ValueError("invalid OpenAI API cached token count")
        # OpenAI's input total includes cached reads. JR-Bar adds these
        # fields for its total, so separate them without counting twice.
        input_tokens += total_input - cached_input
        cached_input_tokens += cached_input
        output_tokens += _openai_token_count(row.get("output_tokens"))
        if isinstance(row.get("model"), str) and row["model"].strip():
            models.add(row["model"].strip())
    cost = 0.0
    cost_seen = False
    for row in _openai_usage_rows(payload.get("costs")):
        amount = row.get("amount")
        value = _number(amount.get("value")) if isinstance(amount, dict) else None
        if value is None or value < 0 or amount.get("currency", "usd") != "usd":
            raise ValueError("invalid OpenAI API cost amount")
        cost += value
        cost_seen = True
    return _snapshot(
        "openai-api",
        observed_at=observed_at,
        input_tokens=input_tokens,
        cached_input_tokens=cached_input_tokens,
        output_tokens=output_tokens,
        model_count=len(models),
        estimated_cost_usd=cost if cost_seen else None,
    )


def parse_gemini_usage(
    payload: object,
    *,
    observed_at: float,
    account_label: str | None = None,
    code_assist: dict | None = None,
) -> ProviderUsageSnapshot:
    """Code Assist ``retrieveUserQuota`` buckets -> per-model lanes.

    Every bucket is one model's pool (``modelId`` + ``remainingFraction``);
    the endpoint reports no account-wide window, so no lane is bindable and
    none can stand in as the account's ceiling (T22).
    """
    if not isinstance(payload, dict):
        raise ValueError("invalid Gemini usage payload")
    buckets = payload.get("buckets")
    if not isinstance(buckets, list):
        raise ValueError("Gemini usage payload has no quota buckets")
    lanes: list[UsageLane] = []
    for index, bucket in enumerate(buckets[:64]):
        if not isinstance(bucket, dict):
            continue
        model_id = bucket.get("modelId")
        if not isinstance(model_id, str) or not model_id.strip():
            continue
        model_id = model_id.strip()[:128]
        fraction = _number(bucket.get("remainingFraction"))
        lanes.append(
            normalize_dynamic_lane(
                provider_id="gemini",
                lane_id=f"model-{_slug(model_id, f'bucket-{index + 1}')}",
                label=model_id,
                remaining_percent=(
                    None if fraction is None else max(0.0, min(100.0, fraction * 100.0))
                ),
                reset_at=_reset_epoch(bucket.get("resetTime")),
                source_id="gemini-code-assist",
                known_lane_ids=frozenset(),
                scope="model",
                model=model_id,
            )
        )
    distinct = _distinct_lanes(lanes)
    account_plan = None
    credits_remaining = None
    if code_assist is not None:
        for key in ("paidTier", "currentTier"):
            tier = code_assist.get(key)
            if not isinstance(tier, dict):
                continue
            for candidate in (tier.get("name"), tier.get("id")):
                if account_plan is None and isinstance(candidate, str) and candidate.strip():
                    account_plan = candidate.strip()[:64]
                    break
            credits = tier.get("availableCredits")
            if credits_remaining is not None or not isinstance(credits, list):
                continue
            for entry in credits[:32]:
                if not isinstance(entry, dict) or entry.get("creditType") != "GOOGLE_ONE_AI":
                    continue
                amount = entry.get("creditAmount")
                if isinstance(amount, str) and re.fullmatch(r"[0-9]{1,19}", amount):
                    credits_remaining = float(amount)
                    break
    return _snapshot(
        "gemini",
        observed_at=observed_at,
        lanes=distinct,
        account_label=account_label,
        account_plan=account_plan,
        credits_remaining=credits_remaining,
        model_count=len({lane.model for lane in distinct}),
    )


#: OpenCode Go's three windows, in the order the endpoint names them. The
#: rolling window is five hours and the weekly one a week: both are the
#: subscription's own limits, so both may drive the lights. The monthly
#: figure is shown as detail only.
_OPENCODE_GO_WINDOWS = (
    ("rolling", "go-rolling", "5-hour", True, "five-hour"),
    ("weekly", "go-weekly", "Weekly", True, "weekly"),
    ("monthly", "go-monthly", "Monthly", False, "monthly"),
)

#: Lanes a provider reports only for reference, which the app lists as a
#: line of detail under the rings instead of drawing a ring. Only OpenCode
#: Go's monthly figure so far. Other unbound lanes (a model's own weekly
#: cap, a Codex Spark sub-cap) are real limits on that model and keep
#: their rings; they just never drive the lights.
DETAIL_LANE_IDS = frozenset({"go-monthly"})


def parse_opencode_go_usage(
    payload: object,
    *,
    observed_at: float,
    input_tokens: int = 0,
    output_tokens: int = 0,
    model_count: int = 0,
) -> ProviderUsageSnapshot:
    """Translate the OpenCode Go usage response into quota lanes.

    The body is ``{"usage": {"rolling"|"weekly"|"monthly": {"percent",
    "resetsAt"}}}``, where ``percent`` is the share USED. A window the body
    leaves out gets no lane; a window present without a number keeps its
    lane with no reading. Only a stated number becomes a percentage.
    """
    if not isinstance(payload, dict) or not isinstance(payload.get("usage"), dict):
        raise ValueError("invalid OpenCode Go usage payload")
    usage = payload["usage"]
    lanes: list[UsageLane] = []
    for key, lane_id, label, bindable, period in _OPENCODE_GO_WINDOWS:
        entry = usage.get(key)
        if not isinstance(entry, dict):
            continue
        used = _number(entry.get("percent"))
        lanes.append(
            UsageLane(
                provider_id="opencode",
                lane_id=lane_id,
                label=label,
                remaining_percent=(
                    None if used is None else max(0.0, min(100.0, 100.0 - used))
                ),
                reset_at=_reset_epoch(entry.get("resetsAt", entry.get("resets_at"))),
                scope="all",
                model=None,
                feature=None,
                bindable=bindable,
                source_id="opencode-go-api",
                window_minutes=_window_minutes(None, period),
            )
        )
    return _snapshot(
        "opencode",
        observed_at=observed_at,
        lanes=tuple(lanes),
        # The endpoint names no account, and the card already says
        # OpenCode: the plan alone reads "Go · Official".
        account_label=None,
        account_plan="Go",
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        model_count=model_count,
    )


__all__ = [
    "parse_antigravity_usage",
    "parse_claude_usage",
    "parse_codex_usage",
    "parse_cursor_usage",
    "parse_devin_usage",
    "parse_gemini_usage",
    "parse_grok_usage",
    "parse_openai_api_usage",
    "parse_opencode_go_usage",
]
