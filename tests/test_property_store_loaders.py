"""Malformed state should never keep the daemon from starting."""

import json
import random

import pytest

from jrbar.activity_ledger_store import load_activity_ledger
from jrbar.capacity_history_store import load_capacity_history
from jrbar.clear_agents_store import load_clear_agents_state
from jrbar.collector import LiveAgentMonitor
from jrbar.effect_assignment_store import load_effect_assignments
from jrbar.effect_history_store import load_effect_history
from jrbar.mailbox_preference_store import load_mailbox_preference_document
from jrbar.operator_history_store import load_operator_history
from jrbar.operator_triage_store import load_operator_triage_with_report
from jrbar.provider_usage_event_store import load_reset_delivery_state, load_seen_reset_events
from jrbar.provider_usage_store import load_provider_usage_state
from tests.hook_sequence import HookSequence

VALUES = (None, True, 0, -1, 2, 3, 99, 1.5, 1e308, 10**400, "", "x", [], [None], {}, {"entry": 1})


def latest_health(path):
    return LiveAgentMonitor(latest_state_path=path, clock_sampler=HookSequence(path.parent).clock).restore_health


def reset_delivery(path):
    return load_reset_delivery_state(path, now=1_796_601_600.0)


STORES = (
    (load_activity_ledger, dict(version=1, entries=[], last_seen_epoch=0)),
    (load_capacity_history, dict(version=1, activity_samples=[], capacity_samples=[])),
    (load_clear_agents_state, dict(version=1, generation=0, latest_batch=None, receipts=[])),
    (load_effect_history, dict(version=1, events=[], last_seen_epoch=0)),
    (load_operator_history, dict(version=1, days=[])),
    (load_operator_triage_with_report, dict(version=1, acknowledgements=[])),
    (load_provider_usage_state, dict(schema_version=3, snapshots=[], refreshed_at=0, next_refresh_at=0)),
    (load_seen_reset_events, dict(schema_version=1, keys=[])),
    (reset_delivery, dict(version=1, deliveries=[], waiting=[])),
    (load_mailbox_preference_document, dict(version=2, preferences=[])),
    (load_effect_assignments, dict(version=1, assignments=[])),
    (latest_health, dict(version=1, statuses=[], updated_at="2026-12-06T12:00:00Z")),
)


def generated_documents(randomizer, fields):
    yield from (b"", b"null", b"[]", b"{", b"\xef\xbb\xbf{}", b"[ " * 1500, b"\xff\xfe")
    for case in range(32):
        document = dict(fields)
        for key in randomizer.sample(tuple(fields), randomizer.randint(1, len(fields))):
            document[key] = randomizer.choice(VALUES)
        encoded = json.dumps(document).encode()
        if case % 5 == 0:
            encoded = encoded[:randomizer.randrange(len(encoded))]
        if case % 7 == 0:
            encoded = encoded.replace(b": 0", b": 1e999", 1)
        yield encoded


@pytest.mark.full_suite
@pytest.mark.parametrize("seed", (1, 61))
@pytest.mark.parametrize(("load", "fields"), STORES, ids=[load.__name__ for load, _ in STORES])
def test_store_loader_returns_a_typed_result_for_malformed_documents(tmp_path, seed, load, fields):
    missing = load(tmp_path / "missing.json")
    assert missing is not None
    result_type = type(missing)
    for case, document in enumerate(generated_documents(random.Random(seed), fields)):
        path = tmp_path / f"case-{case}.json"
        path.write_bytes(document)
        path.chmod(0o600)
        try:
            result = load(path)
            assert type(result) is result_type
            if hasattr(missing, "health"):
                assert type(result.health) is type(missing.health)
        except Exception as error:
            pytest.fail(f"{load.__name__}, seed {seed}, case {case}: {error}\ndocument: {document[:300]!r}")
