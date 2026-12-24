"""Visible outcomes for provider usage events.

Extracted from the status-bar facade (which has a size ratchet for
exactly this reason). The jobs, all AppKit-free enough to test:

  * `alert_connection_loss` -- one attention cue when a provider that
    WAS healthy stops being healthy, through the same interrupt gates
    as every other courtesy signal.
  * `alert_new_critical_pace` and `celebrate_quota_resets` -- the pace
    and refill cues.
  * `report_reconnect_outcome` -- what a reconnect actually achieved.
  * `deliver_reset_channels` -- each requested reset channel's own
    outcome.
"""

from __future__ import annotations

import hashlib
import threading
import time
from collections.abc import Callable

from .core_usage_samples import PACE_EXHAUSTED, PACE_HOLDING, UsageSampleBuffer
from .product_identity import PRODUCT_DISPLAY_NAME
from .provider_reset_events import (
    ResetChannel,
    ResetChannelOutcome,
    ResetChannelReceipt,
)
from .provider_usage_qol import (
    quota_alert_baselines,
    quota_alert_window_matches,
    threshold_crossings,
)
from .wording import quota_used_from_remaining

# The first NSSound of a session starts the audio stack, which held the
# daemon's run loop for more than five seconds on 2026-10-07 (a watchdog line
# naming this very call). The default player runs on its own thread and the
# run loop waits only this long for its answer.
SOUND_HANDOFF_SECONDS = 0.25
_reset_sound = None


def _play_reset_sound() -> bool:
    from .native_sound import play_reset_sound

    return play_reset_sound()


def _start_sound_thread(job: Callable[[], None]) -> None:
    threading.Thread(target=job, name="JRBarResetSound", daemon=True).start()


def play_reset_sound_off_loop(
    *,
    play: Callable[[], bool] | None = None,
    start: Callable[[Callable[[], None]], None] = _start_sound_thread,
    wait_seconds: float = SOUND_HANDOFF_SECONDS,
) -> bool:
    """Play the reset sound without holding the caller for the audio stack.

    Returns what the player said when it answers inside ``wait_seconds``. A
    sound still loading by then is on its way: that counts as played, and a
    failure after the hand-off has nobody left to tell."""
    player = play or _play_reset_sound
    done = threading.Event()
    played = [False]

    def job() -> None:
        try:
            played[0] = bool(player())
        except Exception:
            played[0] = False
        finally:
            done.set()

    start(job)
    if done.wait(max(0.0, wait_seconds)):
        return played[0]
    return True


def deliver_reset_channels(
    controller,
    event,
    channels,
    *,
    now: float,
    monotonic_now: float,
    log,
    sound_player=None,
) -> tuple[ResetChannelReceipt, ...]:
    """Attempt each requested reset channel and report its own outcome."""
    requested = tuple(channels)
    quiet = False
    try:
        quiet_check = getattr(controller, "quiet_active", None)
        quiet = bool(callable(quiet_check) and quiet_check())
    except Exception:
        quiet = True
    overlay_available = bool(
        getattr(getattr(controller, "settings", None), "virtual_status_device_enabled", False)
    )
    try:
        hardware_available = bool(controller.has_connected_physical_device())
    except Exception:
        hardware_available = False
    visual_requested = any(
        channel in requested for channel in (ResetChannel.OVERLAY, ResetChannel.HARDWARE)
    )
    visual_available = overlay_available or hardware_available
    if not quiet and visual_requested and visual_available:
        from .celebrations import RESET_CELEBRATION_SECONDS

        controller.quota_reset_celebration_provider = event.provider_id
        controller.quota_reset_celebration_until = max(
            float(getattr(controller, "quota_reset_celebration_until", 0.0) or 0.0),
            monotonic_now + RESET_CELEBRATION_SECONDS,
        )
        try:
            controller.schedule_event_refresh(urgent=True)
        except Exception:
            pass
    receipts = []
    for channel in requested:
        try:
            if channel is ResetChannel.OVERLAY:
                outcome, reason = (
                    (ResetChannelOutcome.SUPPRESSED, "quiet_active")
                    if quiet
                    else (
                        (ResetChannelOutcome.DELIVERED, "effect_scheduled")
                        if overlay_available
                        else (ResetChannelOutcome.SUPPRESSED, "surface_unavailable")
                    )
                )
            elif channel is ResetChannel.HARDWARE:
                outcome, reason = (
                    (ResetChannelOutcome.SUPPRESSED, "quiet_active")
                    if quiet
                    else (
                        (ResetChannelOutcome.DELIVERED, "effect_scheduled")
                        if hardware_available
                        else (ResetChannelOutcome.SUPPRESSED, "surface_unavailable")
                    )
                )
            elif channel is ResetChannel.NOTIFICATION:
                from .provider_usage_platform import provider_descriptor

                label = provider_descriptor(event.provider_id).label
                event_label = getattr(event, "label", None)
                if not event_label:
                    event_label = f"{event.window_id} reset"
                client = controller._notification_client_for_use()
                posted = client.deliver(
                    "quota.reset." + event.event_id.replace(":", "-"),
                    PRODUCT_DISPLAY_NAME,
                    f"{label} {event_label}, fresh window",
                    {},
                )
                # The daemon's client posts nothing (the app banners the
                # quota_reset wire event itself); a receipt that said
                # "posted" for it claimed a banner nobody saw. A client
                # that can never post is done with the channel: FAILED
                # would retry it every 15 s for the whole delivery window
                # and grow the stored event by a receipt each pass. Only a
                # client that could post and did not is retried.
                if posted:
                    outcome, reason = ResetChannelOutcome.DELIVERED, "posted"
                elif getattr(client, "available", True) is False:
                    outcome, reason = ResetChannelOutcome.DISCARDED, "not_delivered"
                else:
                    outcome, reason = ResetChannelOutcome.FAILED, "not_delivered"
            else:
                if quiet:
                    outcome, reason = ResetChannelOutcome.SUPPRESSED, "quiet_active"
                else:
                    player = sound_player or play_reset_sound_off_loop
                    if player():
                        outcome, reason = ResetChannelOutcome.DELIVERED, "played"
                    else:
                        outcome, reason = ResetChannelOutcome.FAILED, "sound_unavailable"
        except Exception as exc:
            outcome, reason = ResetChannelOutcome.FAILED, type(exc).__name__
            try:
                log(f"reset {channel.value} delivery: {exc}")
            except Exception:
                pass
        receipts.append(ResetChannelReceipt(channel, outcome, reason, float(now)))
    return tuple(receipts)


