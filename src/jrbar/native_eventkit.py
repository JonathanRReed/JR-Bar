"""The calendar and reminder fallback reads through EventKit's native ABI."""
import ctypes as c
import itertools
import os
import time
from dataclasses import dataclass, field
from functools import lru_cache

from .native_apple_http import _call, _class, _text
from .native_blocks import completion, discard
from .native_process_info import _Object

EKEntityTypeEvent = 0
EKEntityTypeReminder = 1
RECOVERY_SECONDS = 900.0
MAX_WINDOW_FACTS = 2048
_revisions = itertools.count(1)
_watch = None


def change_revision():
    return _watch.revision if _watch is not None else None


def timezone_key(now):
    local = time.localtime(now)
    return local.tm_zone, local.tm_gmtoff


@dataclass(frozen=True, slots=True)
class ObservationWindow:
    revision: int
    sampled_at: float
    start: float
    end: float
    facts: tuple
    zone: tuple = field(init=False)

    def __post_init__(self):
        object.__setattr__(self, "zone", timezone_key(self.sampled_at))

    def covers(self, revision, now, start, end):
        return (self.revision == revision and 0 <= now - self.sampled_at < RECOVERY_SECONDS
                and self.start <= start and end <= self.end
                and self.zone == timezone_key(now))


@lru_cache(maxsize=1)
def _framework():
    return c.CDLL("/System/Library/Frameworks/EventKit.framework/EventKit")


class StoreChangeWatch:
    def __init__(self, changed):
        global _watch
        pointer = c.c_void_p
        self.name = pointer.in_dll(_framework(), "EKEventStoreChangedNotification").value
        self.center = _call(_class("NSNotificationCenter"), "defaultCenter", object_result=True)
        self.revision = next(_revisions)
        self.token = None

        def deliver(_):
            if self.token is not None:
                self.revision = next(_revisions)
                changed()

        self.block = completion(deliver, (pointer,), b"v@?@", repeating=True)
        try:
            self.token = _call(self.center.pointer, "addObserverForName:object:queue:usingBlock:",
                               arguments=(pointer,) * 4,
                               values=(self.name, None, None, c.byref(self.block)), object_result=True)
            if not self.token:
                raise OSError("EventKit change observation unavailable")
        except BaseException:
            discard(self.block)
            raise
        _watch = self

    def close(self):
        global _watch
        token, self.token = self.token, None
        if _watch is self:
            _watch = None
        if token is not None:
            try:
                _call(self.center.pointer, "removeObserver:", None, (c.c_void_p,), (token.pointer,))
            finally:
                discard(self.block)


class Date(_Object):
    @classmethod
    def date(cls):
        result = _call(_class("NSDate"), "date", object_result=True)
        return cls._take(result)

    @classmethod
    def dateWithTimeIntervalSince1970_(cls, seconds):
        result = _call(_class("NSDate"), "dateWithTimeIntervalSince1970:", arguments=(c.c_double,), values=(float(seconds),), object_result=True)
        return cls._take(result)

    @classmethod
    def _take(cls, result):
        pointer, result.pointer = result.pointer, None
        return cls(pointer)

    def timeIntervalSince1970(self):
        return float(_call(self.pointer, "timeIntervalSince1970", c.c_double))


def _rows(array, cls):
    count = int(_call(array, "count", c.c_ulong)) if array else 0
    result = []
    for index in range(count):
        row = _call(array, "objectAtIndex:", arguments=(c.c_ulong,), values=(index,), object_result=True)
        pointer, row.pointer = row.pointer, None
        result.append(cls(pointer))
    return result


class CalendarEvent(_Object):
    def isAllDay(self):
        return bool(_call(self.pointer, "isAllDay", c.c_bool))

    def startDate(self):
        result = _call(self.pointer, "startDate", object_result=True)
        return Date._take(result) if result else None

    def endDate(self):
        result = _call(self.pointer, "endDate", object_result=True)
        return Date._take(result) if result else None

    def title(self):
        result = _call(self.pointer, "title", object_result=True)
        return _text(result.pointer) if result else None


class Reminder(_Object):
    def isCompleted(self):
        return bool(_call(self.pointer, "isCompleted", c.c_bool))

    def _text(self, selector):
        result = _call(self.pointer, selector, object_result=True)
        return _text(result.pointer) if result else None

    def calendarItemIdentifier(self):
        return self._text("calendarItemIdentifier")

    def title(self):
        return self._text("title")

    def due_epoch(self):
        components = _call(self.pointer, "dueDateComponents", object_result=True)
        if not components:
            return None
        calendar = _call(components.pointer, "calendar", object_result=True)
        if not calendar:
            calendar = _call(_class("NSCalendar"), "currentCalendar", object_result=True)
        result = _call(calendar.pointer, "dateFromComponents:", arguments=(c.c_void_p,),
                       values=(components.pointer,), object_result=True)
        return Date._take(result).timeIntervalSince1970() if result else None


class EKEventStore(_Object):
    @classmethod
    def alloc(cls):
        _framework()
        return cls(_call(_class("EKEventStore"), "new"))

    def init(self):
        return self

    @classmethod
    def authorizationStatusForEntityType_(cls, entity):
        if os.environ.get("JRBAR_TESTING") == "1" or "PYTEST_CURRENT_TEST" in os.environ:
            return 0
        _framework()
        return int(_call(_class("EKEventStore"), "authorizationStatusForEntityType:", c.c_long, (c.c_long,), (entity,)))

    def _request_access(self, selector, callback):
        if os.environ.get("JRBAR_TESTING") == "1" or "PYTEST_CURRENT_TEST" in os.environ:
            raise RuntimeError("tests cannot request calendar access")
        block = completion(lambda granted, error: callback(bool(granted), error), (c.c_bool, c.c_void_p), b"v@?B@")
        try:
            _call(self.pointer, selector, None, (c.c_void_p,), (c.byref(block),))
        except BaseException:
            discard(block)
            raise

    def requestFullAccessToEventsWithCompletion_(self, callback):
        self._request_access("requestFullAccessToEventsWithCompletion:", callback)

    def requestFullAccessToRemindersWithCompletion_(self, callback):
        self._request_access("requestFullAccessToRemindersWithCompletion:", callback)

    def predicateForEventsWithStartDate_endDate_calendars_(self, start, end, calendars):
        return _call(self.pointer, "predicateForEventsWithStartDate:endDate:calendars:",
            arguments=(c.c_void_p,) * 3, values=(start.pointer, end.pointer, None), object_result=True)

    def eventsMatchingPredicate_(self, predicate):
        result = _call(self.pointer, "eventsMatchingPredicate:", arguments=(c.c_void_p,), values=(predicate.pointer,), object_result=True)
        return _rows(result.pointer, CalendarEvent) if result else []

    def predicateForIncompleteRemindersWithDueDateStarting_ending_calendars_(self, start, end, calendars):
        return _call(self.pointer, "predicateForIncompleteRemindersWithDueDateStarting:ending:calendars:",
            arguments=(c.c_void_p,) * 3, values=(start.pointer, end.pointer, None), object_result=True)

    def fetchRemindersMatchingPredicate_completion_(self, predicate, callback):
        block = completion(lambda rows: callback(_rows(rows, Reminder)), (c.c_void_p,), b"v@?@")
        try:
            return _call(self.pointer, "fetchRemindersMatchingPredicate:completion:", arguments=(c.c_void_p, c.c_void_p),
                values=(predicate.pointer, c.byref(block)), object_result=True)
        except BaseException:
            discard(block)
            raise
