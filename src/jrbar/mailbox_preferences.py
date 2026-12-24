from __future__ import annotations

from dataclasses import dataclass
from enum import Enum

from .provider_facts import WorkKey


class MailboxPreferenceMode(str, Enum):
    DEFAULT = "default"
    WATCHED = "watched"
    PINNED = "pinned"


class MailboxSnoozeScope(str, Enum):
    """What a preference's snooze quiets.

    ``FAMILY`` (the mailbox's own snooze) sits on the family's root key and
    quiets every session in the family. ``RUN`` ("Quiet this run") sits on
    one row's exact key -- a main session or one of its workers -- and
    quiets that run alone; the family's shelf and its other runs keep their
    voice.
    """

    FAMILY = "family"
    RUN = "run"


@dataclass(frozen=True, slots=True)
class MailboxPreference:
    work_key: WorkKey
    mode: MailboxPreferenceMode = MailboxPreferenceMode.DEFAULT
    pin_order: int | None = None
    snoozed_at: float | None = None
    snoozed_until: float | None = None
    last_visited_at: float | None = None
    snooze_scope: MailboxSnoozeScope = MailboxSnoozeScope.FAMILY


@dataclass(frozen=True, slots=True)
class LegacyMailboxPreference:
    agent_id: str
    mode: MailboxPreferenceMode = MailboxPreferenceMode.DEFAULT
    pin_order: int | None = None
    snoozed_at: float | None = None
    snoozed_until: float | None = None
    last_visited_at: float | None = None
