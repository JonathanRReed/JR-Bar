from dataclasses import dataclass

from jrbar.core_state import CoreDomain, CoreStateStore, stable_digest


@dataclass(frozen=True)
class Fact:
    identity: str
    value: int


def test_stable_digest_is_order_independent_for_mappings__and_2_more() -> None:
    # --- scenario: stable_digest_is_order_independent_for_mappings
    assert stable_digest({"b": 2, "a": 1}) == stable_digest({"a": 1, "b": 2})

    # --- scenario: store_reports_only_changed_domains_and_keeps_generation_on_noop
    store = CoreStateStore()
    first = store.observe(
        {
            CoreDomain.AGENTS: (Fact("a", 1),),
            CoreDomain.BATTERY: {"percent": 50},
        }
    )
    noop = store.observe(
        {
            CoreDomain.AGENTS: (Fact("a", 1),),
            CoreDomain.BATTERY: {"percent": 50},
        }
    )
    changed = store.observe(
        {
            CoreDomain.AGENTS: (Fact("a", 2),),
            CoreDomain.BATTERY: {"percent": 50},
        }
    )

    assert first.changed_domains == {CoreDomain.AGENTS, CoreDomain.BATTERY}
    assert first.to_generation == 1
    assert noop.changed is False
    assert noop.from_generation == noop.to_generation == 1
    assert changed.changed_domains == {CoreDomain.AGENTS}
    assert changed.from_generation == 1
    assert changed.to_generation == 2

    # --- scenario: removed_domain_and_urgent_change_are_reported
    store = CoreStateStore()
    store.observe(
        {
            CoreDomain.AGENTS: (),
            CoreDomain.ATTENTION: "idle",
        },
        urgent_domains=frozenset({CoreDomain.ATTENTION}),
    )

    delta = store.observe(
        {CoreDomain.ATTENTION: "needs-you"},
        urgent_domains=frozenset({CoreDomain.ATTENTION}),
    )

    assert delta.changed_domains == {CoreDomain.AGENTS, CoreDomain.ATTENTION}
    assert delta.urgent is True



def test_long_private_text_is_hashed_not_retained() -> None:
    private = "PRIVATE-SENTINEL-" * 1000
    digest = stable_digest({"message": private})

    assert len(digest) == 64
    assert "PRIVATE" not in digest


def test_unchanged_input_revisions_skip_hashing_without_changing_admission(monkeypatch):
    from jrbar import core_state

    counted = []
    digest = core_state.stable_digest

    def count(value):
        counted.append(value)
        return digest(value)

    monkeypatch.setattr(core_state, "stable_digest", count)
    stamped, reference = CoreStateStore(), CoreStateStore()
    revisions = {CoreDomain.AGENTS: 1, CoreDomain.SETTINGS: 1}
    facts = {CoreDomain.AGENTS: ("active",), CoreDomain.SETTINGS: ("quiet",), CoreDomain.BATTERY: (80,)}
    assert stamped.observe(facts, revisions=revisions) == reference.observe(facts)

    facts[CoreDomain.BATTERY] = (40,)
    counted.clear()
    actual = stamped.observe(facts, revisions=revisions)
    assert counted == [(40,)]
    assert actual == reference.observe(facts)

    facts[CoreDomain.AGENTS] = ("complete",)
    revisions[CoreDomain.AGENTS] += 1
    assert stamped.observe(facts, revisions=revisions) == reference.observe(facts)
    assert stamped.snapshot == reference.snapshot


def test_compared_values_admit_exactly_what_hashing_admits():
    """Frozen rows, changed, changed back, rebuilt equal, dropped and restored."""
    import random
    from dataclasses import dataclass

    @dataclass(frozen=True)
    class Row:
        name: str
        stamp: float
        inner: tuple = ()

    steps = random.Random(4)
    compared, hashed = CoreStateStore(), CoreStateStore()
    immutable = frozenset({CoreDomain.OPERATOR, CoreDomain.ATTENTION})
    changes = 0
    for _ in range(400):
        # A few worlds, built again from nothing each time they return.
        world = random.Random(steps.randrange(4))
        facts = {
            domain: tuple(Row(f"row {index}", float(world.randrange(2)), (Row("child", 0.0),))
                          for index in range(world.randrange(3)))
            for domain in (CoreDomain.OPERATOR, CoreDomain.ATTENTION, CoreDomain.BATTERY)
            if world.random() < 0.8
        }
        urgent = frozenset({CoreDomain.ATTENTION}) if steps.random() < 0.5 else frozenset()
        delta = compared.observe(facts, immutable=immutable, urgent_domains=urgent)
        assert delta == hashed.observe(facts, urgent_domains=urgent)
        changes += delta.changed
    assert 100 < changes < 400
