from __future__ import annotations

from dataclasses import replace

from jrbar.provider_feature_settings import (
    ProviderInstanceVisualPolicy,
    ProviderInstanceVisualProjection,
)
from jrbar.provider_usage_menu import project_usage_menu
from jrbar.provider_usage_platform import (
    ProviderSourceState,
    ProviderUsageSnapshot,
    UsageLane,
)
from jrbar.provider_usage_runtime import ProviderUsageState
from tests.usage_burn import burned


def snapshot(
    provider,
    label,
    remaining,
    *,
    state=ProviderSourceState.READY,
    action=None,
    account_label=None,
    source_instance_id="default",
):
    lanes = ()
    reason = None
    if remaining is not None:
        lanes = (
            UsageLane(
                provider_id=provider,
                lane_id="weekly",
                label=label,
                remaining_percent=remaining,
                reset_at=3000,
                scope="all",
                model=None,
                feature=None,
                bindable=True,
                source_id="fixture",
            ),
        )
    if state not in {ProviderSourceState.READY, ProviderSourceState.DISABLED}:
        reason = "fixture_reason"
    return ProviderUsageSnapshot(
        provider_id=provider,
        account_label=account_label,
        observed_at=1000,
        state=state,
        reason_code=reason,
        action_label=action,
        lanes=lanes,
        input_tokens=100,
        cached_input_tokens=25,
        output_tokens=50,
        model_count=2,
        estimated_cost_usd=1.25,
        cache_savings_usd=0.25,
        credits_remaining=None,
        incident=None,
        source_instance_id=source_instance_id,
    )


def test_summary_shows_only_the_tightest_quota_and_reset__and_2_more() -> None:
    # --- scenario: summary_shows_only_the_tightest_quota_and_reset
    state = ProviderUsageState(
        (
            snapshot("codex", "Weekly", 71),
            snapshot("claude", "Fable Weekly", 36),
            snapshot("grok", "Weekly", 90),
        ),
        1000,
        1100,
        False,
    )
    projection = project_usage_menu(state, now=1000)
    assert projection.title == "Usage · Claude 36% · resets in 33m"
    assert "Codex" not in projection.title
    assert "▰" not in projection.title
    assert projection.rows[0].title.startswith("Codex")
    assert projection.rows[1].title.startswith("Claude")

    # --- scenario: actionable_missing_source_is_named_instead_of_no_reading
    state = ProviderUsageState(
        (
            snapshot(
                "claude",
                "Weekly",
                None,
                state=ProviderSourceState.NEEDS_CONSENT,
                action="Connect Claude usage",
            ),
        ),
        1000,
        1100,
        False,
    )
    projection = project_usage_menu(state, now=1000)
    assert projection.title == "Usage · setup needed"
    # The row carries the FIX, not the diagnosis: "permission required"
    # names a state the reader cannot act on, while "Connect Claude
    # usage" is the thing to do (2026-08-27 owner report).
    assert projection.rows[0].title == "Claude · Connect Claude usage"
    assert "permission required" in (projection.rows[0].detail or "")
    assert projection.rows[0].action_label == "Connect Claude usage"
    assert "no reading" not in repr(projection).lower()

    # --- scenario: detail_row_includes_reset_tokens_models_and_estimate
    state = ProviderUsageState(
        (snapshot("claude", "Weekly", 36),),
        1000,
        1100,
        False,
    )
    row = project_usage_menu(state, now=1000).rows[0]
    assert row.detail == "Weekly 64% used · resets in 33m"
    assert row.usage_detail == "175 tokens · 2 models · est. $1.25"



