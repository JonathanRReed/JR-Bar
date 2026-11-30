"""EventKit Reminders access for the "glow when a reminder comes due"
signal -- calendar_watch's sibling, with one structural difference:
EventKit fetches reminders ASYNCHRONOUSLY (fetchRemindersMatchingPredicate_
completion_), so ``fetch_due`` takes a completion callback invoked on an
arbitrary EventKit queue; callers dispatch back to the main thread.

Same failure contract as calendar_watch: anything that can't work right
now raises (or quietly skips, on the async path) -- never an app error.
The bundle already ships NSRemindersFullAccessUsageDescription, so the
permission prompt is presentable without another re-sign.
"""

from __future__ import annotations

from math import isfinite

AUTH_AUTHORIZED = "authorized"
AUTH_DENIED = "denied"
AUTH_NOT_DETERMINED = "not_determined"


class RemindersUnavailableError(RuntimeError):
    """EventKit reminders can't be used right now; treat as no signal."""


_store = None
_reminder_window = None


def _eventkit():
    try:
        from . import native_eventkit as EventKit

        return EventKit
    except Exception as exc:  # pragma: no cover - environment-specific
        raise RemindersUnavailableError(str(exc)) from exc


def _shared_store():
    global _store
    eventkit = _eventkit()
    if _store is None:
        _store = eventkit.EKEventStore.alloc().init()
    return _store


def authorization_status() -> str:
    eventkit = _eventkit()
    try:
        status = int(
            eventkit.EKEventStore.authorizationStatusForEntityType_(
                eventkit.EKEntityTypeReminder
            )
        )
    except Exception as exc:
        raise RemindersUnavailableError(str(exc)) from exc
    if status == 3:
        return AUTH_AUTHORIZED
    if status == 0:
        return AUTH_NOT_DETERMINED
    return AUTH_DENIED


def request_access(completion) -> None:
    """Presents the system Reminders prompt; ``completion(granted)`` is
    called on an arbitrary queue."""
    eventkit = _eventkit()
    store = _shared_store()

    def _handler(granted, _error):
        try:
            completion(bool(granted))
        except Exception:
            pass

    if hasattr(store, "requestFullAccessToRemindersWithCompletion_"):
        store.requestFullAccessToRemindersWithCompletion_(_handler)
    else:  # pragma: no cover - pre-macOS 14 fallback
        store.requestAccessToEntityType_completion_(
            eventkit.EKEntityTypeReminder, _handler
        )


# --- the app's reading --------------------------------------------------------
#
# calendar_watch's sibling rule: the app already reads Reminders for the
# shelf, so while it keeps reporting the due reminders (``presence``'s
# ``reminders_due``), the glow uses that list and never asks EventKit here.

APP_FACTS_TTL_SECONDS = 180.0
MAX_APP_REMINDERS = 32
MAX_APP_REMINDER_ID_LENGTH = 256

_app_due: tuple[float, tuple[str, ...]] | None = None


def adopt_app_reminders(identifiers: object, *, now: float) -> None:
    """Record the identifiers of the reminders due now, as the app read
    them. ``ValueError`` for anything but a short list of short ids."""
    global _app_due
    try:
        now = float(now)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError("reminders report time must be finite") from exc
    if not isfinite(now):
        raise ValueError("reminders report time must be finite")
    if isinstance(identifiers, (str, bytes)) or not isinstance(identifiers, (list, tuple)):
        raise ValueError("reminders_due must be a list of reminder ids")
    if len(identifiers) > MAX_APP_REMINDERS:
        raise ValueError("reminders_due lists too many reminders")
    cleaned: list[str] = []
    for item in identifiers:
        if type(item) is not str or not item.strip() or len(item) > MAX_APP_REMINDER_ID_LENGTH:
            raise ValueError("reminders_due must be a list of reminder ids")
        cleaned.append(item.strip())
    _app_due = (now, tuple(dict.fromkeys(cleaned)))


def forget_app_reminders() -> None:
    global _app_due
    _app_due = None


