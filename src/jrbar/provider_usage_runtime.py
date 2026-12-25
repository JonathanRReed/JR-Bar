"""Latest-wins background runtime for native provider accounting."""

from __future__ import annotations

import math
import queue
import threading
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from enum import Enum
from pathlib import Path

from .adaptive_refresh import (
    AdaptiveRefreshPlan,
    AdaptiveRefreshReason,
    degraded_signature,
    is_degraded_snapshot,
    plan_adaptive_refresh_cadence,
)
from .provider_feature_settings import (
    ProviderCollectionFeature,
    ProviderCollectionSettings,
    ProviderPresentationSettings,
    project_collection_settings,
)
from .provider_instances import ProviderInstanceKey
from .provider_reconnect import (
    FailureGate,
    codex_app_server_probe,
    credential_fingerprint,
    note_failure,
    repair_grok_credential,
    should_collect,
    watches_credentials,
)
from .provider_usage_platform import (
    USAGE_OFF_REASON,
    ProviderSourceState,
    ProviderUsageSnapshot,
    may_carry_forward,
    names_an_account,
    provider_descriptor,
    select_authoritative_snapshot,
    without_codex_placeholder,
)
from .provider_usage_settings import ProviderUsageSettings

ProviderRefreshScope = str | tuple[str, str]


def _claude_local_account(home: Path, _now: float) -> str | None:
    from .claude_quota import account_facts_from_claude_config

    _plan, account = account_facts_from_claude_config(home)
    return account


def _grok_local_account(home: Path, now: float) -> str | None:
    from .provider_account_identity import grok_account_metadata
    from .provider_usage_collectors import _read_grok_auth

    auth = _read_grok_auth(home, now).credential
    if auth is None:
        return None
    _email, account = grok_account_metadata(home, auth[1])
    return account


def _codex_local_account(home: Path, _now: float) -> str | None:
    from .credentials import read_codex_tokens
    from .provider_account_identity import codex_account_discriminator
    from .provider_homes import primary_codex_home

    tokens = read_codex_tokens(primary_codex_home(home=home) / "auth.json")
    return codex_account_discriminator(home, getattr(tokens, "account_id", None))


#: Where this Mac's own files say which account a provider's default
#: instance is signed in to, read without asking anyone: the same file and
#: the same private discriminator its collector uses. A provider without an
#: entry cannot prove its account at launch, so a saved reading that names
#: an account waits for its first live read (see
#: ``_identity_checked_restored_state``). Read only for a provider whose
#: usage is on.
LOCAL_ACCOUNT_PROBES: dict[str, Callable[[Path, float], str | None]] = {
    "claude": _claude_local_account,
    "grok": _grok_local_account,
    "codex": _codex_local_account,
}

#: States that arm a failure gate. NEEDS_SIGN_IN is terminal (only a
#: fresh credential can fix it); the rest are transient and ride the
#: exponential ladder. RATE_LIMITED matters most in practice: the Claude
#: usage endpoint 429s, and before this gate existed the service kept
#: re-asking every 120 s, which is exactly how one STAYS rate limited.
_TERMINAL_FAILURE_STATES = frozenset({ProviderSourceState.NEEDS_SIGN_IN})
#: Reasons a collector gave when it never answered at all.
_UNANSWERED_REASONS = frozenset({"response_timed_out", "collector_failed"})
_RESET_RECOVERY_SECONDS = 15.0
_TRANSIENT_FAILURE_STATES = frozenset(
    {
        ProviderSourceState.RATE_LIMITED,
        ProviderSourceState.UNAVAILABLE,
        ProviderSourceState.ERROR,
    }
)

Collector = Callable[[object, Path, float, object], ProviderUsageSnapshot]
IncidentLookup = Callable[[str, float], str | None]

#: How many providers a refresh asks at the same moment. Nearly all of a
#: collector's time is spent waiting on a server or a child process, so a
#: few at once is enough to keep one slow provider from holding up the rest,
#: without opening a burst of connections together.
DEFAULT_MAX_CONCURRENT_COLLECTORS = 4

#: The longest one provider may take in one refresh. Past it the provider
#: counts as a transient failure for this refresh only: it keeps its last good
#: reading, marked stale, while the other providers continue independently.
DEFAULT_COLLECTOR_DEADLINE_SECONDS = 75.0

#: The longest the refresh's thread blocks on its collectors before it looks
#: up again. A refresh that has been replaced (a newer request, or the service
#: closing) notices within this long and stops waiting.
SUPERSESSION_POLL_SECONDS = 0.25

#: How long a refresh waits before it shows the providers that have already
#: answered while others are still being asked. A refresh that finishes
#: sooner publishes once, as it always did; a slower one shows the quick
#: readings after this, and each slower one as it lands.
DEFAULT_PARTIAL_PUBLISH_AFTER_SECONDS = 1.5


def _default_incident_lookup(provider_id: str, observed_at: float) -> str | None:
    """A service with no settings wired asks no status page.

    The provider status pages are a request that leaves the Mac, so they are
    off unless a caller hands the service `status_feed_incident_lookup` over
    the person's settings. The `usage refresh` command, which has no daemon
    behind it, never contacts them.
    """
    del provider_id, observed_at
    return None


def status_feed_incident_lookup(settings_loader: Callable[[], object]) -> IncidentLookup:
    """The incident lookup that reads provider status pages, while the person allows it.

    `settings_loader` returns the live settings on every call. While
    `provider_status_feeds_enabled` is exactly True, the lookup starts a feed
    for the provider it is asked about and answers from what that feed last
    saw. While it is anything else, or the settings cannot be read, it starts
    nothing, stops any feed still running and answers "no incident". A feed
    also checks the setting before each of its own requests.
    """

    def enabled() -> bool:
        try:
            return getattr(settings_loader(), "provider_status_feeds_enabled", False) is True
        except Exception:
            return False

    def lookup(provider_id: str, observed_at: float) -> str | None:
        from .status_feeds import shared_status_feed_poller

        poller = shared_status_feed_poller()
        if not enabled():
            poller.stop()
            return None
        poller.start(provider_ids=(provider_id,), enabled=enabled)
        incident = poller.incident_for(provider_id, now=observed_at)
        if incident is None:
            return None
        return f"{incident.vendor}: {incident.description}"

    return lookup


@dataclass(frozen=True, slots=True)
class _UnavailableCredentialRead:
    available: bool = False
    secret: None = None
    reason: str = "instance_credential_unavailable"


class _InstanceCredentialView:
    """Collector-facing credential lookup fixed to one provider instance."""

    __slots__ = ("_key", "_store")

    def __init__(self, store: object, key: ProviderInstanceKey) -> None:
        self._store = store
        self._key = key

    def get(self, provider_id: str, account: str):
        expected_provider, source_instance_id = self._key.value
        if provider_id != expected_provider:
            return _UnavailableCredentialRead(reason="provider_identity_mismatch")
        exact = getattr(self._store, "get_for_instance", None)
        if callable(exact):
            return exact(self._key, account)
        if source_instance_id == "default":
            legacy = getattr(self._store, "get", None)
            if callable(legacy):
                return legacy(provider_id, account)
        return _UnavailableCredentialRead()

    def set(self, provider_id: str, account: str, secret: str) -> None:
        """Keep repair helpers instance-scoped when they receive this view."""
        expected_provider, source_instance_id = self._key.value
        if provider_id != expected_provider:
            raise ValueError("provider identity mismatch")
        if source_instance_id == "default":
            setter = getattr(self._store, "set", None)
            if callable(setter):
                setter(provider_id, account, secret)
                return
        setter = getattr(self._store, "set_for_instance", None)
        if not callable(setter):
            raise ValueError("instance credential storage unavailable")
        setter(self._key, account, secret)


class RefreshPublicationOutcome(str, Enum):
    ACCEPTED = "accepted"
    SUPERSEDED = "superseded"
    REFUSED = "refused"
    FAILED = "failed"


@dataclass(frozen=True, slots=True)
class RefreshPublicationReceipt:
    sequence: int
    settings_revision: int
    outcome: RefreshPublicationOutcome
    error_code: str | None = None

    def __post_init__(self) -> None:
        if type(self.sequence) is not int or self.sequence <= 0:
            raise ValueError("invalid refresh receipt sequence")
        if type(self.settings_revision) is not int or self.settings_revision < 0:
            raise ValueError("invalid refresh receipt revision")
        if type(self.outcome) is not RefreshPublicationOutcome:
            raise ValueError("invalid refresh receipt outcome")
        if self.outcome is RefreshPublicationOutcome.FAILED:
            if self.error_code != "state_persistence_failed":
                raise ValueError("invalid refresh failure code")
        elif self.error_code is not None:
            raise ValueError("unexpected refresh receipt error code")


@dataclass(frozen=True, slots=True)
class ProviderUsageState:
    snapshots: tuple[ProviderUsageSnapshot, ...]
    refreshed_at: float | None
    next_refresh_at: float | None
    refreshing: bool

    def by_provider(self, provider_id: str) -> ProviderUsageSnapshot:
        matches = tuple(
            snapshot for snapshot in self.snapshots if snapshot.provider_id == provider_id
        )
        if len(matches) > 1:
            raise ValueError("provider usage lookup is ambiguous; choose a source instance")
        if not matches:
            raise KeyError(provider_id)
        return matches[0]

    def by_instance(
        self,
        provider_id: str,
        source_instance_id: str = "default",
    ) -> ProviderUsageSnapshot:
        try:
            return next(
                snapshot
                for snapshot in self.snapshots
                if snapshot.identity == (provider_id, source_instance_id)
            )
        except StopIteration as exc:
            raise KeyError((provider_id, source_instance_id)) from exc


@dataclass(frozen=True, slots=True)
class ProviderUsageApply:
    state: ProviderUsageState
    settings: ProviderPresentationSettings
    #: The durable document used by collection and Settings checkboxes. Keep
    #: this beside, rather than inside, the presentation projection so a
    #: worker apply cannot erase the identity-bearing source of truth.
    usage_settings: ProviderUsageSettings | None = None

    def __post_init__(self) -> None:
        if type(self.state) is not ProviderUsageState:
            raise ValueError("invalid provider usage state")
        if type(self.settings) is not ProviderPresentationSettings:
            raise ValueError("invalid provider usage settings")
        if self.usage_settings is not None and type(self.usage_settings) is not ProviderUsageSettings:
            raise ValueError("invalid durable provider usage settings")