def test_refreshing_state_has_stable_title__and_2_more() -> None:
    # --- scenario: refreshing_state_has_stable_title
    state = ProviderUsageState((), None, None, True)
    projection = project_usage_menu(state, now=1000)
    assert projection.title == "Usage · refreshing…"

    # --- scenario: lane_lines_are_numbers_and_words_never_block_characters
    row = project_usage_menu(
        ProviderUsageState((snapshot("claude", "5-hour", 74),), 1000, 1100, False),
        now=1000,
    ).rows[0]
    assert row.lane_lines == ("5-hour · 26% used · resets in 33m",)

    # The meter option no longer changes a line: there is no bar to draw.
    from jrbar.provider_usage_settings import MenuUsageDisplay

    for show_meters in (True, False):
        again = project_usage_menu(
            ProviderUsageState((snapshot("claude", "5-hour", 2), snapshot("codex", "Weekly", 0)), 1000, 1100, False),
            now=1000,
            display=MenuUsageDisplay(show_meters=show_meters),
        )
        for projected in again.rows:
            for line in projected.lane_lines:
                assert not any(char in line for char in "▰▱▮▯█▓▒░"), line



def test_lane_without_percent_still_lists_its_reset__and_2_more() -> None:
    # --- scenario: display_flags_curate_totals_cost_and_detail_lanes
    from jrbar.provider_usage_settings import MenuUsageDisplay

    state = ProviderUsageState((snapshot("claude", "5-hour", 74),), 1000, 1100, False)
    quiet = project_usage_menu(
        state,
        now=1000,
        display=MenuUsageDisplay(
            show_meters=False, show_totals=False, show_cost=False
        ),
    ).rows[0]
    assert quiet.lane_lines == ("5-hour · 26% used · resets in 33m",)
    assert quiet.usage_detail is None

    no_cost = project_usage_menu(
        state,
        now=1000,
        display=MenuUsageDisplay(show_cost=False),
    ).rows[0]
    assert no_cost.usage_detail == "175 tokens · 2 models"

    # --- scenario: hidden_providers_leave_the_rows_and_the_title
    state = ProviderUsageState(
        (snapshot("claude", "5-hour", 36), snapshot("codex", "Weekly", 71)),
        1000,
        1100,
        False,
    )
    projection = project_usage_menu(
        state, now=1000, hidden_providers=frozenset({"claude"})
    )
    assert [row.provider_id for row in projection.rows] == ["codex"]
    assert projection.title == "Usage · Codex 71% · resets in 33m"



def test_hidden_instances_hide_only_the_matching_source_instance__and_2_more() -> None:
    # --- scenario: hidden_instances_hide_only_the_matching_source_instance
    state = ProviderUsageState(
        (
            snapshot(
                "claude",
                "Weekly",
                36,
                account_label="personal@example.invalid",
                source_instance_id="personal",
            ),
            snapshot(
                "claude",
                "Weekly",
                72,
                account_label="work@example.invalid",
                source_instance_id="work",
            ),
        ),
        1000,
        1100,
        False,
    )
    projection = project_usage_menu(
        state,
        now=1000,
        hidden_instances=frozenset({("claude", "work")}),
    )

    assert [row.source_instance_id for row in projection.rows] == ["personal"]
    assert projection.rows[0].title == "Claude · 64% used"
    assert "personal@example.invalid" not in repr(projection)

    # --- scenario: lanes_past_their_threshold_are_flagged_for_alert_rendering
    projection = project_usage_menu(
        ProviderUsageState(
            (snapshot("claude", "5-hour", 12), snapshot("codex", "Weekly", 80)),
            1000,
            1100,
            False,
        ),
        now=1000,
        thresholds={"claude": 20.0, "codex": 20.0},
    )
    by_provider = {row.provider_id: row for row in projection.rows}
    assert by_provider["claude"].alert_lane_indexes == (0,)
    assert by_provider["codex"].alert_lane_indexes == ()



