"""Quota readings for tests that need a real recent pace behind a forecast."""

from __future__ import annotations

from jrbar.core_usage_samples import UsageSampleBuffer


def burned(*snapshots, at: float, rate: float = 40.0) -> UsageSampleBuffer:
    """An hour of readings climbing ``rate`` percent an hour to each lane's level at ``at``."""
    buffer = UsageSampleBuffer()
    for snapshot in snapshots:
        for lane in snapshot.lanes:
            for minutes in range(60, -1, -5):
                buffer.record(
                    snapshot.provider_id, lane.lane_id, 100.0 - lane.remaining_percent - rate * minutes / 60.0,
                    at=at - minutes * 60.0, instance=snapshot.source_instance_id,
                    account_discriminator=snapshot.account_discriminator,
                )
    return buffer