def alert_connection_loss(
    controller,
    previous_state,
    state,
    *,
    log,
    signal_kind,
) -> None:
    """Edge-triggered attention when a provider drops. The menu row
    already carries the fix (the action label); this makes sure the
    drop is NOTICED without opening the menu."""
    from .provider_reconnect import connection_loss_transitions

    try:
        from .provider_reconnect import _LOST_STALE_REASONS, _connection_loss_scope

        healthy_now = {
            _connection_loss_scope(snapshot)
            for snapshot in state.snapshots
            if getattr(snapshot.state, "value", None) in ("ready", "stale")
            # A stale-served live failure is NOT recovered: pruning its
            # seen key here would re-announce the same loss every apply.
            and getattr(snapshot, "reason_code", None) not in _LOST_STALE_REASONS
        }
        # A recovery re-arms only its own profile: losing it
        # next week deserves its own cue.
        seen = tuple(
            key
            for key in getattr(controller, "_jrbar_seen_connection_losses", ())
            if key.rsplit(":", 1)[0] not in healthy_now
        )
        events = connection_loss_transitions(
            previous_state.snapshots,
            state.snapshots,
            seen_keys=frozenset(seen),
        )
        if not events:
            controller._jrbar_seen_connection_losses = seen
            return
        controller._jrbar_seen_connection_losses = (
            *seen,
            *(key for key, _p, _s in events),
        )[-256:]
        for _key, provider_id, failed_state in events:
            log(f"connection lost: {provider_id} -> {failed_state}")
        may_interrupt = getattr(controller, "may_interrupt", None)
        if callable(may_interrupt) and signal_kind is not None:
            if not may_interrupt(signal_kind):
                return
        quiet = getattr(controller, "quiet_active", None)
        if callable(quiet) and quiet():
            return
        # connection_notice_until drives the LED_DISPLAY_CONNECTION
        # claim. The first draft set quota_blink_until, whose only
        # renderer sits behind the permanently-False quota_alerts flag
        # -- a cue that could never show (audit, 2026-08-26).
        controller.connection_notice_until = max(
            float(getattr(controller, "connection_notice_until", 0.0) or 0.0),
            time.monotonic() + 4.0,
        )
        try:
            controller.schedule_event_refresh(urgent=True)
        except Exception:
            pass
    except Exception as exc:
        try:
            log(f"connection loss alert: {exc}")
        except Exception:
            pass


def _clock_words(epoch: float, now: float) -> str:
    """``3:40 PM`` today, ``Tue 6:00 PM`` on another day."""
    local = time.localtime(epoch)
    same_day = time.localtime(now)[:3] == local[:3]
    return time.strftime("%-I:%M %p" if same_day else "%a %-I:%M %p", local)