def test_menu_uses_exact_profile_labels_in_rows_and_aggregate_title__and_2_more() -> None:
    # --- scenario: menu_uses_exact_profile_labels_in_rows_and_aggregate_title
    state = ProviderUsageState(
        (
            snapshot(
                "claude",
                "Weekly",
                36,
                source_instance_id="work",
            ),
        ),
        1000,
        1100,
        False,
    )
    visual = ProviderInstanceVisualProjection(
        (
            ProviderInstanceVisualPolicy(
                provider_id="claude",
                source_instance_id="work",
                label="Client Claude",
                color_override="#112233",
            ),
        )
    )

    projection = project_usage_menu(state, now=1000, visual=visual)

    assert projection.rows[0].title == "Claude · 64% used"
    assert projection.title == "Usage · Claude 36% · resets in 33m"
    assert "· work" not in projection.title

    # --- scenario: menu_never_exposes_opaque_account_or_internal_source_ids
    raw_account = "your-organization-7535461b-2b9a-4371-b335-3928397be5cd"
    raw_source = "profile:work-machine:8f14e45fceea167a5a36dedd4bea2543"
    projection = project_usage_menu(
        ProviderUsageState(
            (
                snapshot(
                    "codex",
                    "Weekly",
                    42,
                    account_label=raw_account,
                    source_instance_id=raw_source,
                ),
            ),
            1000,
            1100,
            False,
        ),
        now=1000,
    )

    assert raw_account not in repr(projection)
    assert raw_source not in repr(projection)
    assert projection.rows[0].title == "Codex · 58% used"



def test_single_account_email_is_absent_from_the_compact_projection__and_2_more() -> None:
    # --- scenario: single_account_email_is_absent_from_the_compact_projection
    email = "jonathan@example.com"
    projection = project_usage_menu(
        ProviderUsageState(
            (
                snapshot(
                    "grok",
                    "Weekly",
                    95,
                    account_label=email,
                    source_instance_id="signed-in-account",
                ),
            ),
            1000,
            1100,
            False,
        ),
        now=1000,
    )

    assert projection.rows[0].title == "Grok · 5% used"
    assert email not in repr(projection)

    # --- scenario: multiple_accounts_use_user_aliases_without_exposing_account_labels
    visual = ProviderInstanceVisualProjection(
        (
            ProviderInstanceVisualPolicy("claude", "personal", "Personal", None),
            ProviderInstanceVisualPolicy("claude", "work", "Work", None),
        )
    )
    projection = project_usage_menu(
        ProviderUsageState(
            (
                snapshot(
                    "claude",
                    "Weekly",
                    36,
                    account_label="personal@example.com",
                    source_instance_id="personal",
                ),
                snapshot(
                    "claude",
                    "Weekly",
                    72,
                    account_label="work@example.com",
                    source_instance_id="work",
                ),
            ),
            1000,
            1100,
            False,
        ),
        now=1000,
        visual=visual,
    )

    assert [row.title for row in projection.rows] == [
        "Claude · Personal · 64% used",
        "Claude · Work · 28% used",
    ]
    assert "@example.com" not in repr(projection)

    # --- scenario: privacy_mode_suppresses_email_and_alias_everywhere
    visual = ProviderInstanceVisualProjection(
        (
            ProviderInstanceVisualPolicy(
                provider_id="claude",
                source_instance_id="work",
                label="Client Claude",
                color_override=None,
            ),
        )
    )
    projection = project_usage_menu(
        ProviderUsageState(
            (
                snapshot(
                    "claude",
                    "Weekly",
                    72,
                    account_label="person@example.com",
                    source_instance_id="work",
                ),
            ),
            1000,
            1100,
            False,
        ),
        now=1000,
        visual=visual,
        privacy_mode=True,
    )

    assert "person@example.com" not in repr(projection)
    assert "Client Claude" not in repr(projection)
    assert projection.rows[0].title.startswith("Claude ·")



