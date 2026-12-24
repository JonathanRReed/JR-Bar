"""Quiet that ends with a macOS Focus: the one rule, and its latest end.

The Focus turning on is noted, and turning off after that ends the quiet. It
gets twelve hours to start and twelve to finish, so a Focus that never comes
or never goes cannot keep JR-Bar silent. When a reading leaves doubt, quiet
ends: a missed ask is worse than a light.
"""

from __future__ import annotations

from dataclasses import replace

from .dnd_policy import DndMode, DndOverride

FOCUS_HOLD_SECONDS = 12 * 60 * 60
#: How long the Focus may stay unreadable before quiet gives up on it.
FOCUS_UNREADABLE_SECONDS = 120.0


def start_focus_hold(mode: DndMode, focus: str, name: str | None, *, now: float) -> DndOverride:
    return DndOverride(mode, False, now, now + FOCUS_HOLD_SECONDS, focus, name)


def advance_focus_hold(hold: DndOverride, focus_on: bool, *, now: float) -> DndOverride | None:
    """The hold after one reading: itself, itself with the Focus started, or
    None once the Focus has been on and is off."""
    if focus_on and not hold.focus_started:
        return replace(hold, focus_started=True, until_epoch=now + FOCUS_HOLD_SECONDS)
    if hold.focus_started and not focus_on:
        return None
    return hold


__all__ = ["FOCUS_HOLD_SECONDS", "FOCUS_UNREADABLE_SECONDS", "advance_focus_hold", "start_focus_hold"]