def _empty_snapshot(
    provider_id: str,
    *,
    observed_at: float,
    state: ProviderSourceState,
    reason: str | None = None,
    action: str | None = None,
    source_instance_id: str = "default",
) -> ProviderUsageSnapshot:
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
        source_instance_id=source_instance_id,
    )


def _default_collectors() -> dict[str, Collector]:
    """Every shipped collector, each behind its provider's usage consent."""
    from .provider_usage_consent import consent_gated_collectors

    return dict(consent_gated_collectors(live_probe=codex_app_server_probe))


def _machine_is_constrained() -> bool:
    """Low Power Mode or serious thermal pressure, best effort."""
    try:
        from .native_process_info import ProcessInfo as NSProcessInfo

        info = NSProcessInfo.processInfo()
        if bool(info.isLowPowerModeEnabled()):
            return True
        # NSProcessInfoThermalStateSerious == 2
        return int(info.thermalState()) >= 2
    except Exception:
        return False


@dataclass(frozen=True, slots=True)
class _CollectJob:
    """One provider instance a refresh has decided to ask."""

    #: Where the answer goes among the refresh's snapshots (settings order).
    slot: int
    preference: ProviderCollectionFeature
    collector: Collector
    #: Nothing in these two is read once the job runs; they are what the
    #: refresh decided on before it asked, kept for the failure gate.
    gate: FailureGate
    fingerprint: tuple | None
    #: The person just ran `grok login`: clear a wedged stored-token copy
    #: before the collector reads, so the fresh file wins at once.
    #: Background-safe: file reads only, never a prompt.
    repair_grok: bool

    @property
    def identity(self) -> tuple[str, str]:
        return self.preference.identity

    @property
    def provider_id(self) -> str:
        return self.preference.provider_id


class _RefreshBooks:
    """What one refresh carries from provider to provider.

    Every entry is keyed by provider instance, so the answers can be settled
    in whatever order they arrive and the books come out the same. Only the
    refresh's own thread touches them; collectors never do.
    """

    __slots__ = (
        "collector_incidents",
        "failure_gates",
        "found_provider_ids",
        "incident_decisions",
        "last_known_good",
        "refreshed_provider_ids",
    )

    def __init__(
        self,
        failure_gates: dict[tuple[str, str], FailureGate],
        last_known_good: dict[tuple[str, str, str], ProviderUsageSnapshot],
    ) -> None:
        self.failure_gates = failure_gates
        self.last_known_good = last_known_good
        self.refreshed_provider_ids: set[str] = set()
        #: Providers with at least one source found on this Mac. Only these
        #: are asked about an incident: a status page is never contacted for
        #: a provider that is not installed.
        self.found_provider_ids: set[str] = set()
        self.collector_incidents: dict[tuple[str, str], str] = {}
        self.incident_decisions: dict[str, str | None] = {}


@dataclass(slots=True)
class _LiveCollector:
    provider_id: str
    thread: threading.Thread
    done: threading.Event = field(default_factory=threading.Event)
    timed_out: bool = False

    def is_active(self) -> bool:
        return not self.done.is_set() and self.thread.is_alive()


class _CollectionRound:
    """Asks a refresh's providers a few at a time, each under a deadline.

    Every collector runs on its own short-lived thread and reports through
    one queue; the thread that drives the round is the only one that reads
    that queue, so the refresh's bookkeeping stays single-threaded. Jobs
    start in the order given (settings order). Two jobs for the same provider
    never run together: several collectors keep small caches of their own,
    and an account's second instance should not race its first.

    A collector that is still running when its deadline passes is given up
    on: the round reports a failure for it and moves on. Python cannot stop
    a thread, so the late answer, if it ever comes, is dropped. A thread
    that never returns is a daemon and costs one idle thread, where before
    it would have held every later refresh behind it for good. Until that
    thread ends its provider stays busy for the rest of the round, so a
    second instance of the same provider is not started beside it; it is
    reported as timed out too, since that provider is still not answering.
    """

    def __init__(
        self,
        jobs: list[_CollectJob],
        *,
        run: Callable[[_CollectJob], ProviderUsageSnapshot],
        unanswered: Callable[[_CollectJob, str], ProviderUsageSnapshot],
        max_concurrent: int,
        deadline_seconds: float,
        monotonic: Callable[[], float],
        poll_seconds: float = SUPERSESSION_POLL_SECONDS,
        live_collectors: list[_LiveCollector] | None = None,
        live_lock: threading.RLock | None = None,
    ) -> None:
        self._pending: deque[_CollectJob] = deque(jobs)
        #: slot -> (job, monotonic time its deadline passes)
        self._running: dict[int, tuple[_CollectJob, float]] = {}
        #: slot -> the live collector token running it, while it is running.
        self._tokens: dict[int, _LiveCollector] = {}
        #: Service-wide (or round-local) live collector threads, retained until
        #: each collector exits so timed-out or abandoned threads still count
        #: against concurrency limits and per-provider exclusion.
        self._live_collectors: list[_LiveCollector] = (
            [] if live_collectors is None else live_collectors
        )
        self._live_lock = live_lock
        self._results: queue.SimpleQueue[tuple[int, ProviderUsageSnapshot]] = (
            queue.SimpleQueue()
        )
        self._run = run
        self._unanswered = unanswered
        self._max_concurrent = max_concurrent
        self._deadline_seconds = deadline_seconds
        self._monotonic = monotonic
        self._poll_seconds = poll_seconds

    @property
    def finished(self) -> bool:
        return not self._pending and not self._running

    @property
    def in_flight(self) -> int:
        """How many collectors are running and not yet given up on."""
        return len(self._running)

    def abandon(self) -> None:
        """Stop waiting: ask no one else and give up on what is running.

        For a refresh that has been replaced, whose answers would be thrown
        away anyway. Nothing is interrupted (a thread cannot be): each
        running collector finishes on its own daemon thread and its late
        answer goes to this round's queue, which nobody reads. So an
        abandoned collector can briefly overlap the replacing refresh's
        collector for the same provider; that is the price of not holding a
        newer request, such as a click on Fix sign-in, behind the slowest
        provider of an older one.
        """
        self._pending.clear()
        for slot in tuple(self._running):
            self._give_up_on(slot, timed_out=False)

    def settled_all(self, provider_id: str) -> bool:
        """True when no job for ``provider_id`` is waiting or running."""
        return not any(
            job.provider_id == provider_id
            for job in (*self._pending, *(job for job, _ in self._running.values()))
        )

    def advance(
        self,
        *,
        wake_at: float | None = None,
    ) -> list[tuple[_CollectJob, ProviderUsageSnapshot]]:
        """Start what can start, then wait for the next thing to happen.

        Returns the jobs that finished or ran out of time, possibly none when
        ``wake_at`` (a ``monotonic`` time) arrives first. A job that finishes
        in the same moment its deadline passes counts as finished.
        """
        self._start_eligible()
        if not self._running:
            if not self._pending:
                return []
            # No pending job could start because surviving threads already
            # occupy every concurrency slot or every pending provider is stuck.
            unrunnable: list[tuple[_CollectJob, ProviderUsageSnapshot]] = []
            while self._pending:
                job = self._pending.popleft()
                unrunnable.append((job, self._unanswered(job, "response_timed_out")))
            return unrunnable
        wake = min(deadline for _job, deadline in self._running.values())
        if wake_at is not None:
            wake = min(wake, wake_at)
        outcomes: list[tuple[int, ProviderUsageSnapshot]] = []
        try:
            # Never block longer than the poll: the caller looks up between
            # calls to see whether this refresh was replaced.
            outcomes.append(
                self._results.get(
                    timeout=max(0.0, min(wake - self._monotonic(), self._poll_seconds))
                )
            )
        except queue.Empty:
            pass
        while True:
            try:
                outcomes.append(self._results.get_nowait())
            except queue.Empty:
                break
        finished: list[tuple[_CollectJob, ProviderUsageSnapshot]] = []
        for slot, candidate in outcomes:
            entry = self._running.pop(slot, None)
            if entry is not None:
                self._tokens.pop(slot, None)
                finished.append((entry[0], candidate))
        now = self._monotonic()
        for slot, (job, deadline) in tuple(self._running.items()):
            if deadline <= now:
                self._give_up_on(slot, timed_out=True)
                finished.append((job, self._unanswered(job, "response_timed_out")))
        # A job whose provider still has a collector that was given up on, and
        # none running, will not get a turn this round: that provider is not
        # answering, so it times out too rather than waiting for a thread that
        # may never return.
        running = {job.provider_id for job, _deadline in self._running.values()}
        stuck = self._stuck_providers() - running
        for job in tuple(self._pending):
            if job.provider_id in stuck:
                self._pending.remove(job)
                finished.append((job, self._unanswered(job, "response_timed_out")))
        self._start_eligible()
        if not self._running and self._pending:
            while self._pending:
                job = self._pending.popleft()
                finished.append((job, self._unanswered(job, "response_timed_out")))
        return finished

    def _active_live(self) -> list[_LiveCollector]:
        if self._live_lock is not None:
            with self._live_lock:
                self._live_collectors[:] = [
                    entry for entry in self._live_collectors if entry.is_active()
                ]
                return list(self._live_collectors)
        self._live_collectors[:] = [
            entry for entry in self._live_collectors if entry.is_active()
        ]
        return list(self._live_collectors)

    def _register_live(self, token: _LiveCollector) -> None:
        if self._live_lock is not None:
            with self._live_lock:
                self._live_collectors.append(token)
        else:
            self._live_collectors.append(token)

    def _give_up_on(self, slot: int, *, timed_out: bool = True) -> None:
        """Stop counting ``slot`` as running; its live token stays tracked until exit."""
        self._running.pop(slot)
        token = self._tokens.pop(slot, None)
        if token is not None and timed_out:
            token.timed_out = True

    def _stuck_providers(self) -> set[str]:
        """Providers with a surviving timed-out collector thread."""
        running = {job.provider_id for job, _deadline in self._running.values()}
        return {
            entry.provider_id for entry in self._active_live() if entry.timed_out
        } - running

    def _start_eligible(self) -> None:
        while self._pending:
            active = self._active_live()
            if len(active) >= self._max_concurrent:
                return
            busy = {
                entry.provider_id for entry in active if entry.timed_out
            } | {
                job.provider_id for job, _deadline in self._running.values()
            }
            chosen = next(
                (job for job in self._pending if job.provider_id not in busy),
                None,
            )
            if chosen is None:
                return
            self._pending.remove(chosen)
            self._running[chosen.slot] = (
                chosen,
                self._monotonic() + self._deadline_seconds,
            )
            token: _LiveCollector | None = None
            try:
                done = threading.Event()
                thread = threading.Thread(
                    target=self._collect,
                    args=(chosen, done),
                    name=f"JRBarProviderCollect-{chosen.provider_id}",
                    daemon=True,
                )
                token = _LiveCollector(chosen.provider_id, thread, done)
                self._tokens[chosen.slot] = token
                self._register_live(token)
                thread.start()
            except Exception:
                self._tokens.pop(chosen.slot, None)
                if token is not None:
                    token.done.set()
                # No thread to run it on: a failure for this provider now,
                # not a wait for a deadline that nothing is counting down to.
                self._results.put(
                    (chosen.slot, self._unanswered(chosen, "collector_failed"))
                )

    def _collect(self, job: _CollectJob, done: threading.Event | None = None) -> None:
        try:
            candidate = self._run(job)
        except BaseException:
            # `run` answers its own failures; this is the thread's last
            # resort so the round is never left waiting for a deadline.
            candidate = self._unanswered(job, "collector_failed")
        finally:
            if done is not None:
                done.set()
        self._results.put((job.slot, candidate))


