"""Stable production layer for JR-Bar's historical AppKit controller.

The retained controller in ``daemon_controller`` remains the compatibility
runtime while production boundaries are extracted into small, testable
modules, and ``JRStatusBarController`` is the production subclass of it.
``jrbar.status_bar`` is the public name that forwards to both. Runtime
mutation is owned by ``jrbar.application_composition`` and never happens
merely by importing this module.
"""

from __future__ import annotations

import threading
import time
from typing import TYPE_CHECKING

from . import daemon_controller as _legacy
from .ambient_effect_consumer import (
    active_hardware_ambient_presentation,
    active_screen_bar_ambient_presentation,
)
from .ambient_layers import is_short_cue
from .battery_runtime import BatteryObservation, BatteryObservationService
from .core_state import CoreDomain, CoreStateStore, StateDelta
from .device_projection import light_rows_for_provider, projection_for_provider
from .intake_runtime import IntakeProbeResult, IntakeProbeService
from .keep_awake import fresh_battery_snapshot
from .ledger_runtime import LedgerPublishResult, RemoteLedgerPublisher
from .local_health import LocalHealthMonitor, LocalHealthSnapshot, format_local_health
from .performance_metrics import PerformanceRegistry, PerformanceSnapshot
from .refresh_admission import RefreshAdmission, admit_refresh
from .transcript_runtime import TranscriptFallbackBatch, TranscriptFallbackService, TranscriptReplay
from .why_light_context import OutputTimingSource
from .why_light_runtime import project_current_why_light_context

if TYPE_CHECKING:
    from .webhook_delivery import WebhookDeliveryReceipt, WebhookDeliveryService

# Keep production admission aligned with the retained controller's normal
# cadence. A shorter override made chatty agent events rebuild the AppKit menu
# and output state on the main thread far more often than the UI can usefully
# display them.
EVENT_COALESCE_SECONDS = _legacy.EVENT_REFRESH_FLOOR_SECONDS
FULL_REFRESH_HEARTBEAT_SECONDS = _legacy.STATUS_BAR_REFRESH_SECONDS
TRANSCRIPT_CHUNK_RECORDS = 32
TRANSCRIPT_CHUNK_CPU_SECONDS = 0.005

_LegacyStatusBarController = _legacy._DaemonController


def _battery_refresh_facts(observation, *, now):
    if not isinstance(observation, BatteryObservation):
        return observation
    return observation.snapshot, observation.reason, fresh_battery_snapshot(observation, now=now) is not None


def _terminate_controller(controller, notification, *, legacy_terminate=None):
    if getattr(controller, "_runtime_termination_started", False):
        return None
    started = time.perf_counter()
    outcome = "ok"
    terminate = (
        _LegacyStatusBarController.applicationWillTerminate_
        if legacy_terminate is None
        else legacy_terminate
    )
    try:
        for attribute in (
            "_production_battery_service",
            "_production_transcript_service",
            "_production_intake_service",
            "_production_ledger_publisher",
            "_production_webhook_service",
        ):
            service = getattr(controller, attribute, None)
            if service is not None:
                service.close()
        return terminate(controller, notification)
    except BaseException:
        outcome = "error"
        raise
    finally:
        controller._performance().record(
            "shutdown",
            (time.perf_counter() - started) * 1000.0,
            outcome=outcome,
        )


_existing_controller = globals().get("JRStatusBarController")
if (
    isinstance(_existing_controller, type)
    and _existing_controller.__name__ == "JRStatusBarController"
):
    JRStatusBarController = _existing_controller