def pace_window_key(snapshot, lane) -> str:
    """Scope one alert window without publishing a private account identity."""
    instance = getattr(snapshot, "source_instance_id", "default") or "default"
    account = getattr(snapshot, "account_discriminator", None)
    scope = snapshot.provider_id
    if instance != "default" or account is not None:
        digest = hashlib.sha256(f"{instance}\0{account or ''}".encode()).hexdigest()
        scope += f":v2-{digest}"
    return f"{scope}:{lane.lane_id}:{int(lane.reset_at or 0)}"


def _bindable_lanes(snapshots):
    for snapshot in snapshots:
        for lane in getattr(snapshot, "lanes", ()):
            if getattr(lane, "bindable", True) is not False:
                yield snapshot, lane


def critical_pace_transitions(
    previous_snapshots,
    current_snapshots,
    *,
    now: float,
    seen_keys: frozenset[str],
    samples: UsageSampleBuffer,
    working=None,
    held_keys: frozenset[str] = frozenset(),
) -> tuple[tuple[str, str, str], ...]:
    """Lanes whose forecast JUST came to run out before the reset, or that
    just ran out: (key, provider_id, label).

    The key binds provider, account, lane and reset window, so one window
    alerts at most once: a re-render of the same state is not news, and
    neither is the same window after a restart. ``held_keys`` are windows
    that were held while no agent worked: their pace was already critical
    but nobody was told, so the first agent to start makes it news.
    """
    current = tuple(current_snapshots)
    previous = tuple(previous_snapshots)
    baselines = quota_alert_baselines(previous, current)
    before = set()
    for snapshot, lane in _bindable_lanes(previous):
        forecast = samples.forecast(snapshot, lane, now=now, as_of=min(now, snapshot.effective_read_at))
        if forecast is not None and forecast["exhausts_at"] is not None:
            before.add(pace_window_key(snapshot, lane))
    before -= held_keys
    alerts: list[tuple[str, str, str]] = []
    for snapshot, lane in _bindable_lanes(current):
        # A stale snapshot's numbers were read earlier; projected to now they
        # would announce a window running dry that nobody has just observed.
        if getattr(getattr(snapshot, "state", None), "value", "ready") != "ready":
            continue
        # These sources need a reading under the current credential or
        # profile before a pace alert can describe a change.
        baseline = baselines.get(snapshot.identity)
        if snapshot.provider_id in {"codex", "kimi", "kilo", "kiro", "opencode"} and baseline is None:
            continue
        forecast = samples.forecast(snapshot, lane, now=now, working=working)
        if forecast is None or forecast["exhausts_at"] is None:
            continue
        if snapshot.provider_id == "codex":
            old_lane = next((old for old in baseline.lanes if old.lane_id == lane.lane_id), None)
            if old_lane is None or not quota_alert_window_matches(snapshot, old_lane, lane):
                continue
        key = pace_window_key(snapshot, lane)
        if key not in seen_keys and key not in before:
            alerts.append((key, snapshot.provider_id, lane.label))
    return tuple(alerts)


def _pace_event_fields(state, key: str, provider_id: str, label: str, *, now: float, samples) -> dict:
    """The ``quota_pace`` event for one alert: the lane, how much is left,
    when it runs out at this rate and when it resets, in History's words."""
    fields: dict = {"provider": provider_id, "label": label}
    for snapshot, lane in _bindable_lanes(getattr(state, "snapshots", ())):
        if pace_window_key(snapshot, lane) != key:
            continue
        forecast = samples.forecast(snapshot, lane, now=now) or {}
        fields["lane"] = lane.lane_id
        fields["instance"] = getattr(snapshot, "source_instance_id", "default")
        fields["remaining_percent"] = lane.remaining_percent
        fields["resets_at"] = lane.reset_at
        resets = f"resets {_clock_words(lane.reset_at, now)}" if lane.reset_at else None
        if forecast.get("pace") == PACE_EXHAUSTED:
            parts = ["used up", resets]
        else:
            runs_out = fields["runs_out_at"] = forecast.get("exhausts_at")
            parts = [
                quota_used_from_remaining(lane.remaining_percent),
                f"runs out around {_clock_words(runs_out, now)}" if runs_out else None,
                resets,
            ]
        fields["detail"] = " · ".join(part for part in parts if part)
        return fields
    return fields


