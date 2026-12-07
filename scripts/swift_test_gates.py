#!/usr/bin/env python3
"""Select opted-in Swift tests and check that every environment gate has a runner."""

from __future__ import annotations

import argparse
import os
import re
import subprocess
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RENDER = frozenset({"JRBAR_RENDER_PROOF"})
PROBES = {
    "aquarium-meals": {"JRBAR_AQUARIUM_BENCHMARK"},
    "confetti-live": {"JRBAR_CONFETTI_LIVE_PROOF", "JRBAR_INTERACTIVE_TESTS"},
    "confetti-performance": {"JRBAR_PERF_PROOF"},
    "dock-layout": {"JRBAR_DOCK_LAYOUT_PROFILE"},
    "dock-latency": {"JRBAR_DOCK_LATENCY"},
    "frame-cost": {"JRBAR_FRAME_COST"},
    "history-rpc": {"JRBAR_HISTORY_RPC_PROBE"},
    "keyframe-planning": {"JRBAR_KEYFRAME_BENCHMARK"},
    "main-actor": {"JRBAR_MAIN_ACTOR_STALL"},
    "reply-decode": {"JRBAR_REPLY_DECODE_BENCHMARK"},
    "screen-bar-performance": {"JRBAR_PERF_ISOLATED"},
    "usage-activation": {"JRBAR_USAGE_ACTIVATION_PROBE"},
    "usage-render-cost": {"JRBAR_RENDER_COST_PROBE"},
}

# These tests make proofs without a gate or already group render-related cases.
EXISTING_PROOF_MATCHES = (
    "RenderProof", "NotchReleaseParityTests", "StatusBreathTrackTests/markPixels",
    "ScreenBarKeyframePerformanceTests/linkedRender",
    "FoldFarFrameRecoveryTests",
)

FLAG = r'\benvironment\s*\[\s*"([A-Z][A-Z_0-9]+)"\s*\]'
ALIAS = re.compile(
    r"(?m)^[ \t]*(?:(?:nonisolated|private|fileprivate|static)\s+)*(?:let|var) (\w+)"
    r"(?:\s*:\s*Bool)?\s*(?:=|\{)\s*"
    rf"((?:ProcessInfo\.processInfo\.{FLAG}\s*==\s*\"1\"\s*(?:&&\s*)?)+)"
)
DECLARATION = re.compile(
    r"(?m)^(?:@\w+(?:\([^\n]*\))?[ \t]+)*(?:(?:public|private|final|fileprivate) )*"
    r"(?:struct|class|extension) (\w+)"
)
ATTRIBUTE = re.compile(r"(?m)^[ \t]*(?:@\w+[ \t]+)*?@(Suite|Test)\b")
MEMBER = re.compile(r"\b(?:func|struct|class) (\w+)\b")
CONDITION = re.compile(r"\.enabled\(if:\s*(.*?)(?:,|\))", re.S)


@dataclass(frozen=True)
class Gate:
    file: Path
    selector: str
    flags: frozenset[str]


def owner_at(scopes: tuple[re.Match[str], ...], position: int, fallback: Path) -> Path | str:
    return next((scope[1] for scope in reversed(scopes) if scope.start() < position), fallback)


def gated_tests(files: list[Path]) -> list[Gate]:
    sources = {file: file.read_text() for file in files}
    scopes = {file: tuple(DECLARATION.finditer(source)) for file, source in sources.items()}
    aliases: dict[tuple[Path | str, str], frozenset[str]] = {}
    for file, source in sources.items():
        for alias in ALIAS.finditer(source):
            owner = owner_at(scopes[file], alias.start(), file)
            aliases[owner, alias[1]] = frozenset(re.findall(FLAG, alias[2]))
    gates = []
    for file, source in sources.items():
        if ".enabled(if:" not in source:
            continue
        attributes = list(ATTRIBUTE.finditer(source))
        for index, match in enumerate(attributes):
            stop = attributes[index + 1].start() if index + 1 < len(attributes) else len(source)
            member = MEMBER.search(source, match.end(), stop)
            if member is None:
                continue
            condition = CONDITION.search(source, match.end(), member.start())
            if condition is None:
                continue
            if match[1] == "Suite":
                owner = member[1]
                selector = owner
            else:
                owner = owner_at(scopes[file], match.start(), file)
                selector = f"{owner}/{member[1]}"
            expression = condition[1]
            flags = set(re.findall(FLAG, expression))
            for qualifier, variable in re.findall(r"\b(?:(\w+)\.)?(\w+)\b", expression):
                scope = owner if qualifier in ("", "Self") else qualifier
                flags.update(aliases.get((scope, variable), aliases.get((file, variable), ())))
            if not flags and expression not in {"geteuid(", "MTLCreateSystemDefaultDevice("}:
                raise SystemExit(f"{file}: unrecognized test gate for {selector}: {expression}")
            if flags:
                if isinstance(owner, Path):
                    raise SystemExit(f"{file}: could not identify the suite for {member[1]}")
                gates.append(Gate(file, selector, frozenset(flags)))
    return gates


def selection(gates: list[Gate]) -> dict[frozenset[str], set[str]]:
    selected = defaultdict(set)
    known = {RENDER, *(frozenset(flags) for flags in PROBES.values())}
    failures = []
    for gate in gates:
        if gate.flags not in known:
            failures.append(f"{gate.file}: {gate.selector} has no runner for {', '.join(sorted(gate.flags))}")
        else:
            selected[gate.flags].add(re.escape(gate.selector) + r"(?=[/(]|$)")
    if failures:
        raise SystemExit("\n".join(failures))
    return selected


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("check")
    commands.add_parser("proof-filter")
    probe = commands.add_parser("probe")
    probe.add_argument("name", choices=PROBES)
    args = parser.parse_args()
    gates = gated_tests(sorted((ROOT / "app" / "Tests").rglob("*.swift")))
    selected = selection(gates)
    if args.command == "check":
        for name, flags in PROBES.items():
            if not selected[frozenset(flags)]:
                raise SystemExit(f"Swift probe {name} selects no flagged tests.")
        print(f"{len(gates)} Swift test gates have a runner.")
    elif args.command == "proof-filter":
        print("|".join([*EXISTING_PROOF_MATCHES, *sorted(selected[RENDER])]))
    else:
        flags = frozenset(PROBES[args.name])
        selectors = selected[flags]
        if not selectors:
            raise SystemExit(f"Swift probe {args.name} selects no tests.")
        environment = {**os.environ, **dict.fromkeys(flags, "1")}
        return subprocess.run(
            ["swift", "test", "--no-parallel", "--filter", "|".join(sorted(selectors))],
            cwd=ROOT / "app", env=environment, check=False,
        ).returncode
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