def test_privacy_mode_keeps_multiple_aliased_accounts_distinguishable__and_2_more() -> None:
    # --- scenario: privacy_mode_keeps_multiple_aliased_accounts_distinguishable
    visual = ProviderInstanceVisualProjection(
        (
            ProviderInstanceVisualPolicy("claude", "personal", "Personal", None),
            ProviderInstanceVisualPolicy("claude", "work", "Work", None),
        )
    )
    state = ProviderUsageState(
        (
            snapshot("claude", "Weekly", 36, source_instance_id="personal"),
            snapshot("claude", "Weekly", 72, source_instance_id="work"),
        ),
        1000,
        1100,
        False,
    )
    projection = project_usage_menu(state, now=1000, visual=visual, privacy_mode=True)

    assert [row.title for row in projection.rows] == [
        "Claude · Account 1 · 64% used",
        "Claude · Account 2 · 28% used",
    ]
    assert "Personal" not in repr(projection)
    assert "Work" not in repr(projection)

    # --- scenario: dense_account_menu_orders_quota_and_collapses_only_healthy_rows
    accounts = (
        snapshot("claude", "Weekly", 88, account_label="one@example.com", source_instance_id="one"),
        snapshot("claude", "Weekly", 5, account_label="low@example.com", source_instance_id="low"),
        snapshot("claude", "Weekly", 70, account_label="active@example.com", source_instance_id="active"),
        snapshot("claude", "Weekly", 92, account_label="two@example.com", source_instance_id="two"),
        snapshot("claude", "Weekly", 81, account_label="three@example.com", source_instance_id="three"),
    )
    projection = project_usage_menu(
        ProviderUsageState(accounts, 1000, 1100, False),
        now=1000,
        thresholds={"claude": 20.0},
        active_instances=frozenset({("claude", "active")}),
    )

    assert [row.source_instance_id for row in projection.rows[:2]] == ["low", "active"]
    summary = projection.rows[2]
    assert summary.collapsed_count == 3
    assert [row.source_instance_id for row in summary.collapsed_rows] == ["three", "one", "two"]
    assert summary.detail is not None
    assert all(
        account in summary.detail
        for account in ("Account 5", "Account 1", "Account 4")
    )
    assert "@example.com" not in repr(projection)
    assert "tokens" not in summary.detail
    assert {row.source_instance_id for row in projection.account_rows} == {
        "one",
        "low",
        "active",
        "two",
        "three",
    }
    assert all(row.usage_detail == "175 tokens · 2 models · est. $1.25" for row in projection.account_rows)
    assert all("tokens" not in line for row in projection.account_rows for line in row.lane_lines)


def test_a_lane_alerts_once_per_reset_window_when_it_turns_critical() -> None:
    from jrbar.provider_usage_feedback import critical_pace_transitions

    hour = 3600.0
    base = 1_000_000.0

    def snap(remaining, observed_at=base):
        # Halfway through a 5-hour window; heavy use turns it critical.
        return snapshot_with_lane("codex", "5-hour", "five-hour", remaining,
                                  reset_at=base + 2.5 * hour, observed_at=observed_at)

    def snapshot_with_lane(provider, label, lane_id, remaining, *, reset_at, observed_at):
        return ProviderUsageSnapshot(
            provider_id=provider,
            account_label=None,
            observed_at=observed_at,
            state=ProviderSourceState.READY,
            reason_code=None,
            action_label=None,
            lanes=(
                UsageLane(
                    provider_id=provider,
                    lane_id=lane_id,
                    label=label,
                    remaining_percent=remaining,
                    reset_at=reset_at,
                    scope="all",
                    model=None,
                    feature=None,
                    bindable=True,
                    source_id="fixture",
                ),
            ),
            input_tokens=0, cached_input_tokens=0, output_tokens=0,
            model_count=0, estimated_cost_usd=None, cache_savings_usd=None,
            credits_remaining=None, incident=None,
        )

    healthy = (snap(70.0, base - hour),)
    critical = (snap(30.0),)  # 40% an hour: dry in 45 minutes
    samples = burned(*critical, at=base)

    alerts = critical_pace_transitions(
        healthy, critical, now=base, seen_keys=frozenset(), samples=samples
    )
    assert len(alerts) == 1
    key, provider_id, label = alerts[0]
    assert provider_id == "codex" and label == "5-hour"

    # Same critical state again: not news.
    assert critical_pace_transitions(
        critical, critical, now=base, seen_keys=frozenset(), samples=samples
    ) == ()
    # And the seen-set silences even a fresh transition for that window.
    assert critical_pace_transitions(
        healthy, critical, now=base, seen_keys=frozenset({key}), samples=samples
    ) == ()



def _titles(*snapshots):

    state = ProviderUsageState(
        snapshots=tuple(snapshots),
        refreshed_at=1000,
        next_refresh_at=None,
        refreshing=False,
    )
    return [row.title for row in project_usage_menu(state, now=1000).rows]