def record_quota_thresholds(controller, previous_state, state, *, log) -> None:
    """A History row, and the app's banner, when a window passes one of the
    percentages the Alerts page offers.

    One read that passes several says only the highest. The row is a fact:
    whether it interrupts is for the app and "Quota alerts" to decide.
    """
    from .activity_ledger import MAX_ACTIVITY_LABEL_LENGTH, ActivityEntry, ActivityKind, safe_activity_text
    from .provider_event_identity import controller_event_identity, instance_event_label
    from .provider_usage_platform import provider_descriptor
    from .signals import normalize_quota_thresholds

    try:
        bindable = {
            (*snapshot.identity, lane.lane_id): snapshot.effective_read_at
            for snapshot, lane in _bindable_lanes(state.snapshots)
        }
        identities = {snapshot.identity for snapshot in state.snapshots}
        passed = {}
        for used in normalize_quota_thresholds(getattr(controller.settings, "quota_alert_thresholds", None)):
            for crossing in threshold_crossings(
                previous_state.snapshots, state.snapshots, dict.fromkeys(identities, 100.0 - used),
            ):
                passed[(crossing.provider_id, crossing.source_instance_id, crossing.lane_id)] = used
        visual, privacy = controller_event_identity(controller)
        entries = tuple(
            ActivityEntry(
                ActivityKind.THRESHOLD_CROSSED,
                bindable[key],
                # The app finds the window by the lane id the label ends with.
                safe_activity_text(f"{provider_descriptor(key[0]).label} {key[2]}", MAX_ACTIVITY_LABEL_LENGTH),
                key[0],
                None,
                f"{used:g}%",
                source_instance_id=key[1],
                instance_label=instance_event_label(visual, key[0], key[1], privacy_mode=privacy),
            )
            for key, used in passed.items()
            if key in bindable
        )
        if entries:
            controller.record_activity_entries(entries)
    except Exception as exc:
        log(f"quota threshold: {exc}")


def alert_new_critical_pace(
    controller, previous_state, state, *, log, signal_kind, now: float | None = None
) -> None:
    """One content-free notification per window when a lane JUST became
    projected to run dry before its reset. Extracted verbatim from the
    facade for ratchet headroom (2026-08-26); gated by the (now real)
    quota_alerts_enabled switch plus the courtesy budget.

    The daemon's notification client posts nothing, so the alert also goes
    to the app as a ``quota_pace`` event -- the lane, what is left, when it
    runs out and when it resets -- which the app's EventPolicy banners and
    History keeps."""
    from .provider_usage_platform import provider_descriptor

    moment = time.time() if now is None else now
    try:
        seen = tuple(getattr(controller, "_jrbar_seen_pace_alerts", ()))
        samples = getattr(controller, "_core_usage_samples", None) or UsageSampleBuffer()
        samples.record_state(state, now=moment)
        count_working = getattr(controller, "_core_working_by_provider", None)
        working = count_working() if callable(count_working) else None
        held = getattr(controller, "_jrbar_held_pace_windows", frozenset())
        alerts = critical_pace_transitions(
            previous_state.snapshots,
            state.snapshots,
            now=moment,
            seen_keys=frozenset(seen),
            samples=samples,
            working=working,
            held_keys=held,
        )
        controller._jrbar_held_pace_windows = frozenset(
            pace_window_key(snapshot, lane)
            for snapshot, lane in _bindable_lanes(state.snapshots)
            if (samples.forecast(snapshot, lane, now=moment, working=working) or {}).get("pace") == PACE_HOLDING
        )
        if not alerts:
            return
        controller._jrbar_seen_pace_alerts = (
            *seen,
            *(key for key, _p, _l in alerts),
        )[-256:]
        if not getattr(controller.settings, "quota_alerts_enabled", False):
            return
        may_interrupt = getattr(controller, "may_interrupt", None)
        if callable(may_interrupt) and signal_kind is not None:
            if not may_interrupt(signal_kind):
                return
        quiet = getattr(controller, "quiet_active", None)
        if callable(quiet) and quiet():
            return
        controller.quota_blink_until = max(
            float(getattr(controller, "quota_blink_until", 0.0) or 0.0),
            time.monotonic() + 4.0,
        )
        client = controller._notification_client_for_use()
        publish = getattr(controller, "_core_publish_event", None)
        for key, provider_id, lane_label in alerts[:3]:
            label = provider_descriptor(provider_id).label
            safe = "".join(
                ch for ch in label if ch.isalnum() or ch == " "
            ).strip() or provider_id
            article = "An" if safe[:1].upper() in "AEIOU" else "A"
            client.deliver(
                "quota.pace." + key.replace(":", "-"),
                PRODUCT_DISPLAY_NAME,
                f"{article} {safe} limit is running low",
                {},
            )
            if callable(publish):
                publish("quota_pace", **_pace_event_fields(state, key, provider_id, lane_label,
                                                              now=moment, samples=samples))
    except Exception as exc:
        try:
            log(f"pace alert: {exc}")
        except Exception:
            pass