class ProviderUsageService:
    def __init__(
        self,
        *,
        settings_loader: Callable[[], ProviderUsageSettings | object],
        credentials: object,
        home: Path,
        collectors: dict[str, Collector] | None = None,
        clock: Callable[[], float] = time.time,
        state_loader: Callable[[], ProviderUsageState] | None = None,
        state_saver: Callable[[ProviderUsageState], object] | None = None,
        receipt_handler: Callable[[RefreshPublicationReceipt], object] | None = None,
        incident_lookup: IncidentLookup = _default_incident_lookup,
        extra_source: Callable[..., tuple[ProviderUsageSnapshot, ...]] | None = None,
        max_concurrent_collectors: int = DEFAULT_MAX_CONCURRENT_COLLECTORS,
        collector_deadline_seconds: float = DEFAULT_COLLECTOR_DEADLINE_SECONDS,
        partial_publish_after_seconds: float | None = DEFAULT_PARTIAL_PUBLISH_AFTER_SECONDS,
        monotonic: Callable[[], float] = time.monotonic,
        timer_factory: Callable[..., object] = threading.Timer,
    ) -> None:
        if type(max_concurrent_collectors) is not int or max_concurrent_collectors < 1:
            raise ValueError("invalid collector concurrency")
        if (
            isinstance(collector_deadline_seconds, bool)
            or not isinstance(collector_deadline_seconds, (int, float))
            or not math.isfinite(float(collector_deadline_seconds))
            or float(collector_deadline_seconds) <= 0.0
        ):
            raise ValueError("invalid collector deadline")
        if partial_publish_after_seconds is not None and (
            isinstance(partial_publish_after_seconds, bool)
            or not isinstance(partial_publish_after_seconds, (int, float))
            or not math.isfinite(float(partial_publish_after_seconds))
            or float(partial_publish_after_seconds) < 0.0
        ):
            raise ValueError("invalid partial publication delay")
        self._max_concurrent_collectors = max_concurrent_collectors
        self._collector_deadline_seconds = float(collector_deadline_seconds)
        self._partial_publish_after = (
            None
            if partial_publish_after_seconds is None
            else float(partial_publish_after_seconds)
        )
        self._monotonic = monotonic
        self._settings_loader = settings_loader
        self._credentials = credentials
        self._home = Path(home)
        self._collectors = dict(_default_collectors() if collectors is None else collectors)
        self._clock = clock
        self._timer_factory = timer_factory
        self._due_timer = None
        self._due_timer_revision = 0
        self._auth_poll_at: float | None = None
        self._scheduled_callback = None
        self._reset_attempts: set[tuple[tuple[str, str], float]] = set()
        self._reset_retries: dict[tuple[tuple[str, str], float], float] = {}
        self._state_saver = state_saver
        if receipt_handler is not None and not callable(receipt_handler):
            raise ValueError("invalid refresh receipt handler")
        self._receipt_handler = receipt_handler
        self._incident_lookup = incident_lookup
        #: Snapshots from outside the configured providers: the CLIProxyAPI
        #: hub's accounts (cliproxy_hub.HubSource), each its own instance.
        self._extra_source = extra_source
        self._lock = threading.RLock()
        self._closed = False
        self._settings_snapshot: ProviderUsageSettings | None = None
        self._settings_revision = 0
        self._explicit_settings_revision: int | None = None
        loaded_state = (
            state_loader()
            if state_loader is not None
            else ProviderUsageState((), None, None, False)
        )
        if type(loaded_state) is not ProviderUsageState or loaded_state.refreshing:
            loaded_state = ProviderUsageState((), None, None, False)
        loaded_state, withheld = self._identity_checked_restored_state(loaded_state)
        self._last_known_good: dict[tuple[str, str, str], ProviderUsageSnapshot] = {
            self._continuity_key(snapshot): snapshot
            for snapshot in (*loaded_state.snapshots, *withheld)
            if snapshot.state in {ProviderSourceState.READY, ProviderSourceState.STALE}
            and self._can_retain(snapshot)
        }
        self._state = loaded_state
        self._callbacks: list[
            tuple[int, Callable[[ProviderUsageState], None]]
        ] = []
        self._worker: threading.Thread | None = None
        self._workers: set[threading.Thread] = set()
        self._live_collectors: list[_LiveCollector] = []
        self._pending_refresh: tuple[
            int, tuple[ProviderRefreshScope, ...] | None, bool
        ] | None = None
        self._refresh_generation = 0
        # Per-provider retry gates (see provider_reconnect): terminal
        # auth failures wait for the credential source to change,
        # transient failures ride an exponential ladder. In-memory only
        # -- a relaunch deliberately retries everything once.
        self._failure_gates: dict[tuple[str, str], FailureGate] = {}
        self._refresh_sequence = 0
        self._last_publication_revision: int | None = None
        #: When the owner last opened the menu -- the cadence ladder's
        #: only attention signal. None means 'not since launch'.
        self._menu_last_opened_at: float | None = None
        #: True while the LED bar renders Quota Runway.
        self._ambient_usage_visible = False
        self._active_work = False
        #: While a jump waits for its confirming read, the last moment it
        #: can still be confirmed (note_reset_candidates); None otherwise.
        self._reset_confirm_until: float | None = None
        #: What was degraded at the last accepted read, and since when it
        #: has been degraded that way: a source that stays broken is asked
        #: less often (adaptive_refresh.DEGRADED_BACKOFF_LADDER).
        self._degraded_signature: frozenset = frozenset()
        self._degraded_since: float | None = None
        #: Per-instance scheduled refresh deadlines so a degraded provider's
        #: faster retry cadence does not pull healthy providers forward.
        self._provider_next_refresh_at: dict[tuple[str, str], float] = {}
        #: When each instance was last asked, so "Updated 20m ago" follows the
        #: oldest healthy reading and not the latest retry of a broken one.
        self._provider_asked_at: dict[tuple[str, str], float] = {}
        self._reset_due: tuple[float, tuple[tuple[str, str], ...]] | None = None
        self._last_cadence_plan = plan_adaptive_refresh_cadence(
            (),
            observed_at=0.0,
        )

    @staticmethod
    def _can_retain(snapshot: ProviderUsageSnapshot) -> bool:
        """Whether a reading may stand as its account's last good reading.

        A provider that always names its account (``names_account``) keeps
        only a reading that does; any other reading is kept under whatever
        account it names (``_continuity_key``), so it can only stand in for
        that same account (``same_account``).
        """
        return (
            not provider_descriptor(snapshot.provider_id).names_account
            or snapshot.account_discriminator is not None
        )

    @staticmethod
    def _is_invented_antigravity_reading(snapshot: ProviderUsageSnapshot) -> bool:
        """The READY "Antigravity CLI 100% left" lane older builds made up.

        One rule shared with the saved-file reader
        (``provider_usage_platform.is_invented_antigravity_reading``), so a
        state that reaches the daemon by any road is purged the same way.
        """
        from .provider_usage_platform import is_invented_antigravity_reading

        return is_invented_antigravity_reading(snapshot)

    def _identity_checked_restored_state(
        self,
        state: ProviderUsageState,
    ) -> tuple[ProviderUsageState, tuple[ProviderUsageSnapshot, ...]]:
        """Show a saved reading again only for the account it was read for.

        One rule for every provider (``same_account``). A saved reading that
        names no account (usage off, disabled, a provider that never names
        one) comes back as it was, except that a provider which always names
        its account (``names_account``) proves nothing with an unnamed
        reading. A saved reading that names an account comes back only when
        this Mac's own files name the same account now
        (``LOCAL_ACCOUNT_PROBES``, read only while the provider's usage is
        on). One that cannot be proved that way is not shown, and is
        returned second, to stand as that account's last good reading: if
        the first live read is of the same account and fails, the card shows
        it stale; if it is of another account, it is never used.

        Also drops a saved Antigravity reading no server ever measured, so
        it is not served back as a stale "last known good", and a saved
        reading whose provider's usage is off.
        """
        snapshots = tuple(
            # A 0% an older version saved for a window nobody had started.
            without_codex_placeholder(snapshot, None)
            for snapshot in self._without_unconsented_readings(state.snapshots)
            if not self._is_invented_antigravity_reading(snapshot)
        )
        probed = {
            snapshot.provider_id
            for snapshot in snapshots
            if snapshot.account_discriminator is not None
            and snapshot.source_instance_id == "default"
            and snapshot.reason_code != USAGE_OFF_REASON
            and snapshot.provider_id in LOCAL_ACCOUNT_PROBES
            and self._usage_on(snapshot.identity)
        }
        current: dict[str, str | None] = {}
        for provider_id in sorted(probed):
            try:
                current[provider_id] = LOCAL_ACCOUNT_PROBES[provider_id](
                    self._home, float(self._clock())
                )
            except Exception:
                current[provider_id] = None
        kept: list[ProviderUsageSnapshot] = []
        withheld: list[ProviderUsageSnapshot] = []
        for snapshot in snapshots:
            if snapshot.reason_code == USAGE_OFF_REASON:
                kept.append(snapshot)
                continue
            if snapshot.account_discriminator is None:
                # An unnamed reading of a provider that always names its
                # account cannot be tied to the account signed in now.
                if provider_descriptor(snapshot.provider_id).names_account and (snapshot.lanes or names_an_account(snapshot)):
                    continue
                kept.append(snapshot)
                continue
            if current.get(snapshot.provider_id) == snapshot.account_discriminator:
                kept.append(snapshot)
                continue
            if snapshot.provider_id in LOCAL_ACCOUNT_PROBES and snapshot.provider_id != "codex":
                continue
            if snapshot.provider_id not in LOCAL_ACCOUNT_PROBES:
                withheld.append(snapshot)
            kept.append(_empty_snapshot(
                snapshot.provider_id, observed_at=snapshot.observed_at,
                state=ProviderSourceState.UNAVAILABLE, reason="waiting_for_first_reading",
                action="Retry", source_instance_id=snapshot.source_instance_id,
            ))
        if tuple(kept) == tuple(state.snapshots):
            return state, ()
        return replace(state, snapshots=tuple(kept), next_refresh_at=None), tuple(withheld)

    def _usage_on(self, identity: tuple[str, str]) -> bool:
        """Whether this provider instance's usage read is on (so its sign-in
        may be read), from the saved settings; False when they cannot be
        read."""
        collector = self._collectors.get(identity[0])
        if not getattr(collector, "requires_usage_consent", False):
            return True
        try:
            loaded = self._settings_loader()
            settings = getattr(loaded, "settings", loaded)
            preferences = {item.identity: item for item in settings.providers}
        except Exception:
            return False
        preference = preferences.get(identity)
        return bool(preference is not None and preference.usage_consented)

    def _without_unconsented_readings(
        self,
        snapshots: tuple[ProviderUsageSnapshot, ...],
    ) -> tuple[ProviderUsageSnapshot, ...]:
        """A saved reading must not outlive the consent that allowed it."""
        gated = {
            provider_id
            for provider_id, collector in self._collectors.items()
            if getattr(collector, "requires_usage_consent", False)
        }
        if not gated or not any(item.provider_id in gated for item in snapshots):
            return tuple(snapshots)
        try:
            loaded = self._settings_loader()
            settings = getattr(loaded, "settings", loaded)
            preferences = {item.identity: item for item in settings.providers}
        except Exception:
            return tuple(snapshots)
        from .provider_usage_consent import overlay_usage_off

        def hub_reading_of_an_off_provider(item: ProviderUsageSnapshot) -> bool:
            # The CLIProxyAPI hub's accounts follow the provider's own switch.
            main = preferences.get((item.provider_id, "default"))
            return (
                item.provider_id in gated
                and item.source_instance_id.startswith("cliproxy")
                and not (main is not None and main.enabled and main.usage_consented)
            )

        return tuple(
            overlay_usage_off(item, preferences[item.identity])
            if item.provider_id in gated and item.identity in preferences
            else item
            for item in snapshots
            if not hub_reading_of_an_off_provider(item)
        )

    @staticmethod
    def _continuity_key(snapshot: ProviderUsageSnapshot) -> tuple[str, str, str]:
        return (
            snapshot.provider_id,
            snapshot.source_instance_id,
            snapshot.account_discriminator or "",
        )

    def note_active_work(self, active: bool) -> None:
        """Working main sessions keep usage fresh without a menu visit."""
        with self._lock:
            active = bool(active)
            if active == self._active_work:
                return
            self._active_work = active
            self._replan_cached_cadence_locked(float(self._clock()))

    def note_ambient_usage_visible(self, visible: bool) -> None:
        """Tell the cadence whether a usage number is on screen already."""
        with self._lock:
            self._ambient_usage_visible = bool(visible)
            self._replan_cached_cadence_locked(float(self._clock()))

    def note_reset_candidates(self, confirm_until: float | None) -> None:
        """Tell the cadence a jump in remaining is waiting to be confirmed.

        A jump is announced only after a second read 1 to 30 minutes
        later agrees (provider_usage_qol.confirm_reset_events). The idle
        cadence is 30 minutes, so without this the confirming read would
        usually come too late. Until ``confirm_until`` the next read comes
        within two minutes; None when nothing is waiting.
        """
        with self._lock:
            until = None if confirm_until is None else float(confirm_until)
            if until is not None and not math.isfinite(until):
                until = None
            self._reset_confirm_until = until
            self._replan_cached_cadence_locked(float(self._clock()))

    def note_menu_opened(self, *, now: float | None = None) -> None:
        """Record a visit; the cadence ladder keys off how long ago."""
        with self._lock:
            observed_at = float(self._clock()) if now is None else float(now)
            self._menu_last_opened_at = observed_at
            self._replan_cached_cadence_locked(observed_at)

    @staticmethod
    def _failing_identities(snapshots, gates) -> set[tuple[str, str]]:
        """Broken instances, and those that fail behind a last good number
        (their card reads stale, not broken)."""
        return {s.identity for s in snapshots if is_degraded_snapshot(s)} | {
            identity for identity, gate in gates.items() if gate.strikes
        }

    def _healthy_interval(
        self, snapshots, plan: AdaptiveRefreshPlan, observed_at: float,
    ) -> float:
        if plan.reason is not AdaptiveRefreshReason.DEGRADED_SOURCE:
            return plan.interval_seconds
        return plan_adaptive_refresh_cadence(
            tuple(s for s in snapshots if not is_degraded_snapshot(s)),
            observed_at=observed_at, menu_last_opened_at=self._menu_last_opened_at,
            constrained=plan.constrained, ambient_usage_visible=self._ambient_usage_visible,
            active_work=self._active_work, reset_confirm_until=self._reset_confirm_until,
        ).interval_seconds

    def _replan_cached_cadence_locked(self, observed_at: float) -> None:
        """Shorten an accepted schedule when a local attention signal changes."""
        plan = plan_adaptive_refresh_cadence(
            self._state.snapshots,
            observed_at=observed_at,
            menu_last_opened_at=self._menu_last_opened_at,
            constrained=self._last_cadence_plan.constrained,
            ambient_usage_visible=self._ambient_usage_visible,
            active_work=self._active_work,
            reset_confirm_until=self._reset_confirm_until,
            degraded_for_seconds=self._degraded_for(observed_at),
        )
        if self._provider_next_refresh_at:
            healthy = self._healthy_interval(self._state.snapshots, plan, observed_at)
            failing = self._failing_identities(self._state.snapshots, self._failure_gates)
            self._provider_next_refresh_at = {
                identity: min(due_at, observed_at + (plan.interval_seconds if identity in failing else healthy))
                for identity, due_at in self._provider_next_refresh_at.items()
            }
        next_refresh_at = self._state.next_refresh_at
        if next_refresh_at is not None:
            next_refresh_at = min(
                next_refresh_at,
                observed_at + plan.interval_seconds,
            )
            self._state = replace(self._state, next_refresh_at=next_refresh_at)
        self._last_cadence_plan = plan
        self._schedule_due_locked()

    @staticmethod
    def _reset_boundary_eligible(snapshot, gate) -> bool:
        if gate.terminal or snapshot.state not in {
            ProviderSourceState.READY, ProviderSourceState.STALE,
            ProviderSourceState.UNAVAILABLE, ProviderSourceState.ERROR,
        }:
            return False
        if gate.strikes and snapshot.reason_code not in {
            "network_unavailable", "response_timed_out", "collector_failed",
            "invalid_provider_response",
        }:
            return False
        return True

    def _reset_boundary_read(self, snapshot, gate, observed_at: float) -> bool:
        """Read a known reset, then allow one short transport recovery."""
        if not self._reset_boundary_eligible(snapshot, gate):
            return False
        with self._lock:
            due = [
                (snapshot.identity, lane.reset_at)
                for lane in snapshot.lanes
                if lane.reset_at is not None
                and snapshot.observed_at < lane.reset_at <= observed_at
                and (snapshot.identity, lane.reset_at) not in self._reset_attempts
            ]
            self._reset_attempts.update(due)
            for key in due:
                self._reset_retries[key] = observed_at + _RESET_RECOVERY_SECONDS
            retries = [
                key for key, deadline in self._reset_retries.items()
                if key[0] == snapshot.identity and deadline <= observed_at
            ]
            for key in retries:
                del self._reset_retries[key]
            return bool(due or retries)

    def _cancel_due_locked(self) -> None:
        self._due_timer_revision += 1
        if self._due_timer is not None:
            self._due_timer.cancel()
            self._due_timer = None

    def _watched_auth_providers_locked(self) -> tuple[tuple[str, str], ...]:
        settings = self._settings_snapshot
        if settings is None:
            return ()
        return tuple(
            preference.identity for preference in settings.providers
            if watches_credentials(preference.provider_id)
            and preference.source_instance_id == "default"
            and preference.enabled and preference.usage_consented
            and preference.provider_id in self._collectors
            and self._failure_gates.get(preference.identity, FailureGate()).terminal
        )

    def _changed_auth_providers_locked(self) -> tuple[tuple[str, str], ...]:
        return tuple(
            identity for identity in self._watched_auth_providers_locked()
            if credential_fingerprint(self._home, identity[0], cached_only=True)
            != self._failure_gates[identity].terminal_fingerprint
        )

    def _schedule_due_locked(self) -> None:
        self._cancel_due_locked()
        if self._closed or self._scheduled_callback is None:
            return
        deadline = self._state.next_refresh_at
        if deadline is None:
            self._reset_due = None
            return
        now = float(self._clock())
        resets = [
            (snapshot.identity, lane.reset_at)
            for snapshot in self._state.snapshots
            for lane in snapshot.lanes
            if lane.reset_at is not None
            and (snapshot.identity, lane.reset_at) not in self._reset_attempts
            and (lane.reset_at > now or (
                snapshot.observed_at < lane.reset_at <= now
                and self._reset_boundary_eligible(
                    snapshot, self._failure_gates.get(snapshot.identity, FailureGate())
                )
            ))
        ]
        reset_providers = None
        resets.extend(
            (identity, retry_at)
            for (identity, _boundary), retry_at in self._reset_retries.items()
            if any(
                snapshot.identity == identity
                and self._reset_boundary_eligible(
                    snapshot, self._failure_gates.get(identity, FailureGate())
                )
                for snapshot in self._state.snapshots
            )
        )
        if resets:
            boundary = min(at for _identity, at in resets)
            reset_deadline = max(now, boundary)
            if reset_deadline <= deadline:
                deadline = reset_deadline
                reset_providers = tuple(dict.fromkeys(identity for identity, at in resets if at == boundary))
        self._reset_due = (deadline, reset_providers) if reset_providers else None
        self._state = replace(self._state, next_refresh_at=deadline)
        # While signed out, inspect only source attributes once a minute.
        # An unchanged source makes no provider request and keeps its cadence.
        if self._watched_auth_providers_locked():
            if self._auth_poll_at is None or self._auth_poll_at <= now:
                self._auth_poll_at = now + 60.0
            wake_at = min(deadline, self._auth_poll_at)
        else:
            self._auth_poll_at = None
            wake_at = deadline
        revision = self._due_timer_revision

        def due() -> None:
            # Timer callbacks run off-main. Never hold the service lock across
            # a Keychain subprocess; request() reads its cached stamps only.
            with self._lock:
                if self._closed or revision != self._due_timer_revision:
                    return
                watched = self._watched_auth_providers_locked()
            for identity in watched:
                credential_fingerprint(self._home, identity[0])
            with self._lock:
                if self._closed or revision != self._due_timer_revision:
                    return
                self._due_timer = None
                callback = self._scheduled_callback
                moment = float(self._clock())
                if moment < wake_at:
                    self._schedule_due_locked()
                    return
                if moment < deadline:
                    providers = self._changed_auth_providers_locked()
                    if not providers:
                        self._schedule_due_locked()
                        return
                else:
                    providers = reset_providers
            self.request(callback=callback, providers=providers)

        timer = self._timer_factory(max(0.0, wake_at - now), due)
        timer.daemon = True
        self._due_timer = timer
        timer.start()

    def _degraded_for(self, observed_at: float) -> float | None:
        """How long the sources degraded at the last accepted read have been
        degraded that way, or None when none is."""
        since = getattr(self, "_degraded_since", None)
        if since is None:
            return None
        return max(0.0, observed_at - since)

    def snapshot(self) -> ProviderUsageState:
        with self._lock:
            return self._state

    def settings_snapshot(self) -> ProviderUsageSettings | None:
        with self._lock:
            return self._settings_snapshot

    def cadence_plan(self) -> AdaptiveRefreshPlan:
        """Return the current scheduled cadence without reading system state."""
        with self._lock:
            return self._last_cadence_plan

    def _record_receipt(
        self,
        outcome: RefreshPublicationOutcome,
        settings_revision: int,
        *,
        error_code: str | None = None,
    ) -> RefreshPublicationReceipt:
        with self._lock:
            self._refresh_sequence += 1
            receipt = RefreshPublicationReceipt(
                self._refresh_sequence,
                settings_revision,
                outcome,
                error_code,
            )
            handler = self._receipt_handler
        if handler is not None:
            try:
                handler(receipt)
            except Exception:
                pass
        return receipt

    def note_settings_updated(self, settings: ProviderUsageSettings) -> None:
        if type(settings) is not ProviderUsageSettings:
            raise ValueError("invalid provider usage settings")
        with self._lock:
            self._settings_revision += 1
            self._settings_snapshot = settings
            self._explicit_settings_revision = self._settings_revision
            self._cancel_due_locked()

    def _collectible_identities(self, settings: ProviderCollectionSettings) -> tuple[tuple[str, str], ...]:
        return tuple(
            p.identity for p in settings.providers
            if p.enabled and (c := self._collectors.get(p.provider_id)) is not None
            and (p.usage_consented or not getattr(c, "requires_usage_consent", False))
        )

    def _has_collection_demand(self, settings: ProviderCollectionSettings) -> bool:
        return bool(self._collectible_identities(settings))

    def _due_providers_locked(self, now: float) -> tuple[tuple[str, str], ...] | None:
        if not self._provider_next_refresh_at:
            return None
        settings = self._settings_snapshot
        collectible = (self._collectible_identities(project_collection_settings(settings))
                       if settings is not None else tuple(self._provider_next_refresh_at))
        if not collectible:
            return None
        due = [i for i, at in self._provider_next_refresh_at.items() if at <= now]
        due.extend(i for i in collectible if i not in self._provider_next_refresh_at)
        if self._reset_due is not None and self._reset_due[0] <= now:
            due.extend(self._reset_due[1])
        due.extend(self._changed_auth_providers_locked())
        if due and settings is not None:
            # One switched off in the settings file: no request, but its card
            # has to say so.
            due.extend(p.identity for p in settings.providers if p.identity not in collectible)
        deduped = tuple(dict.fromkeys(due))
        return None if not deduped or set(collectible).issubset(deduped) else deduped

    def _settings(self) -> ProviderUsageSettings:
        settings, _revision = self._settings_with_revision()
        return settings

    def _settings_with_revision(self) -> tuple[ProviderUsageSettings, int]:
        with self._lock:
            starting_revision = self._settings_revision
        loaded = self._settings_loader()
        settings = getattr(loaded, "settings", loaded)
        if type(settings) is not ProviderUsageSettings:
            raise ValueError("invalid provider usage settings")
        with self._lock:
            # A user may save a menu preference while this load is in
            # flight. The worker can finish its already-started collection
            # with the version it read, but it must not overwrite the newer
            # explicit-action snapshot that AppKit should project.
            if self._settings_revision == starting_revision:
                if self._explicit_settings_revision == starting_revision:
                    # A bounded rerun can read a lagging source again. Keep
                    # the explicit edit as the projected snapshot for that
                    # rerun, then allow later ordinary loads to refresh it.
                    self._explicit_settings_revision = None
                else:
                    self._settings_snapshot = settings
        return settings, starting_revision

    def _run_refresh(
        self,
        *,
        providers: tuple[ProviderRefreshScope, ...] | None,
        force: bool = False,
        generation: int | None = None,
        publish_partials: bool = False,
    ) -> tuple[ProviderUsageState, RefreshPublicationOutcome]:
        """Ask the providers, a few at a time, and publish what they said.

        Three steps. First, in settings order and on this thread, decide for
        each configured instance whether it is skipped (out of scope, off,
        no collector, retry gate armed) or asked. Second, ask the instances
        that need asking a few at a time, each under a deadline; the answers
        are settled here, on this thread, as they arrive, so the retry gates,
        last-known-good readings and incident notes are exactly what they were
        when the loop was serial (all of them are keyed per instance, so
        arrival order cannot change them). Third, publish once, in settings
        order whatever order the answers came in.

        With ``publish_partials`` a refresh that is still waiting on slow
        providers first publishes the quick ones: each slow provider keeps the
        snapshot it had, so a partial state never drops a last good reading.
        """
        observed_at = float(self._clock())
        settings, settings_revision = self._settings_with_revision()
        collection_settings = project_collection_settings(settings)
        selected = None if providers is None else frozenset(providers)
        selected_provider_ids = frozenset(
            item for item in selected or () if isinstance(item, str)
        )
        selected_instances = frozenset(
            item for item in selected or ()
            if isinstance(item, tuple) and len(item) == 2
        )
        with self._lock:
            previous_state = self._state
            books = _RefreshBooks(
                dict(self._failure_gates),
                dict(self._last_known_good),
            )
        previous_by_provider = {
            snapshot.identity: snapshot for snapshot in previous_state.snapshots
        }
        #: One entry per configured instance, in settings order. None is an
        #: instance with nothing to show yet: out of scope with no earlier
        #: snapshot, or still being asked.
        slots: list[ProviderUsageSnapshot | None] = []
        jobs: list[_CollectJob] = []
        superseded = False
        for preference in collection_settings.providers:
            if generation is not None:
                with self._lock:
                    if self._closed or generation != self._refresh_generation:
                        superseded = True
                        break
            provider_id = preference.provider_id
            identity = preference.identity
            slot = len(slots)
            slots.append(None)
            if selected is not None and (
                provider_id not in selected_provider_ids
                and identity not in selected_instances
            ):
                slots[slot] = previous_by_provider.get(identity)
                continue
            if not preference.enabled:
                # A disabled provider's old failure gate must not
                # outlive the disable: re-enabling should probe fresh,
                # not serve the pre-disable failure for up to an hour.
                books.failure_gates.pop(identity, None)
                slots[slot] = _empty_snapshot(
                    provider_id,
                    observed_at=observed_at,
                    state=ProviderSourceState.DISABLED,
                    source_instance_id=preference.source_instance_id,
                )
                continue
            collector = self._collectors.get(provider_id)
            if collector is None:
                slots[slot] = _empty_snapshot(
                    provider_id,
                    observed_at=observed_at,
                    state=ProviderSourceState.SOURCE_NOT_FOUND,
                    reason="collector_not_configured",
                    action=f"Configure {provider_descriptor(provider_id).label}",
                    source_instance_id=preference.source_instance_id,
                )
                continue
            gate = books.failure_gates.get(identity, FailureGate())
            # A provider whose usage is off has its sign-in left alone, even
            # to check whether it changed.
            usage_off = bool(
                getattr(collector, "requires_usage_consent", False)
                and not preference.usage_consented
            )
            if usage_off:
                from .provider_usage_consent import usage_off_snapshot

                books.failure_gates.pop(identity, None)
                slots[slot] = usage_off_snapshot(
                    provider_id, observed_at=observed_at,
                    source_instance_id=preference.source_instance_id,
                )
                continue
            # CLI sign-in files belong to the default profile. Named
            # profiles use stored credentials, so they have nothing to
            # watch: a signed-out one retries on the slow hourly schedule
            # (should_collect), never on another account's CLI rotation.
            fingerprint = (
                credential_fingerprint(self._home, provider_id)
                if not usage_off and preference.source_instance_id == "default"
                else None
            )
            previous = previous_by_provider.get(identity)
            if previous is not None and not should_collect(
                gate,
                now=observed_at,
                fingerprint=fingerprint,
                forced=force or self._reset_boundary_read(previous, gate, observed_at),
            ):
                # The gate is armed and nothing changed: serve the last
                # snapshot instead of re-asking a server that already
                # said no. This is what stops a 429 from becoming a
                # permanent 429.
                slots[slot] = previous
                continue
            books.refreshed_provider_ids.add(provider_id)
            jobs.append(
                _CollectJob(
                    slot=slot,
                    preference=preference,
                    collector=collector,
                    gate=gate,
                    fingerprint=fingerprint,
                    repair_grok=(
                        provider_id == "grok"
                        and not usage_off
                        and preference.source_instance_id == "default"
                        and gate.terminal
                        and fingerprint != gate.terminal_fingerprint
                    ),
                )
            )
        #: What an instance shows while it is still being asked.
        carried = {job.slot: previous_by_provider.get(job.identity) for job in jobs}

        def current_snapshots() -> list[ProviderUsageSnapshot]:
            shown = (
                slot if slot is not None else carried.get(index)
                for index, slot in enumerate(slots)
            )
            return [snapshot for snapshot in shown if snapshot is not None]

        collection = _CollectionRound(
            jobs,
            run=lambda job: self._collect_job(job, observed_at),
            unanswered=lambda job, reason: self._unanswered_snapshot(
                job, observed_at, reason
            ),
            max_concurrent=self._max_concurrent_collectors,
            deadline_seconds=self._collector_deadline_seconds,
            monotonic=self._monotonic,
            live_collectors=self._live_collectors,
            live_lock=self._lock,
        )
        partial_due = (
            self._monotonic() + self._partial_publish_after
            if publish_partials and self._partial_publish_after is not None
            else None
        )
        unpublished = False
        if superseded:
            collection.abandon()
        while not collection.finished:
            if not superseded and generation is not None:
                with self._lock:
                    superseded = self._closed or generation != self._refresh_generation
                if superseded:
                    # This refresh's answers would only be thrown away, so stop
                    # waiting for them at once. A newer request, such as a click
                    # on Fix sign-in, must not sit behind this refresh's slowest
                    # provider. The running collectors cannot be interrupted:
                    # they finish on their own threads, and one can briefly
                    # overlap the newer refresh's collector for the same provider.
                    collection.abandon()
                    break
            answered = collection.advance(
                wake_at=partial_due if unpublished else None
            )
            for job, candidate in answered:
                slots[job.slot] = self._settle_candidate(
                    job,
                    candidate,
                    books,
                    observed_at=observed_at,
                )
            unpublished = unpublished or bool(answered)
            if (
                partial_due is not None
                and unpublished
                and not collection.finished
                and self._monotonic() >= partial_due
            ):
                self._decide_incidents(books, observed_at, collection=collection)
                shown = tuple(
                    self._with_incident_decisions(current_snapshots(), books)
                )
                if self._extra_source is not None:
                    # The hub's accounts keep what they showed until the
                    # final state asks the hub again.
                    shown = self._with_extra_snapshots(
                        shown,
                        previous_state,
                        observed_at=observed_at,
                        force=force,
                        wanted=False,
                    )
                self._publish_partial(
                    shown,
                    books,
                    generation=generation,
                    settings_revision=settings_revision,
                )
                unpublished = False
        state: ProviderUsageState | None = None
        cadence_plan: AdaptiveRefreshPlan | None = None
        active_work_at_plan = self._active_work
        if not superseded:
            self._decide_incidents(books, observed_at)
            ordered = tuple(self._with_incident_decisions(current_snapshots(), books))
            if self._extra_source is not None:
                ordered = self._with_extra_snapshots(
                    ordered,
                    previous_state,
                    observed_at=observed_at,
                    force=force,
                    # The hub keeps its own time, so every scheduled pass asks it.
                    wanted=selected is None or not force or bool(
                        {"claude", "codex"} & (selected_provider_ids | {p for p, _i in selected_instances})
                    ),
                )
            degraded_now = degraded_signature(ordered)
            if not degraded_now:
                degraded_since = None
            elif degraded_now == getattr(self, "_degraded_signature", frozenset()):
                degraded_since = getattr(self, "_degraded_since", None)
                if degraded_since is None:
                    degraded_since = observed_at
            else:
                degraded_since = observed_at
            active_work_at_plan = self._active_work
            cadence_plan = plan_adaptive_refresh_cadence(
                ordered,
                observed_at=observed_at,
                menu_last_opened_at=getattr(self, "_menu_last_opened_at", None),
                constrained=_machine_is_constrained(),
                ambient_usage_visible=bool(
                    getattr(self, "_ambient_usage_visible", False)
                ),
                active_work=active_work_at_plan,
                reset_confirm_until=getattr(self, "_reset_confirm_until", None),
                degraded_for_seconds=(
                    None
                    if degraded_since is None
                    else max(0.0, observed_at - degraded_since)
                ),
            )
            state = ProviderUsageState(
                snapshots=ordered,
                refreshed_at=observed_at,
                next_refresh_at=(observed_at + cadence_plan.interval_seconds
                                 if self._has_collection_demand(collection_settings) else None),
                refreshing=False,
            )
        # State publication and its durable save are one revision-fenced
        # critical section. An explicit settings edit cannot land between
        # the check and the save, and an older worker therefore cannot leak
        # either state or persistence past the edit.
        publication_outcome: RefreshPublicationOutcome
        publication_error: str | None = None
        with self._lock:
            if self._closed:
                publication_outcome = RefreshPublicationOutcome.REFUSED
                result = self._state
            elif (
                generation is not None
                and generation != self._refresh_generation
            ):
                publication_outcome = RefreshPublicationOutcome.SUPERSEDED
                result = self._state
            elif state is None or settings_revision != self._settings_revision:
                # `state` is None only for a replaced refresh, which the two
                # checks above already caught; this is the defensive net.
                publication_outcome = RefreshPublicationOutcome.SUPERSEDED
                result = self._state
            else:
                if active_work_at_plan != self._active_work:
                    cadence_plan = plan_adaptive_refresh_cadence(
                        state.snapshots, observed_at=observed_at,
                        menu_last_opened_at=self._menu_last_opened_at,
                        constrained=cadence_plan.constrained,
                        ambient_usage_visible=self._ambient_usage_visible,
                        active_work=self._active_work,
                        reset_confirm_until=self._reset_confirm_until,
                        degraded_for_seconds=self._degraded_for(observed_at),
                    )
                    state = replace(state, next_refresh_at=observed_at + cadence_plan.interval_seconds)
                collectible = self._collectible_identities(collection_settings)
                failing = self._failing_identities(state.snapshots, books.failure_gates)
                healthy = self._healthy_interval(state.snapshots, cadence_plan, observed_at) if collectible else 0.0
                updated_due: dict[tuple[str, str], float] = {}
                asked_at: dict[tuple[str, str], float] = {}
                for identity in collectible:
                    if selected is None or identity[0] in selected_provider_ids or identity in selected_instances:
                        asked_at[identity] = observed_at
                        updated_due[identity] = observed_at + (
                            cadence_plan.interval_seconds if identity in failing else healthy
                        )
                    else:
                        # Without a time of its own (after a restart) it keeps
                        # the one shared schedule it was saved with.
                        asked_at[identity] = self._provider_asked_at.get(
                            identity, self._state.refreshed_at or observed_at
                        )
                        updated_due[identity] = self._provider_next_refresh_at.get(
                            identity, self._state.next_refresh_at or observed_at
                        )
                self._provider_next_refresh_at = updated_due
                self._provider_asked_at = asked_at
                if not force:
                    healthy_asked = [at for identity, at in asked_at.items() if identity not in failing]
                    state = replace(state, refreshed_at=min(healthy_asked, default=observed_at))
                if collectible:
                    next_due = min(updated_due.values())
                    if any(i not in updated_due and i[1].startswith("cliproxy") for i in failing):
                        next_due = min(next_due, observed_at + cadence_plan.interval_seconds)
                    state = replace(state, next_refresh_at=next_due)
                unread_usage = selected is not None and any(
                    snapshot.lanes
                    and snapshot.provider_id not in selected_provider_ids
                    and snapshot.identity not in selected_instances
                    for snapshot in previous_state.snapshots
                )
                if (self._reset_confirm_until is not None and unread_usage
                        and self._state.next_refresh_at is not None
                        and state.next_refresh_at is not None):
                    # A scoped read cannot pay another source's confirmation
                    # read or postpone the deadline already reserved for it.
                    state = replace(state, next_refresh_at=min(
                        state.next_refresh_at, self._state.next_refresh_at,
                    ))
                self._state = state
                self._last_known_good = books.last_known_good
                self._failure_gates = books.failure_gates
                known_resets = {
                    (snapshot.identity, lane.reset_at)
                    for snapshot in state.snapshots for lane in snapshot.lanes
                    if lane.reset_at is not None
                }
                self._reset_attempts.intersection_update(known_resets)
                self._reset_retries = {
                    key: deadline for key, deadline in self._reset_retries.items()
                    if key in known_resets and any(
                        snapshot.identity == key[0]
                        # A valid response can still quote the ended window
                        # while the provider catches up. Keep its single
                        # recovery read just as for a transport failure.
                        and (snapshot.state in {
                            ProviderSourceState.READY, ProviderSourceState.STALE,
                        } or self._failure_gates.get(key[0], FailureGate()).strikes > 0)
                        and self._reset_boundary_eligible(
                            snapshot, self._failure_gates.get(key[0], FailureGate())
                        )
                        for snapshot in state.snapshots
                    )
                }
                self._last_cadence_plan = cadence_plan
                self._degraded_signature = degraded_now
                self._degraded_since = degraded_since
                self._last_publication_revision = settings_revision
                self._schedule_due_locked()
                state = self._state
                result = state
                publication_outcome = RefreshPublicationOutcome.ACCEPTED
                if self._state_saver is not None:
                    try:
                        self._state_saver(state)
                    except Exception:
                        publication_outcome = RefreshPublicationOutcome.FAILED
                        publication_error = "state_persistence_failed"
        self._record_receipt(
            publication_outcome,
            settings_revision,
            error_code=publication_error,
        )
        return result, publication_outcome

    def _collect_job(
        self,
        job: _CollectJob,
        observed_at: float,
    ) -> ProviderUsageSnapshot:
        """Run one instance's collector. Runs on a collection thread.

        Touches nothing but what it is handed and the service's read-only
        fields; the refresh's books are settled by the thread that started
        the round.
        """
        preference = job.preference
        current_settings = self._settings_snapshot
        if current_settings is not None:
            current = current_settings.preference(preference.provider_id, preference.source_instance_id)
            if not current.enabled:
                return _empty_snapshot(preference.provider_id, observed_at=observed_at,
                                       state=ProviderSourceState.DISABLED,
                                       source_instance_id=preference.source_instance_id)
            if getattr(job.collector, "requires_usage_consent", False) and not current.usage_consented:
                from .provider_usage_consent import usage_off_snapshot

                return usage_off_snapshot(preference.provider_id, observed_at=observed_at,
                                          source_instance_id=preference.source_instance_id)
        try:
            if job.repair_grok:
                # The user just ran `grok login`: clear any wedged
                # stored-token copy so the fresh file wins immediately.
                # Background-safe -- file reads only, never a prompt.
                try:
                    repair_grok_credential(
                        self._credentials,
                        home=self._home,
                        now=observed_at,
                    )
                except Exception:
                    pass
            candidate = job.collector(
                preference,
                self._home,
                observed_at,
                _InstanceCredentialView(
                    self._credentials,
                    ProviderInstanceKey(
                        job.provider_id,
                        preference.source_instance_id,
                    ),
                ),
            )
            if type(candidate) is not ProviderUsageSnapshot:
                raise ValueError("collector returned invalid snapshot")
            if candidate.identity != job.identity:
                candidate = replace(
                    candidate,
                    source_instance_id=preference.source_instance_id,
                )
            return candidate
        except Exception:
            return self._unanswered_snapshot(job, observed_at, "collector_failed")

    @staticmethod
    def _unanswered_snapshot(
        job: _CollectJob,
        observed_at: float,
        reason: str,
    ) -> ProviderUsageSnapshot:
        """A transient failure for an instance that gave no usable answer.

        A collector that raised is an error; one that ran past its deadline
        is unavailable. Both ride the transient retry ladder, and a provider
        with a last good reading keeps it, marked stale.
        """
        return _empty_snapshot(
            job.provider_id,
            observed_at=observed_at,
            state=(
                ProviderSourceState.UNAVAILABLE
                if reason == "response_timed_out"
                else ProviderSourceState.ERROR
            ),
            reason=reason,
            action="Retry",
            source_instance_id=job.preference.source_instance_id,
        )

    def _settle_candidate(
        self,
        job: _CollectJob,
        candidate: ProviderUsageSnapshot,
        books: _RefreshBooks,
        *,
        observed_at: float,
    ) -> ProviderUsageSnapshot:
        """Fold one instance's answer into the books; return what it shows."""
        identity = job.identity
        if candidate.reason_code == USAGE_OFF_REASON:
            # Usage is off: nothing was asked, nothing is retried, no status
            # page is looked up for a provider nothing found on this Mac,
            # and no earlier reading is kept as "last good" beyond the
            # person's consent.
            books.failure_gates.pop(identity, None)
            books.last_known_good = {
                key: value
                for key, value in books.last_known_good.items()
                if key[:2] != identity
            }
            return candidate
        if candidate.state is not ProviderSourceState.SOURCE_NOT_FOUND:
            # A source that is there but failing (signed out, rate
            # limited, erroring) is exactly when "the provider is down"
            # is worth saying, so only a missing source is skipped.
            books.found_provider_ids.add(job.provider_id)
        if candidate.incident:
            books.collector_incidents[identity] = candidate.incident
        if candidate.state in _TERMINAL_FAILURE_STATES:
            books.failure_gates[identity] = note_failure(
                job.gate,
                now=observed_at,
                terminal=True,
                fingerprint=job.fingerprint,
            )
        elif (candidate.state in _TRANSIENT_FAILURE_STATES
              and candidate.reason_code not in {"quota_service_not_running", "waiting_for_first_reading"}):
            books.failure_gates[identity] = note_failure(
                job.gate,
                now=observed_at,
                terminal=False,
                fingerprint=None,
            )
        else:
            books.failure_gates.pop(identity, None)
        candidate = self._with_proven_claude_account(candidate, books)
        continuity_key = self._continuity_key(candidate)
        previous_good = (
            books.last_known_good.get(continuity_key)
            if self._can_retain(candidate)
            else None
        )
        if previous_good is not None and not may_carry_forward(previous_good, candidate):
            # This read names another account: that account never shows the
            # previous account's numbers, even marked stale.
            previous_good = None
        if candidate.account_discriminator is not None:
            # This instance is now signed in to the account this reading
            # names: another account's last good reading must not outlive
            # the switch.
            books.last_known_good = {
                key: value
                for key, value in books.last_known_good.items()
                if key[:2] != identity or key == continuity_key
            }
        if (
            candidate.provider_id == "codex"
            and candidate.account_discriminator is not None
            and candidate.lanes
            and all(lane.source_id == "codex-rollouts" for lane in candidate.lanes)
            and previous_good is not None
            and previous_good.lanes
            and candidate.effective_read_at < previous_good.effective_read_at
        ):
            return replace(
                previous_good, observed_at=candidate.observed_at, read_at=previous_good.effective_read_at,
                state=ProviderSourceState.STALE, reason_code="reading_evidence_missing", action_label="Retry",
            )
        candidate = without_codex_placeholder(candidate, previous_good)
        if (
            candidate.state is ProviderSourceState.READY
            and not candidate.lanes
            and previous_good is not None
            and previous_good.lanes
        ):
            # A lane-less READY means "the scan worked and found no
            # quota evidence" -- e.g. Codex transcripts rotated away.
            # That is the ABSENCE of a reading, not a newer reading;
            # letting it overwrite last-known-good silently degraded
            # "48% left" to a bare "ready" card with no number.
            return replace(
                previous_good,
                observed_at=candidate.observed_at,
                # The scan ran now; the numbers were read earlier.
                read_at=previous_good.effective_read_at,
                state=ProviderSourceState.STALE,
                reason_code="reading_evidence_missing",
                action_label=previous_good.action_label or "Retry",
            )
        if candidate.state is ProviderSourceState.READY:
            if self._can_retain(candidate):
                books.last_known_good[continuity_key] = candidate
            return candidate
        if candidate.state is ProviderSourceState.UNSUPPORTED:
            # The source says this account HAS no quota (OpenCode
            # without a Go subscription). Old lanes are not a stale
            # reading of something that exists; they must go.
            books.last_known_good = {
                key: value
                for key, value in books.last_known_good.items()
                if key[:2] != identity
            }
            return candidate
        if candidate.state is ProviderSourceState.STALE and candidate.lanes:
            # The collector supplied measured lanes. Keep the verified
            # Codex evidence available for later failed reads.
            if candidate.provider_id == "codex" and candidate.account_discriminator is not None:
                books.last_known_good[continuity_key] = candidate
            return candidate
        if previous_good is not None:
            return select_authoritative_snapshot(
                (candidate,),
                last_known_good=previous_good,
            )
        return candidate

    def _with_proven_claude_account(
        self,
        candidate: ProviderUsageSnapshot,
        books: _RefreshBooks,
    ) -> ProviderUsageSnapshot:
        """Give a failed default-instance Claude answer its account name.

        A collector that timed out or raised, or one that could not read
        ``~/.claude.json``, answers without an account discriminator, and a
        Claude reading is only kept for the account it was read for. So the
        last good reading was dropped and the owner saw a bare error after a
        slow wake from sleep. Here the failure takes the account the config
        names now, or, when the config cannot be read, the one the last good
        reading carried; a different account still keeps nothing.
        """
        if (
            candidate.provider_id != "claude"
            or candidate.source_instance_id != "default"
            or candidate.account_discriminator is not None
            or candidate.state is ProviderSourceState.READY
            or candidate.reason_code == USAGE_OFF_REASON
        ):
            return candidate
        stored = [
            value
            for key, value in books.last_known_good.items()
            if key[:2] == candidate.identity
            and value.account_discriminator is not None
        ]
        if len(stored) != 1:
            return candidate
        try:
            from .claude_quota import account_facts_from_claude_config

            _plan, current = account_facts_from_claude_config(self._home)
        except Exception:
            current = None
        discriminator = stored[0].account_discriminator
        if current is None:
            # An unreadable account file proves nothing, but a collector that
            # never answered said nothing about the account either.
            if candidate.reason_code not in _UNANSWERED_REASONS:
                return candidate
        elif current != discriminator:
            return candidate
        return replace(candidate, account_discriminator=discriminator)

    def _decide_incidents(
        self,
        books: _RefreshBooks,
        observed_at: float,
        *,
        collection: _CollectionRound | None = None,
    ) -> None:
        """Look up each refreshed provider's status-page incident once.

        With a ``collection`` still running, only providers whose every
        instance has answered are looked up (an incident is a fact about a
        provider, and "found" depends on all of its instances); without one,
        every provider not decided yet is, in name order.
        """
        for provider_id in sorted(books.refreshed_provider_ids):
            if provider_id in books.incident_decisions:
                continue
            if collection is not None and not collection.settled_all(provider_id):
                continue
            if provider_id not in books.found_provider_ids:
                # No lookup, but the provider still takes part below so its
                # collector's own note stands as it always did.
                books.incident_decisions[provider_id] = None
                continue
            try:
                books.incident_decisions[provider_id] = self._incident_lookup(
                    provider_id, observed_at
                )
            except Exception:
                books.incident_decisions[provider_id] = None

    @staticmethod
    def _with_incident_decisions(
        snapshots: list[ProviderUsageSnapshot],
        books: _RefreshBooks,
    ) -> list[ProviderUsageSnapshot]:
        return [
            replace(
                snapshot,
                # The status feed's outage wins; a collector's own note
                # (OpenCode logging a limit error) stands when it is quiet.
                incident=(
                    books.incident_decisions[snapshot.provider_id]
                    or books.collector_incidents.get(snapshot.identity)
                ),
            )
            if snapshot.provider_id in books.incident_decisions
            else snapshot
            for snapshot in snapshots
        ]

    def _publish_partial(
        self,
        snapshots: tuple[ProviderUsageSnapshot, ...],
        books: _RefreshBooks,
        *,
        generation: int | None,
        settings_revision: int,
    ) -> None:
        """Show the providers that have answered while others are still asked.

        Revision-fenced like the final publication, so an older worker or an
        edited setting publishes nothing. It stays `refreshing`, keeps the
        schedule it had, is never written to disk (the file only ever holds a
        finished refresh), records no receipt, and hands the same pending
        callbacks the state without retiring them: they are retired by the
        final publication. The books go with it so the gates and last good
        readings always match the state on show.
        """
        with self._lock:
            if (
                self._closed
                or (generation is not None and generation != self._refresh_generation)
                or settings_revision != self._settings_revision
            ):
                return
            state = ProviderUsageState(
                snapshots=snapshots,
                refreshed_at=self._state.refreshed_at,
                next_refresh_at=self._state.next_refresh_at,
                refreshing=True,
            )
            if state == self._state:
                return
            self._state = state
            self._last_known_good = dict(books.last_known_good)
            self._failure_gates = dict(books.failure_gates)
            if generation is None:
                return
            callbacks = tuple(
                callback
                for callback_generation, callback in self._callbacks
                if callback_generation == generation
            )
            for callback in callbacks:
                try:
                    callback(state)
                except Exception:
                    continue

    def _with_extra_snapshots(
        self,
        ordered: tuple[ProviderUsageSnapshot, ...],
        previous_state: ProviderUsageState,
        *,
        observed_at: float,
        force: bool,
        wanted: bool,
    ) -> tuple[ProviderUsageSnapshot, ...]:
        """The extra source's snapshots after the configured ones; a refresh
        scoped elsewhere keeps the last ones. A configured identity always
        wins over an extra one."""
        taken = {snapshot.identity for snapshot in ordered}
        if wanted:
            try:
                extra = tuple(self._extra_source(observed_at, force=force))
            except Exception:
                extra = ()
        else:
            extra = tuple(
                snapshot
                for snapshot in previous_state.snapshots
                if snapshot.source_instance_id.startswith("cliproxy")
            )
        before = {self._continuity_key(item): item for item in previous_state.snapshots}
        kept: list[ProviderUsageSnapshot] = []
        for snapshot in extra:
            if type(snapshot) is not ProviderUsageSnapshot or snapshot.identity in taken:
                continue
            taken.add(snapshot.identity)
            previous = before.get(self._continuity_key(snapshot))
            kept.append(without_codex_placeholder(snapshot, previous))
        return (*ordered, *kept)

    def refresh_now(
        self,
        *,
        providers: tuple[ProviderRefreshScope, ...] | None = None,
        force: bool = False,
    ) -> ProviderUsageState:
        # `force` used to be deleted here, which meant a user-initiated
        # reconnect could not push through a failure gate. Now it can.
        with self._lock:
            if self._closed:
                self._record_receipt(
                    RefreshPublicationOutcome.REFUSED,
                    self._settings_revision,
                )
                return self._state
            self._refresh_generation += 1
            generation = self._refresh_generation
            self._callbacks = [
                (generation, callback)
                for _old_generation, callback in self._callbacks
            ]
        state, _outcome = self._run_refresh(
            providers=providers,
            force=force,
            generation=generation,
        )
        if _outcome is RefreshPublicationOutcome.ACCEPTED:
            with self._lock:
                self._start_callback_delivery_locked(generation, state)
        return state

    def _start_callback_delivery_locked(
        self,
        generation: int,
        state: ProviderUsageState,
    ) -> None:
        if not any(
            callback_generation == generation
            for callback_generation, _callback in self._callbacks
        ):
            return
        threading.Thread(
            target=self._deliver_callbacks,
            args=(generation, state),
            name=f"JRBarProviderUsageCallback-{generation}",
            daemon=True,
        ).start()

    def _deliver_callbacks(
        self,
        generation: int,
        state: ProviderUsageState,
    ) -> None:
        with self._lock:
            if self._closed or generation != self._refresh_generation:
                return
            callbacks = tuple(
                callback
                for callback_generation, callback in self._callbacks
                if callback_generation == generation
            )
            self._callbacks = [
                item for item in self._callbacks if item[0] != generation
            ]
        for callback in callbacks:
            with self._lock:
                if self._closed or generation != self._refresh_generation:
                    return
                try:
                    callback(state)
                except Exception:
                    continue

    def _start_worker_locked(
        self,
        *,
        generation: int,
        providers: tuple[ProviderRefreshScope, ...] | None,
        force: bool,
    ) -> None:
        worker = threading.Thread(
            target=self._worker_main,
            kwargs={
                "generation": generation,
                "providers": providers,
                "force": force,
            },
            name=f"JRBarProviderUsage-{generation}",
            daemon=True,
        )
        self._worker = worker
        self._workers.add(worker)
        try:
            worker.start()
        except Exception:
            self._workers.discard(worker)
            if self._worker is worker:
                self._worker = None
            raise

    def _retire_worker_locked(self, worker: threading.Thread) -> None:
        """Retire ``worker`` and start only the newest queued replacement."""
        self._workers.discard(worker)
        if self._worker is worker:
            self._worker = None
        pending = self._pending_refresh
        self._pending_refresh = None
        if self._closed or pending is None:
            return
        generation, providers, force = pending
        if generation != self._refresh_generation:
            return
        self._start_worker_locked(
            generation=generation,
            providers=providers,
            force=force,
        )

    def request(
        self,
        *,
        callback: Callable[[ProviderUsageState], None],
        providers: tuple[ProviderRefreshScope, ...] | None = None,
        force: bool = False,
    ) -> ProviderUsageState:
        if not callable(callback):
            raise TypeError("callback must be callable")
        with self._lock:
            if self._closed:
                self._record_receipt(
                    RefreshPublicationOutcome.REFUSED,
                    self._settings_revision,
                )
                return self._state
            self._scheduled_callback = callback
            now = float(self._clock())
            if (not force and not self._state.refreshing
                    and self._state.refreshed_at is not None
                    and self._state.next_refresh_at is None
                    and self._settings_snapshot is not None
                    and not self._has_collection_demand(project_collection_settings(self._settings_snapshot))):
                self._cancel_due_locked()
                return self._state
            if (
                not force
                and self._state.next_refresh_at is not None
                and now < self._state.next_refresh_at
            ):
                changed = self._changed_auth_providers_locked()
                changed = tuple(identity for identity in changed
                                if providers is None or identity in providers or identity[0] in providers)
                if not changed:
                    self._schedule_due_locked()
                    return self._state
                # A renewed sign-in bypasses cadence only for its own source.
                providers = changed
            elif not force and providers is None:
                providers = self._due_providers_locked(now)
            self._cancel_due_locked()
            active = any(worker.is_alive() for worker in self._workers)
            if active and not force:
                self._callbacks.append((self._refresh_generation, callback))
                return self._state
            self._refresh_generation += 1
            generation = self._refresh_generation
            # A forced request replaces every undelivered request. Move
            # their callbacks to the new generation so nobody observes the
            # obsolete result that happened to start first.
            self._callbacks = [
                (generation, pending_callback)
                for _old_generation, pending_callback in self._callbacks
            ]
            self._callbacks.append((generation, callback))
            self._state = replace(self._state, refreshing=True)
            if active:
                # The in-flight collector cannot be interrupted safely. Keep
                # exactly one replace-latest request for when it retires.
                self._pending_refresh = (generation, providers, True)
                return self._state
            self._start_worker_locked(
                generation=generation,
                providers=providers,
                force=force,
            )
            return self._state

    def _worker_main(
        self,
        *,
        generation: int,
        providers: tuple[ProviderRefreshScope, ...] | None,
        force: bool = False,
    ) -> None:
        while True:
            try:
                state, outcome = self._run_refresh(
                    providers=providers,
                    force=force,
                    generation=generation,
                    publish_partials=True,
                )
            except Exception:
                with self._lock:
                    if generation == self._refresh_generation:
                        self._callbacks = [
                            item for item in self._callbacks if item[0] != generation
                        ]
                        if self._pending_refresh is None:
                            self._state = replace(self._state, refreshing=False)
                    self._retire_worker_locked(threading.current_thread())
                return
            with self._lock:
                if self._closed or generation != self._refresh_generation:
                    self._retire_worker_locked(threading.current_thread())
                    return
                if outcome is RefreshPublicationOutcome.SUPERSEDED:
                    # The settings revision changed during collection. This
                    # generation remains current, so repeat it with the new
                    # settings. A newer refresh generation takes the branch
                    # above and retires this worker instead.
                    force = True
                    continue
                callbacks = tuple(
                    callback
                    for callback_generation, callback in self._callbacks
                    if callback_generation == generation
                )
                self._callbacks = [
                    item for item in self._callbacks if item[0] != generation
                ]
                publication_revision = self._last_publication_revision
                # Retire the worker UNDER THE LOCK, in the same critical
                # section as the final rerun check. The exit used to
                # happen while `is_alive()` was still true, so a forced
                # request landing during callback delivery piggybacked
                # on a thread that would never look at its flags again:
                # the click was swallowed and the leaked flags fired a
                # spurious forced run up to five minutes later.
                self._workers.discard(threading.current_thread())
                if self._worker is threading.current_thread():
                    self._worker = None
                self._schedule_due_locked()
            superseded_callbacks = False
            for index, callback in enumerate(callbacks):
                # Keep the revision check and callback invocation in one
                # critical section. A settings update from another thread
                # therefore either precedes this callback and suppresses it,
                # or waits until the callback has begun and is ordered after
                # the publication it observes.
                with self._lock:
                    if (
                        self._closed
                        or generation != self._refresh_generation
                    ):
                        return
                    if publication_revision != self._settings_revision:
                        self._callbacks = [
                            (generation, pending_callback)
                            for pending_callback in callbacks[index:]
                        ] + self._callbacks
                        self._worker = threading.current_thread()
                        self._workers.add(threading.current_thread())
                        superseded_callbacks = True
                        break
                    try:
                        callback(state)
                    except Exception:
                        continue
            if superseded_callbacks:
                force = True
                continue
            break

    def close(self) -> None:
        with self._lock:
            self._closed = True
            self._cancel_due_locked()
            self._refresh_generation += 1
            self._callbacks.clear()
            self._pending_refresh = None
            workers = tuple(self._workers)
        deadline = time.monotonic() + 1.0
        for worker in workers:
            if worker is threading.current_thread():
                continue
            worker.join(timeout=max(0.0, deadline - time.monotonic()))


__all__ = [
    "ProviderRefreshScope",
    "ProviderUsageApply",
    "ProviderUsageService",
    "ProviderUsageState",
    "RefreshPublicationOutcome",
    "RefreshPublicationReceipt",
    "status_feed_incident_lookup",
]