def app_due_reminders(*, now: float):
    """``[(identifier, "Reminder")]`` from the app's recent report, or
    ``...`` (Ellipsis) when EventKit must be asked instead. Titles never
    cross the socket; the glow only needs to tell reminders apart."""
    facts = _app_due
    if facts is None or not 0.0 <= now - facts[0] < APP_FACTS_TTL_SECONDS:
        return ...
    return [(identifier, "Reminder") for identifier in facts[1]]


def fetch_due(lookback_seconds: float, completion, *, _prefetch: bool = True) -> None:
    """Async: ``completion(items)`` where items is a list of
    (calendar_item_identifier, title) for INCOMPLETE reminders whose due
    date fell inside [now - lookback, now]. Called on an EventKit queue;
    on any setup failure this raises synchronously instead. A failed
    fetch or revoked access leaves the caller's timeout to mark the read
    unavailable. The app's recent report wins, including when it arrives
    while an EventKit fetch is pending."""
    import time

    global _reminder_window
    try:
        lookback = max(0.0, float(lookback_seconds))
        if not isfinite(float(lookback_seconds)):
            raise ValueError("reminder lookback must be finite")
    except (TypeError, ValueError, OverflowError) as exc:
        raise RemindersUnavailableError("invalid reminder lookback") from exc
    reported = app_due_reminders(now=time.time())
    if reported is not ...:
        try:
            completion(reported)
        except Exception:
            pass
        return
    if authorization_status() != AUTH_AUTHORIZED:
        raise RemindersUnavailableError("reminders access not granted")

    from .native_eventkit import MAX_WINDOW_FACTS, RECOVERY_SECONDS, ObservationWindow, change_revision
    from .native_eventkit import Date as NSDate

    revision = change_revision() if _prefetch else None
    now = time.time()
    saved = _reminder_window
    if revision is not None and saved is not None and saved.covers(revision, now, now - lookback, now):
        reported = app_due_reminders(now=now)
        _deliver_due(completion, _due_in_window(saved.facts, now, lookback) if reported is ... else reported)
        return
    query_end = now + RECOVERY_SECONDS if revision is not None else now

    def _handler(reminders):
        global _reminder_window
        reported = app_due_reminders(now=time.time())
        if reported is not ...:
            _deliver_due(completion, reported)
            return
        try:
            if reminders is None or authorization_status() != AUTH_AUTHORIZED:
                return
        except RemindersUnavailableError:
            return
        facts = []
        for reminder in reminders or []:
            try:
                if reminder.isCompleted():
                    continue
                identifier = str(reminder.calendarItemIdentifier() or "")
                title = str(reminder.title() or "Reminder")
            except Exception:
                continue
            if not identifier:
                continue
            if revision is None:
                facts.append((identifier, title, now))
                continue
            try:
                due = reminder.due_epoch()
                known = due is not None and isfinite(due)
            except Exception:
                known = False
            if not known:
                # EventKit's own narrow predicate remains authoritative
                # for records whose floating or calendar-specific date
                # cannot be converted into an epoch.
                try:
                    fetch_due(lookback, completion, _prefetch=False)
                except RemindersUnavailableError:
                    pass
                return
            facts.append((identifier, title, due))
        if revision is not None and len(facts) <= MAX_WINDOW_FACTS and revision == change_revision():
            _reminder_window = ObservationWindow(revision, now, now - lookback, query_end, tuple(facts))
        _deliver_due(completion, _due_in_window(facts, now, lookback))

    try:
        store = _shared_store()
        end = NSDate.dateWithTimeIntervalSince1970_(query_end)
        start = NSDate.dateWithTimeIntervalSince1970_(now - lookback)
        predicate = store.predicateForIncompleteRemindersWithDueDateStarting_ending_calendars_(
            start, end, None
        )
        store.fetchRemindersMatchingPredicate_completion_(predicate, _handler)
    except Exception as exc:
        raise RemindersUnavailableError(str(exc)) from exc


def _due_in_window(facts, now, lookback):
    items = {}
    for identity, title, due in facts:
        if now - lookback <= due <= now:
            items.setdefault(identity, title)
    return list(items.items())


def _deliver_due(completion, items):
    try:
        completion(items)
    except Exception:
        pass