def test_a_stale_reading_says_so_on_the_row_itself__and_2_more() -> None:
    # --- scenario: a_stale_reading_says_so_on_the_row_itself
    """The title IS the glance -- "Codex · 52% used" is a claim about
    right now. Marking only the submenu detail hid staleness one level
    down: reported as "am i on the latest version its out of date for
    codex" against a figure three days old that looked current here."""
    stale = snapshot(
        "codex", "Weekly", 48, state=ProviderSourceState.STALE, action="Run Codex"
    )
    assert _titles(stale) == ["Codex · 52% used · stale"]

    # --- scenario: a_broken_sign_in_says_reconnect_not_stale
    """Both mean "last-known, not live", but the owner can act on
    reconnect and cannot act on stale."""
    import dataclasses

    expired = dataclasses.replace(
        snapshot(
            "claude", "Weekly", 71, state=ProviderSourceState.STALE, action="Reconnect"
        ),
        reason_code="authentication_required",
    )
    assert _titles(expired) == ["Claude · 29% used · reconnect"]

    # A sign-in that may not read usage is a reconnect too, not a bare stale.
    unpermitted = dataclasses.replace(expired, reason_code="usage_permission_missing")
    assert _titles(unpermitted) == ["Claude · 29% used · reconnect"]

    # --- scenario: a_live_reading_carries_no_marker
    fresh = snapshot("devin", "Weekly", 100)
    assert _titles(fresh) == ["Devin · 0% used"]



def test_a_provider_with_no_usable_number_says_what_would_fix_it() -> None:
    """'Grok · stale' is true and useless; the row is the whole glance.

    Shaped from the live Grok snapshot: a retained lane that carries a
    reset time but no percentage, so there is nothing to report.
    """
    numberless = UsageLane(
        provider_id="grok",
        lane_id="credits",
        label="Weekly",
        remaining_percent=None,
        reset_at=3000,
        scope="all",
        model=None,
        feature=None,
        bindable=True,
        source_id="grok-billing",
    )
    base = snapshot("grok", "Weekly", 50.0, state=ProviderSourceState.STALE)
    state = ProviderUsageState(
        (replace(base, lanes=(numberless,), action_label="Run grok login"),),
        1000,
        1100,
        False,
    )
    row = project_usage_menu(state, now=1000).rows[0]
    assert row.title == "Grok · Run grok login"
    assert "stale" in (row.detail or "")


def test_a_stale_reading_never_raises_a_new_pace_alert():
    from dataclasses import replace

    from jrbar.provider_usage_feedback import critical_pace_transitions

    hour = 3600.0
    base = 1_000_000.0

    def snap(remaining, state, observed_at=base):
        return ProviderUsageSnapshot(
            provider_id="codex",
            account_label=None,
            observed_at=observed_at,
            state=state,
            reason_code=None,
            action_label=None,
            lanes=(
                UsageLane(
                    provider_id="codex",
                    lane_id="five-hour",
                    label="5-hour",
                    remaining_percent=remaining,
                    reset_at=base + 2.5 * hour,
                    scope="all",
                    model=None,
                    feature=None,
                    bindable=True,
                    source_id="fixture",
                ),
            ),
            input_tokens=0, cached_input_tokens=0, output_tokens=0,
            model_count=0, estimated_cost_usd=None, cache_savings_usd=None,
            credits_remaining=None, incident=None,
        )

    healthy = (snap(70.0, ProviderSourceState.READY, base - hour),)
    stale_critical = (snap(30.0, ProviderSourceState.STALE),)
    live_critical = (replace(stale_critical[0], state=ProviderSourceState.READY),)
    samples = burned(*live_critical, at=base)
    # The numbers on a stale snapshot were read earlier, so projecting them
    # to now is not news about this moment.
    assert critical_pace_transitions(healthy, stale_critical, now=base, seen_keys=frozenset(), samples=samples) == ()
    assert len(critical_pace_transitions(healthy, live_critical, now=base, seen_keys=frozenset(), samples=samples)) == 1
