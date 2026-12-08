"""Count disk bytes and transactions for a synthetic hour of quota history.

Run on macOS with the checkout's src on PYTHONPATH. All writes stay in a
temporary folder. The byte count is the macOS process counter.
"""

import argparse
import json
import os
import sqlite3
import tempfile
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from measure_idle import _rusage

from jrbar.percent_history_store import read_rows
from jrbar.provider_feature_settings import (
    ProviderInstanceRetentionPolicy,
    ProviderInstanceRetentionProjection,
)
from jrbar.usage_percent_history import append_percent_observations

NOW = 1790000000.0


def row(index):
    return dict(
        provider_id="fixture",
        source_instance_id="default",
        lane_id="weekly",
        remaining_percent=float(index % 100),
        observed_at_epoch=NOW + index * 15,
    )


def measure(batch=1):
    retention = ProviderInstanceRetentionProjection(
        (ProviderInstanceRetentionPolicy("fixture", "default", 30),)
    )
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory).resolve() / "usage-percent-history.sqlite3"
        append_percent_observations(
            path, [row(i) for i in range(-2400, 0)],
            retention_projection=retention, now_epoch=NOW,
        )
        initial = path.stat().st_size
        commits = 0
        connect = sqlite3.connect

        def trace(statement):
            nonlocal commits
            commits += statement == "COMMIT"

        def observed(*args, **kwargs):
            connection = connect(*args, **kwargs)
            connection.set_trace_callback(trace)
            return connection

        with patch("sqlite3.connect", observed):
            before = _rusage(os.getpid()).ri_diskio_byteswritten
            for index in range(0, 240, batch):
                end = min(index + batch, 240)
                assert append_percent_observations(
                    path, [row(i) for i in range(index, end)], retention_projection=retention,
                    now_epoch=NOW + (end - 1) * 15,
                ) == end - index
            written = _rusage(os.getpid()).ri_diskio_byteswritten - before
        rows = read_rows(path)
        expected = [("fixture", "default", "weekly", float(i % 100), NOW + i * 15)
                    for i in range(-2400, 240)]
        assert rows == expected
        with closing(connect(path.as_uri() + "?mode=ro", uri=True)) as connection:
            assert connection.execute("PRAGMA quick_check").fetchone() == ("ok",)
        return dict(initial_bytes=initial, bytes_per_synthetic_hour=written,
                    transactions=commits, rows=len(rows), failures=0)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--batch", type=int, choices=(1, 2, 4, 8, 16), default=1)
    arguments = parser.parse_args()
    print(json.dumps([measure(arguments.batch) for _ in range(5)], indent=2))