def celebrate_quota_resets(controller, events, *, log, signal_kind) -> None:
    """Confetti + one notification when a rate limit refills.

    The audit found every reset in the product's history passed in
    silence: the only renderer of the blink timer sat behind a flag
    hard-wired False. This path does not touch that flag -- a refilled
    meter is good news, gated only by the courtesy budget (a Focus or
    Quiet Hour refuses it like any other courtesy moment)."""
    try:
        may_interrupt = getattr(controller, "may_interrupt", None)
        if callable(may_interrupt) and signal_kind is not None:
            if not may_interrupt(signal_kind):
                return
        quiet = getattr(controller, "quiet_active", None)
        if callable(quiet) and quiet():
            return
        from .celebrations import RESET_CELEBRATION_SECONDS

        try:
            controller.quota_reset_celebration_provider = events[0].provider_id
        except Exception:
            controller.quota_reset_celebration_provider = None
        controller.quota_reset_celebration_until = max(
            float(
                getattr(controller, "quota_reset_celebration_until", 0.0) or 0.0
            ),
            time.monotonic() + RESET_CELEBRATION_SECONDS,
        )
        try:
            controller.schedule_event_refresh(urgent=True)
        except Exception:
            pass
        try:
            from .provider_usage_platform import provider_descriptor

            client = controller._notification_client_for_use()
            for event in tuple(events)[:2]:
                label = provider_descriptor(event.provider_id).label
                client.deliver(
                    "quota.reset." + event.event_id.replace(":", "-"),
                    PRODUCT_DISPLAY_NAME,
                    f"🎉 {label} {event.label} — fresh window",
                    {},
                )
        except Exception:
            pass
    except Exception as exc:
        try:
            log(f"reset celebration: {exc}")
        except Exception:
            pass


def report_reconnect_outcome(controller, state, *, log) -> None:
    """One-shot truth about what a reconnect click actually achieved.

    The click's message could only describe the ATTEMPT; the outcome
    arrives with the forced refresh a moment later. Clicked live
    (grok, three times, 2026-08-26): every click said "signed in --
    refreshing now" while the server kept rejecting the token and the
    card never changed. This closes the loop."""
    try:
        watch = getattr(controller, "_jrbar_reconnect_watch", None)
        if not watch:
            return
        if len(watch) == 2:
            provider_id, clicked_at = watch
            source_instance_id = "default"
        else:
            provider_id, source_instance_id, clicked_at = watch
        snapshot = next(
            (
                item
                for item in getattr(state, "snapshots", ())
                if (
                    getattr(item, "provider_id", None),
                    getattr(item, "source_instance_id", "default"),
                )
                == (provider_id, source_instance_id)
            ),
            None,
        )
        if snapshot is None or float(
            getattr(snapshot, "observed_at", 0.0) or 0.0
        ) < float(clicked_at):
            return  # the forced refresh has not landed yet; keep waiting
        controller._jrbar_reconnect_watch = None
        from .provider_usage_platform import provider_descriptor

        label = provider_descriptor(provider_id).label
        if source_instance_id != "default":
            label += f" · {source_instance_id}"
        value = getattr(snapshot.state, "value", str(snapshot.state))
        if value == "ready":
            message = f"{label} reconnected — live numbers are in."
        elif getattr(snapshot, "reason_code", None) == "authentication_required":
            message = (
                f"{label} is still being rejected by the server — its own "
                f"CLI has to mint a fresh sign-in (for Grok: `grok login`). "
                f"{PRODUCT_DISPLAY_NAME} retries the moment that happens."
            )
        else:
            action = getattr(snapshot, "action_label", None)
            message = f"{label} is still {value.replace('_', ' ')}" + (
                f" — {action}." if action else "."
            )
        log(
            "reconnect outcome: "
            f"{provider_id}/{source_instance_id} -> {value}"
        )
        try:
            controller.set_settings_message(message)
        except Exception:
            pass
    except Exception as exc:
        try:
            log(f"reconnect outcome: {exc}")
        except Exception:
            pass


__all__ = [
    "alert_connection_loss",
    "alert_new_critical_pace",
    "celebrate_quota_resets",
    "critical_pace_transitions",
    "deliver_reset_channels",
    "pace_window_key",
    "report_reconnect_outcome",
]