else:

    class JRStatusBarController(_LegacyStatusBarController):
        """Production boundary around the retained controller implementation."""

        def _performance(self) -> PerformanceRegistry:
            registry = getattr(self, "_production_performance_registry", None)
            if registry is None:
                registry = PerformanceRegistry()
                self._production_performance_registry = registry
            return registry

        def local_health_snapshot(
            self,
            *,
            performance: PerformanceSnapshot | None = None,
        ) -> LocalHealthSnapshot:
            monitor = getattr(self, "_production_local_health_monitor", None)
            if monitor is None:
                monitor = LocalHealthMonitor()
                self._production_local_health_monitor = monitor

            registry = getattr(self, "_runtime_worker_registry", None)
            try:
                workers = tuple(registry.snapshot()) if registry is not None else ()
            except Exception:
                workers = ()

            source_ages: list[float] = []
            statuses = getattr(getattr(self, "last_snapshot", None), "statuses", ())
            for status in statuses:
                age_seconds = getattr(status, "age_seconds", None)
                if not callable(age_seconds):
                    continue
                try:
                    source_ages.append(age_seconds())
                except Exception:
                    continue

            return monitor.observe(
                performance=(
                    performance
                    if type(performance) is PerformanceSnapshot
                    else self._performance().snapshot()
                ),
                workers=workers,
                source_ages_seconds=source_ages,
                dnd_projection=(
                    self.current_dnd_projection()
                    if callable(getattr(self, "current_dnd_projection", None))
                    else None
                ),
            )

        def _why_light_context_from_health(self, health: LocalHealthSnapshot):
            physical_surfaces_active = bool(
                getattr(self, "leds_enabled", False)
                and getattr(self, "_device_inventory_candidates", ())
            )
            timing = None
            timing_source = OutputTimingSource.UNAVAILABLE
            if physical_surfaces_active:
                timing = getattr(health, "hardware_write_latency", None)
                if timing is not None:
                    timing_source = OutputTimingSource.PHYSICAL_HARDWARE_WRITE
            return project_current_why_light_context(
                self,
                screen_bar_feature_enabled=_legacy.SCREEN_BAR_FEATURE_ENABLED,
                source_age=health.source_freshness_seconds,
                renderer_sample_count=(timing.count if timing is not None else 0),
                renderer_latest_ms=(timing.latest_ms if timing is not None else 0.0),
                renderer_p50_ms=(timing.p50_ms if timing is not None else 0.0),
                renderer_p95_ms=(timing.p95_ms if timing is not None else 0.0),
                renderer_timing_source=timing_source,
            )

        def current_why_light_context(self):
            """Add existing active-renderer timing to the cached explanation."""
            return self._why_light_context_from_health(
                self.local_health_snapshot()
            )

        def performance_diagnostics_text(
            self,
            *,
            health: LocalHealthSnapshot | None = None,
            report: PerformanceSnapshot | None = None,
        ) -> str:
            if type(report) is not PerformanceSnapshot:
                report = self._performance().snapshot()
            if type(health) is not LocalHealthSnapshot:
                health = JRStatusBarController.local_health_snapshot(
                    self,
                    performance=report,
                )
            lines = [
                format_local_health(health),
                "",
                "Detailed timings (current run)",
            ]
            if not report.metrics:
                lines.append("No timing observations in this run.")
                return "\n".join(lines)
            for metric in report.metrics:
                lines.append(
                    f"{metric.name}: P50 {metric.p50_ms:.1f} ms · "
                    f"P95 {metric.p95_ms:.1f} ms · max {metric.maximum_ms:.1f} ms · "
                    f"n={metric.count}"
                )
            return "\n".join(lines)

        def projected_rows_for_device(self, projection, device):
            provider_pin = self.settings.device_provider_pin(device.device_id)
            return light_rows_for_provider(projection, provider_pin)

        def projection_for_device(self, projection, device):
            provider_pin = self.settings.device_provider_pin(device.device_id)
            return projection_for_provider(projection, provider_pin)

        def _battery_service(self) -> BatteryObservationService:
            service = getattr(self, "_production_battery_service", None)
            if service is None:
                service = BatteryObservationService()
                self._production_battery_service = service
            return service

        def read_battery_snapshot(self):
            """Return cached battery state and start a bounded probe if due."""
            observation = self._battery_service().request(
                full_charge_watts=self.settings.battery_full_charge_watts,
                callback=self._battery_observation_ready,
            )
            self._production_battery_observation = observation
            return observation.snapshot

        def _battery_observation_ready(
            self,
            observation: BatteryObservation,
        ) -> None:
            try:
                self.performSelectorOnMainThread_withObject_waitUntilDone_(
                    "applyBatteryObservation:",
                    observation,
                    False,
                )
            except Exception:
                return

        def applyBatteryObservation_(self, observation) -> None:
            if not isinstance(observation, BatteryObservation):
                return
            previous = getattr(self, "_production_battery_observation", None)
            self._production_battery_observation = observation
            now = time.monotonic()
            if getattr(self, "_runtime_started", False) and (
                _battery_refresh_facts(previous, now=now) != _battery_refresh_facts(observation, now=now)
            ):
                self.schedule_event_refresh()

        def _transcript_service(self) -> TranscriptFallbackService:
            service = getattr(self, "_production_transcript_service", None)
            if service is None:
                service = TranscriptFallbackService()
                self._production_transcript_service = service
            return service

        def ingest_transcript_fallback(self) -> None:
            """Schedule transcript discovery; never walk or sort files on AppKit."""
            monitor = getattr(self, "transcript_monitor", None)
            if monitor is None:
                return
            replay = getattr(self, "_transcript_replay", None)
            if replay is not None and replay.source is monitor:
                return
            signature = getattr(self, "transcript_fallback_signature", None)
            self._transcript_service().request(
                monitor,
                known_signature=signature,
                callback=self._transcript_batch_ready,
                cutoff=getattr(self, "transcript_watermark", None) if signature is None else None,
            )
            retry = getattr(self, "_transcript_replay_retry", None)
            if retry is not None and retry.source is monitor:
                # Keep the original cutoff and record position. A fresh scan
                # alone could skip an unapplied row tied with the watermark.
                self.performSelector_withObject_afterDelay_("applyTranscriptReplayChunk:", retry, 0.0)
                self._transcript_replay = retry
            self._transcript_replay_retry = None

        def _transcript_batch_ready(self, batch: TranscriptFallbackBatch) -> None:
            try:
                self.performSelectorOnMainThread_withObject_waitUntilDone_(
                    "applyTranscriptFallbackBatch:",
                    batch,
                    False,
                )
            except Exception:
                return

        def applyTranscriptFallbackBatch_(self, batch) -> None:
            if not isinstance(batch, TranscriptFallbackBatch):
                return
            monitor = getattr(self, "transcript_monitor", None)
            if monitor is None or batch.monitor_identity != id(monitor):
                return
            previous = getattr(self, "_transcript_applied_revision", None)
            revision = (batch.monitor_identity, batch.generation)
            if previous is not None and previous[0] == revision[0] and previous[1] >= revision[1]:
                return
            if batch.settlements:
                edge = self._event_refresh_edge()
                for settlement in batch.settlements:
                    self.monitor.ingest_record(settlement)
                self.monitor.statuses_by_key = self.monitor.current_statuses_by_key()
                if getattr(self, "_runtime_started", False) and edge != self._event_refresh_edge():
                    self.schedule_event_refresh(urgent=True)
            active = getattr(self, "_transcript_replay", None) or getattr(self, "_transcript_replay_retry", None)
            if active is not None and active.source is monitor:
                pending = getattr(self, "_transcript_pending_batch", None)
                if pending is None or pending.generation < batch.generation:
                    self._transcript_pending_batch = batch
                return
            self._transcript_pending_batch = None
            self._transcript_replay = None
            self._transcript_replay_retry = None
            self._transcript_applied_revision = revision
            if not batch.accepted:
                _legacy.log_status_bar(
                    f"transcript fallback unavailable: {batch.reason}"
                )
                return
            if not batch.records:
                self.transcript_fallback_signature = batch.signature
                return
            replay = TranscriptReplay(batch, monitor, getattr(self, "transcript_watermark", None))
            self._transcript_replay = replay
            self.applyTranscriptReplayChunk_(replay)

        def applyTranscriptReplayChunk_(self, replay) -> None:
            if replay is not getattr(self, "_transcript_replay", None):
                return
            if replay.source is not getattr(self, "transcript_monitor", None):
                self._transcript_replay = None
                self._transcript_pending_batch = None
                return
            if getattr(self, "_runtime_termination_started", False):
                self._transcript_replay = None
                self._transcript_pending_batch = None
                return
            try:
                self._apply_transcript_replay_chunk(replay)
            except BaseException as error:
                self._transcript_replay = None
                self._transcript_replay_retry = replay
                if not replay.failure_logged:
                    replay.failure_logged = True
                    _legacy.log_status_bar(f"transcript fallback replay interrupted: {type(error).__name__}")
                raise

        def _apply_transcript_replay_chunk(self, replay: TranscriptReplay) -> None:
            records = replay.batch.records
            start = replay.index
            if replay.pending_edge is None:
                replay.pending_edge = self._event_refresh_edge()
            end = min(len(records), start + TRANSCRIPT_CHUNK_RECORDS)
            deadline = time.thread_time() + TRANSCRIPT_CHUNK_CPU_SECONDS
            progress = getattr(replay.batch, "progress", None)
            for index in range(start, end):
                if index > start and time.thread_time() >= deadline:
                    break
                record = records[index]
                logged_at = getattr(record, "logged_at", None)
                key = progress[index] if progress is not None else None
                already_applied = (replay.source.transcript_record_delivered(key) if key is not None else
                                   replay.cutoff is not None and logged_at is not None and logged_at <= replay.cutoff)
                if logged_at is None or already_applied:
                    replay.index = index + 1
                    continue
                try:
                    self.monitor.ingest_record(record)
                except Exception:
                    _legacy.log_status_bar(
                        "transcript fallback record refused: ingest_failed"
                    )
                    replay.index = index + 1
                    continue
                if key is not None:
                    replay.source.acknowledge_transcript_record(key)
                replay.index = index + 1
                if replay.pending_watermark is None or logged_at > replay.pending_watermark:
                    replay.pending_watermark = logged_at
            if replay.pending_watermark is not None:
                self.monitor.statuses_by_key = self.monitor.current_statuses_by_key()
                if getattr(self, "_runtime_started", False):
                    self.schedule_event_refresh(urgent=replay.pending_edge != self._event_refresh_edge())
                prior = getattr(self, "transcript_watermark", None)
                if prior is None or replay.pending_watermark > prior:
                    self.transcript_watermark = replay.pending_watermark
                replay.pending_watermark = None
            replay.pending_edge = None
            if replay.index < len(records):
                # A timer yields to queued commands and already due hook refreshes.
                self.performSelector_withObject_afterDelay_("applyTranscriptReplayChunk:", replay, 0.0)
            else:
                pending = self._transcript_pending_batch
                if pending is not None:
                    self.performSelector_withObject_afterDelay_("applyTranscriptFallbackBatch:", pending, 0.0)
                self.transcript_fallback_signature = replay.batch.signature
                self._transcript_replay = None
                self._transcript_pending_batch = None

        def _intake_service(self) -> IntakeProbeService:
            service = getattr(self, "_production_intake_service", None)
            if service is None:
                service = IntakeProbeService(_legacy.probe_providers)
                self._production_intake_service = service
            return service

        def refresh_intake_report(self, *, force: bool = False):
            """Recompute from cached facts while provider probing runs off-main."""
            now = time.monotonic()
            probes = getattr(self, "_intake_probes", None)
            probed_at = float(getattr(self, "_intake_probed_at", 0.0) or 0.0)
            if force or probes is None or now - probed_at > 30.0:
                self._intake_service().request(
                    self._intake_probe_ready,
                    force=force,
                )
                # A synchronously delivered result (tests, warm caches) is
                # usable immediately; a real off-main probe lands later.
                probes = getattr(self, "_intake_probes", None)
            if not probes:
                self.current_intake_report = None
                return None
            # Only a completed probe may renew the freshness stamp; renewing
            # it here would let cached recomputation starve the real probe.
            # The delivery half is recomputed directly so a stale cache never
            # triggers the legacy path's synchronous main-thread probe.
            try:
                report = _legacy.build_intake_report(
                    probes,
                    accepted_by_provider=_legacy.accepted_epochs_by_provider(
                        getattr(self, "current_operator_state", None)
                    ),
                    now_epoch=time.time(),
                )
            except Exception:
                return self.current_intake_report
            self.current_intake_report = report
            return report

        def _intake_probe_ready(self, result: IntakeProbeResult) -> None:
            try:
                self.performSelectorOnMainThread_withObject_waitUntilDone_(
                    "applyIntakeProbeResult:",
                    result,
                    False,
                )
            except Exception:
                return

        def applyIntakeProbeResult_(self, result) -> None:
            if not isinstance(result, IntakeProbeResult):
                return
            self._intake_probed_at = time.monotonic()
            if result.accepted:
                self._intake_probes = result.probes
                _LegacyStatusBarController.refresh_intake_report(
                    self,
                    force=False,
                )
                if getattr(self, "_runtime_started", False):
                    self.schedule_event_refresh()
            else:
                _legacy.log_status_bar(
                    f"intake probe unavailable: {result.reason}"
                )

        def _ledger_publisher(self) -> RemoteLedgerPublisher:
            publisher = getattr(self, "_production_ledger_publisher", None)
            if publisher is None:
                from .remote_peers import publish_local_ledger

                publisher = RemoteLedgerPublisher(
                    publish_local_ledger,
                    settings_supplier=lambda: self.settings.remote_peers,
                )
                self._production_ledger_publisher = publisher
            return publisher

        def publish_local_ledger_now(self, statuses, *, generated_at=None):
            """Publish the optional peer ledger off-main with latest-wins bounds."""
            remote = self.settings.remote_peers.normalized()
            policy = (remote.publish_enabled, remote.include_messages)
            previous_policy = getattr(self, "_ledger_publish_policy", None)
            if previous_policy != policy:
                self._ledger_publish_policy_generation = (
                    getattr(self, "_ledger_publish_policy_generation", 0) + 1
                )
            if not remote.publish_enabled or (
                previous_policy is not None and previous_policy != policy
            ):
                publisher = getattr(self, "_production_ledger_publisher", None)
                if publisher is not None:
                    publisher.close()
                    self._production_ledger_publisher = None
                self._published_ledger_signature = None
                self._ledger_publish_pending_signature = None
            self._ledger_publish_policy = policy
            if not remote.publish_enabled:
                return None
            normalized_statuses = tuple(statuses)
            signature = (
                self._ledger_publish_policy_generation,
                policy,
                _legacy.local_ledger_signature(normalized_statuses),
            )
            now = time.monotonic()
            last_at = getattr(self, "_published_ledger_at", None)
            if (
                signature == getattr(self, "_published_ledger_signature", None)
                and last_at is not None
                and now - last_at < _legacy.REMOTE_PUBLISH_HEARTBEAT_SECONDS
            ):
                return getattr(self, "_published_ledger_path", None)
            if signature == getattr(
                self,
                "_ledger_publish_pending_signature",
                None,
            ):
                return getattr(self, "_published_ledger_path", None)
            self._ledger_publish_pending_signature = signature
            self._ledger_publisher().request(
                statuses=normalized_statuses,
                generated_at=generated_at,
                settings=remote,
                signature=signature,
                callback=self._ledger_publish_ready,
            )
            return getattr(self, "_published_ledger_path", None)

        def _ledger_publish_ready(self, result: LedgerPublishResult) -> None:
            try:
                self.performSelectorOnMainThread_withObject_waitUntilDone_(
                    "applyLedgerPublishResult:",
                    result,
                    False,
                )
            except Exception:
                return

        def applyLedgerPublishResult_(self, result) -> None:
            if not isinstance(result, LedgerPublishResult):
                return
            remote = self.settings.remote_peers.normalized()
            if not remote.publish_enabled or (
                result.request.settings.include_messages and not remote.include_messages
            ):
                return
            if getattr(self, "_ledger_publish_pending_signature", None) != (
                result.request.signature
            ):
                return
            self._ledger_publish_pending_signature = None
            if not result.accepted:
                _legacy.log_status_bar(
                    f"remote_peers publish error: {result.reason}"
                )
                return
            self._published_ledger_signature = result.request.signature
            self._published_ledger_at = time.monotonic()
            self._published_ledger_path = result.path

        def _capture_hardware_render_colors(self) -> None:
            """Read AppKit-dependent preview state on the main thread only."""
            if threading.current_thread() is not threading.main_thread():
                raise RuntimeError("hardware render context must be captured on main")
            try:
                colors = _LegacyStatusBarController.agent_render_colors(self)
            except Exception:
                colors = self.settings.colors
            self._frozen_hardware_render_colors = _legacy.dataclass_replace(
                colors, render_turn_starts=dict(getattr(self, "_ambient_turn_starts", {})),
            )

        def agent_render_colors(self):
            """Worker-safe immutable render input, with no AppKit access."""
            return getattr(
                self,
                "_frozen_hardware_render_colors",
                self.settings.colors,
            )

        def _ambient_bar(self, setter, brightness) -> bool:
            preferences = self._accessibility_display_preferences
            ambient = active_screen_bar_ambient_presentation(
                self,
                reduce_motion=bool(getattr(preferences, "reduce_motion", False)),
                brightness=brightness,
            )
            if ambient is None or is_short_cue(ambient.output):
                return False
            self._ambient_screen_bar_layer_until = None
            presentation = ambient.screen_bar_program
            setter(
                _legacy.apply_brightness(presentation.dsl, brightness),
                presentation,
            )
            self._ambient_accessibility_text = ambient.accessibility_text
            return True

        def sync_leds(self, *args, **kwargs):
            self._capture_hardware_render_colors()
            return _LegacyStatusBarController.sync_leds(self, *args, **kwargs)

        def _sync_hardware_device(self, request):
            started = time.perf_counter()
            outcome = "ok"
            try:
                if request.display_kind == _legacy.LED_DISPLAY_AGENT:
                    controller = self.agent_controller_for_device(request.device)
                    preferences = request.accessibility_preferences
                    ambient = active_hardware_ambient_presentation(
                        self,
                        device_id=request.device.device_id,
                        led_count=_legacy.led_count_for_target(request.device.target),
                        reduce_motion=bool(
                            getattr(preferences, "reduce_motion", False)
                        ),
                        brightness=controller.brightness,
                    )
                    if ambient is not None and not is_short_cue(ambient.output):
                        write = controller.sync_program(
                            ambient.program,
                            ambient.led_state,
                        )
                        return _legacy.HardwareWriteResult(
                            request=request,
                            write=write,
                            label=f"{request.device.name} Ambient effect",
                            agent_display_rendered=False,
                            completed_at=self._runtime_worker_monotonic(),
                        )
                return _LegacyStatusBarController._sync_hardware_device(
                    self,
                    request,
                )
            except BaseException:
                outcome = "error"
                raise
            finally:
                self._performance().record(
                    "hardware_render",
                    (time.perf_counter() - started) * 1000.0,
                    outcome=outcome,
                )

        def play_transition_flourish(self, label, animation) -> None:
            if not self.leds_enabled:
                return _LegacyStatusBarController.play_transition_flourish(
                    self,
                    label,
                    animation,
                )
            try:
                _legacy.validate_lid_animation(animation)
            except _legacy.DeviceWriteError:
                return _LegacyStatusBarController.play_transition_flourish(
                    self,
                    label,
                    animation,
                )
            previous_generation = self._hardware_write_generation
            self._hardware_write_generation += 1
            self._hardware_write_worker.cancel_generation(previous_generation)
            return _LegacyStatusBarController.play_transition_flourish(
                self,
                label,
                animation,
            )

        def play_transition_flourish_worker(
            self,
            label,
            animation,
            devices,
            token,
        ) -> None:
            if not self._hardware_write_worker.wait_idle(timeout_seconds=1.0):
                _legacy.log_status_bar(
                    f"animation refused {label}: hardware writer remained active"
                )
                self.performSelectorOnMainThread_withObject_waitUntilDone_(
                    "restoreLedDisplay:",
                    str(token),
                    False,
                )
                return
            return _LegacyStatusBarController.play_transition_flourish_worker(
                self,
                label,
                animation,
                devices,
                token,
            )

        def _core_state_store(self) -> CoreStateStore:
            store = getattr(self, "_production_core_state", None)
            if store is None:
                store = CoreStateStore()
                self._production_core_state = store
            return store

        def _observe_refresh_state(self) -> StateDelta:
            monitor = getattr(self, "monitor", None)
            settings = self.settings
            watermark = getattr(self, "transcript_watermark", None)
            monitor_revision = getattr(monitor, "revision", None)
            settings_revision = getattr(self, "_core_settings_generation", 0)
            revisions = {}
            if type(monitor_revision) is int and type(monitor) is _legacy.LiveAgentMonitor:
                revisions[CoreDomain.AGENTS] = (monitor, monitor_revision, watermark)
            if type(settings_revision) is int and settings_revision > 0:
                revisions[CoreDomain.SETTINGS] = settings_revision
            attention = getattr(self, "current_attention_projection", None)
            values = {
                # The monitor's revision counts every change a snapshot could
                # show; without it a hook that only moved the operator state
                # read as "nothing changed" and waited for the heartbeat.
                CoreDomain.AGENTS: (
                    monitor_revision,
                    getattr(monitor, "statuses_by_key", None),
                    watermark,
                ),
                CoreDomain.OPERATOR: (
                    getattr(self, "canonical_operator_state", None),
                    getattr(self, "activity_ledger", None),
                    getattr(self, "local_triage_state", None),
                ),
                CoreDomain.ATTENTION: (
                    attention,
                    getattr(self, "active_signal", None),
                    getattr(self, "current_calendar_alert", None),
                    getattr(self, "current_reminder_alert", None),
                ),
                CoreDomain.BATTERY: _battery_refresh_facts(
                    getattr(self, "_production_battery_observation", None),
                    now=time.monotonic(),
                ),
                CoreDomain.SETTINGS: settings,
                CoreDomain.REMOTE: (
                    getattr(self, "_remote_refresh", None),
                    getattr(self, "current_merged_ledger", None),
                ),
                CoreDomain.PRESENTATION: (
                    getattr(self, "current_glance", None),
                    getattr(self, "active_finite_cue", None),
                    getattr(self, "completion_sweep", None),
                ),
                CoreDomain.DEVICES: (
                    settings.devices,
                    getattr(self, "connected_devices", None),
                ),
                CoreDomain.USAGE: (
                    getattr(self, "current_capacity_projection", None),
                    getattr(self, "current_usage_view", None),
                ),
            }
            stage_reader = getattr(self, "current_escalation_stage", 0)
            try:
                escalation_stage = (
                    stage_reader()
                    if callable(stage_reader)
                    else int(stage_reader or 0)
                )
            except (TypeError, ValueError):
                escalation_stage = 0
            urgent = bool(
                getattr(attention, "actionable_attention", ())
                or getattr(attention, "transient_signals", ())
                or escalation_stage > 0
            )
            return self._core_state_store().observe(
                values,
                revisions=revisions,
                urgent_domains=(
                    frozenset({CoreDomain.ATTENTION}) if urgent else frozenset()
                ),
            )

        def _dynamic_display_requires_refresh(self) -> bool:
            return bool(
                getattr(self, "active_finite_cue", None)
                or getattr(self, "completion_sweep", None)
                or self.settings.led_display
                in {
                    getattr(_legacy, "LED_DISPLAY_BATTERY", "battery"),
                }
            )

        def refresh_(self, sender):
            # Any completed refresh satisfies pending event wake-ups, no
            # matter which path invoked it; without this, a dropped
            # refreshFromEvent: dispatch left the pending flag latched.
            self.event_refresh_pending = False
            if getattr(self, "_production_refresh_active", False):
                self._production_refresh_pending = True
                self._performance().record(
                    "refresh_coalesced",
                    0.0,
                    outcome="coalesced",
                )
                return None

            store = self._core_state_store()
            first_observation = not store.snapshot.fingerprints
            now = time.monotonic()
            heartbeat_due = (
                now - max(float(getattr(self, "_production_last_full_refresh", 0.0)),
                          float(getattr(self, "_production_last_recovery_at", 0.0)))
                >= FULL_REFRESH_HEARTBEAT_SECONDS
            )
            forced = bool(getattr(self, "_production_force_refresh", False))
            self._production_force_refresh = False
            if heartbeat_due and not first_observation and not forced:
                recover = getattr(self, "_core_recover_quiet_inputs", None)
                if callable(recover) and recover():
                    heartbeat_due = False
                    self._production_last_recovery_at = now
                    self._performance().record("refresh_recovery", 0.0, outcome="inputs_checked")
            delta = self._observe_refresh_state()
            admission: RefreshAdmission = admit_refresh(
                delta,
                first_observation=first_observation,
                heartbeat_due=heartbeat_due,
                dynamic_display=self._dynamic_display_requires_refresh(),
                forced=forced,
            )
            # Whether this attempt ran the refresh; the daemon's tail reads it
            # to skip rebuilding documents nothing could have changed.
            self._production_last_refresh_admitted = admission.admitted
            if not admission.admitted:
                self._performance().record(
                    "refresh_skipped",
                    0.0,
                    outcome=admission.reason,
                )
                return None

            self._production_refresh_active = True
            started = time.perf_counter()
            outcome = "ok"
            try:
                return _LegacyStatusBarController.refresh_(self, sender)
            except BaseException:
                outcome = "error"
                raise
            finally:
                self._performance().record(
                    "refresh",
                    (time.perf_counter() - started) * 1000.0,
                    outcome=outcome,
                )
                self._production_last_full_refresh = time.monotonic()
                self._production_refresh_active = False
                try:
                    self.local_health_snapshot()
                except Exception:
                    pass
                pending = bool(
                    getattr(self, "_production_refresh_pending", False)
                )
                self._production_refresh_pending = False
                if pending and getattr(self, "_runtime_started", False):
                    try:
                        self.performSelectorOnMainThread_withObject_waitUntilDone_(
                            "refresh:",
                            None,
                            False,
                        )
                    except Exception:
                        pass

        def refreshFromEvent_(self, _sender):
            self.event_refresh_pending = False
            now = time.monotonic()
            urgent = bool(getattr(self, "_event_refresh_urgent", False))
            self._event_refresh_urgent = False
            if urgent:
                self._production_force_refresh = True
                trailing = getattr(self, "_trailing_refresh_timer", None)
                if trailing is not None:
                    trailing.invalidate()
                    self._trailing_refresh_timer = None
            last = float(getattr(self, "_last_event_refresh_at", 0.0) or 0.0)
            floor = 0.05 if urgent else EVENT_COALESCE_SECONDS
            if now - last < floor:
                if getattr(self, "_trailing_refresh_timer", None) is None:
                    self._trailing_refresh_timer = (
                        _legacy.NSTimer.scheduledTimerWithTimeInterval_target_selector_userInfo_repeats_(
                            max(0.0, floor - (now - last)),
                            self,
                            "trailingRefreshFire:",
                            None,
                            False,
                        )
                    )
                return
            self._last_event_refresh_at = now
            self.refresh_(None)

        def trailingRefreshFire_(self, _timer):
            self._trailing_refresh_timer = None
            self._last_event_refresh_at = time.monotonic()
            self.refresh_(None)

        def why_panel_body(self, *, why_context=None) -> str:
            report = self._performance().snapshot()
            health = self.local_health_snapshot(performance=report)
            context = (
                self._why_light_context_from_health(health)
                if why_context is None
                else why_context
            )
            body = _LegacyStatusBarController.why_panel_body(
                self,
                why_context=context,
            )
            diagnostics = self.performance_diagnostics_text(
                health=health,
                report=report,
            )
            return f"{body}\n\n{diagnostics}"

        def _webhook_service(self) -> WebhookDeliveryService:
            service = getattr(self, "_production_webhook_service", None)
            if service is None:
                from .webhook_delivery import WebhookDeliveryService

                service = WebhookDeliveryService()
                self._production_webhook_service = service
            return service

        def _webhook_delivery_finished(
            self,
            receipt: WebhookDeliveryReceipt,
        ) -> None:
            event_name = receipt.request.event
            if receipt.result.delivered:
                _legacy.log_status_bar(f"webhook delivered: {event_name}")
            else:
                _legacy.log_status_bar(
                    f"webhook failed ({event_name}): {receipt.result.reason.value}"
                )

        def post_webhook(self, payload_dict: dict) -> None:
            """Queue privacy-minimized JSON on one bounded delivery worker."""
            url = (self.settings.escalation_webhook_url or "").strip()
            if (
                not url
                or not isinstance(payload_dict, dict)
                or not self.webhook_effect_allowed(payload_dict)
            ):
                return
            event_name = str(payload_dict.get("event") or "jrbar.event")[:64]

            def authorize() -> bool:
                return bool(
                    (self.settings.escalation_webhook_url or "").strip() == url
                    and (
                        event_name == "jrbar.escalation"
                        or self.webhook_event_enabled(event_name.removeprefix("jrbar."))
                    )
                    and self.webhook_effect_allowed({"event": event_name})
                )

            reason = self._webhook_service().submit(
                url,
                payload_dict,
                callback=self._webhook_delivery_finished,
                authorize=authorize,
            )
            if reason is not None:
                _legacy.log_status_bar(
                    f"webhook refused ({event_name}): {reason.value}"
                )

        def applicationWillTerminate_(self, notification):
            return _terminate_controller(self, notification)



def install_status_bar_production():
    """Install the production controller layer at the explicit app boundary."""
    _legacy.StatusBarController = JRStatusBarController
    return JRStatusBarController
