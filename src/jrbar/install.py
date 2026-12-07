from __future__ import annotations

import errno
import fcntl
import glob
import json
import os
import queue
import re
import shlex
import shutil
import stat
import subprocess
import sys
import threading
import time
import tomllib
import uuid
from bisect import bisect_right
from collections import defaultdict, deque
from collections.abc import Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from enum import Enum
from itertools import pairwise
from pathlib import Path
from typing import Any, Final

from .hook_config_receipt import digest, edit_receipt, undo_edit
from .private_io import (
    PrivateWriteTransaction,
    ensure_private_directory,
    read_private_bytes_with_identity,
    read_private_text,
    read_private_text_with_identity,
    unlink_private_file_if_unchanged,
)
from .product_identity import PRODUCT_DISPLAY_NAME
from .providers import (
    ANTIGRAVITY_CANONICAL_EVENTS,
    ANTIGRAVITY_ENVELOPE_KEY,
    ANTIGRAVITY_EVENTS,
    ANTIGRAVITY_GROUPED_EVENTS,
    ANTIGRAVITY_HOOK_NAME,
    CLAUDE_EVENTS,
    CODEX_EVENTS,
    CURSOR_EVENTS,
    DEVIN_EVENTS,
    GEMINI_EVENTS,
    GEMINI_HOOK_NAME,
    GEMINI_HOOK_TIMEOUT_MS,
    GROK_EVENTS,
    HERMES_EVENTS,
    HOOK_CLIENT_MODULES,
    HOOK_SHIM_NAME,
    KIRO_EVENTS,
    KIRO_MANAGED_DESCRIPTION,
    KIRO_NATIVE_EVENT_NAMES,
    LEGACY_ANTIGRAVITY_HOOK_NAME,
    LEGACY_OPENCLAW_HOOK_NAME,
    OPENCLAW_HOOK_NAME,
    PI_EXTENSION_MARKER,
    PI_NATIVE_EVENT_NAMES,
    PROVIDER_REGISTRY,
    _command_hook_handlers,
    _is_jrbar_hook_invocation,
    _jrbar_hook_stage,
    default_antigravity_config_path,
    default_claude_config_path,
    default_codex_config_path,
    default_cursor_config_path,
    default_devin_config_path,
    default_gemini_config_path,
    default_grok_hook_config_path,
    default_hermes_config_path,
    default_kiro_agent_config_path,
    default_log_path,
    default_openclaw_config_path,
    default_opencode_plugin_path,
    default_pi_extension_path,
    detect_log_path,
    is_legacy_log_path,
    legacy_kiro_agent_config_path,
    legacy_openclaw_hook_dir,
    legacy_opencode_plugin_is_ours,
    legacy_opencode_plugin_path,
    managed_opencode_plugin_log_path,
    openclaw_handler_source_for_arguments,
    openclaw_hook_dir,
    opencode_plugin_source_for_arguments,
)
from .state_paths import default_state_dir

MANAGED_START = "# >>> jrbar hooks >>>"
MANAGED_END = "# <<< jrbar hooks <<<"
# Header written before the rename. Existing blocks are found under either
# header and rewritten under the current one.
LEGACY_MANAGED_START = "# >>> agent-monitor hooks >>>"
LEGACY_MANAGED_END = "# <<< agent-monitor hooks <<<"
MANAGED_MARKERS = frozenset({MANAGED_START, MANAGED_END, LEGACY_MANAGED_START, LEGACY_MANAGED_END})


def _backup_pattern(name: str) -> str:
    """The glob that matches the old installer's backup names:
    ``<name>.bak.<UTC stamp>.<pid>.<thread>.<32 hex digits>``. A copy a person
    made by hand (``<name>.bak.before-experiment``) is not ours to trim."""
    return f"{glob.escape(name)}.bak.????????T??????.??????Z.*.*.{'?' * 32}"
MAX_CONFIG_BYTES = 1024 * 1024
# The decide lane (answer_decisions.py): Claude's and Codex's
# PermissionRequest hook runs the shim as ``--decide`` so an Approve or Deny
# from any JR-Bar surface is the hook's own verdict. The entry's timeout is
# longer than the shim's 50 s wait, so the agent never cancels a hook
# mid-read and throws a verdict away; every other event keeps the default.
DECIDE_HOOK_EVENTS: Final = frozenset({"PermissionRequest"})
DECIDE_HOOK_TIMEOUT_SECONDS: Final = 60
# Codex asks its hooks BEFORE it shows its approval prompt, so while the
# request is held the terminal says where the answer is expected.
CODEX_DECIDE_STATUS_MESSAGE: Final = "Waiting for an answer in JR-Bar"


@dataclass(frozen=True, slots=True)
class _ValidatedInstallLeaf:
    path: Path
    contents: bytes | None
    identity: tuple[int, int] | None
    parent_identity: tuple[int, int]


def _validate_install_parent(path: Path) -> tuple[int, int]:
    parent = Path(path).expanduser().parent
    info = parent.lstat()
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
        raise OSError(f"refusing non-directory provider parent: {parent}")
    if info.st_uid != os.getuid():
        raise OSError(f"refusing non-owner provider parent: {parent}")
    if stat.S_IMODE(info.st_mode) & 0o022:
        raise OSError(f"refusing permissive provider parent: {parent}")
    return (info.st_dev, info.st_ino)


def _prepare_install_parent(path: Path) -> tuple[int, int]:
    parent = Path(path).expanduser().parent
    try:
        return _validate_install_parent(path)
    except FileNotFoundError:
        ensure_private_directory(parent)
        return _validate_install_parent(path)


def _validate_install_leaf(
    path: Path,
    *,
    max_bytes: int,
    allow_missing: bool = True,
) -> _ValidatedInstallLeaf:
    target = Path(path).expanduser()
    parent_identity = _validate_install_parent(target)
    try:
        contents, identity = read_private_bytes_with_identity(
            target,
            tighten=False,
            max_bytes=max_bytes,
        )
    except FileNotFoundError:
        if not allow_missing:
            raise
        return _ValidatedInstallLeaf(target, None, None, parent_identity)
    info = target.lstat()
    if info.st_uid != os.getuid():
        raise OSError(f"refusing non-owner provider file: {target}")
    if stat.S_IMODE(info.st_mode) & 0o022:
        raise OSError(f"refusing permissive provider file: {target}")
    if (info.st_dev, info.st_ino) != identity:
        raise OSError(f"provider file changed during validation: {target}")
    return _ValidatedInstallLeaf(target, contents, identity, parent_identity)


def _validated_optional_config(path: Path, *, dry_run: bool) -> _ValidatedInstallLeaf:
    target = Path(path).expanduser()
    if dry_run and not target.parent.exists():
        ancestor = target.parent
        while not ancestor.exists():
            if ancestor.parent == ancestor:
                raise OSError(f"no existing provider parent for {target}")
            ancestor = ancestor.parent
        info = ancestor.lstat()
        if (
            stat.S_ISLNK(info.st_mode)
            or not stat.S_ISDIR(info.st_mode)
            or info.st_uid != os.getuid()
            or stat.S_IMODE(info.st_mode) & 0o022
        ):
            raise OSError(f"refusing unsafe provider ancestor: {ancestor}")
        return _ValidatedInstallLeaf(target, None, None, (info.st_dev, info.st_ino))
    _prepare_install_parent(target)
    return _validate_install_leaf(target, max_bytes=MAX_CONFIG_BYTES)


def _validate_install_marker(path: Path) -> _ValidatedInstallLeaf:
    target = Path(path).expanduser()
    parent_identity = _validate_install_parent(target)
    try:
        info = target.lstat()
    except FileNotFoundError:
        return _ValidatedInstallLeaf(target, None, None, parent_identity)
    if (
        stat.S_ISLNK(info.st_mode)
        or not stat.S_ISREG(info.st_mode)
        or info.st_nlink != 1
    ):
        raise OSError(f"refusing non-regular provider file: {target}")
    if info.st_uid != os.getuid():
        raise OSError(f"refusing non-owner provider file: {target}")
    if stat.S_IMODE(info.st_mode) & 0o022:
        raise OSError(f"refusing permissive provider file: {target}")
    return _ValidatedInstallLeaf(
        target,
        None,
        (info.st_dev, info.st_ino),
        parent_identity,
    )


def _decode_config(leaf: _ValidatedInstallLeaf) -> str:
    return "" if leaf.contents is None else leaf.contents.decode("utf-8")


def _strict_json_object(text: str, *, path: Path) -> dict[str, Any]:
    if not text:
        return {}

    def reject_duplicates(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for key, value in pairs:
            if key in result:
                raise ValueError(f"duplicate key in provider config: {key}")
            result[key] = value
        return result

    data = json.loads(text.removeprefix("\ufeff"), object_pairs_hook=reject_duplicates)
    if not isinstance(data, dict):
        raise ValueError(f"Expected an object at the top level of {path}")
    return data


def _json_config_text(data: dict[str, Any], leaf: _ValidatedInstallLeaf) -> str:
    original = _decode_config(leaf)
    content = original.removeprefix("\ufeff")
    if content.strip():
        from .json_config_edit import edit_json_config

        return original[:len(original) - len(content)] + edit_json_config(content, data)
    text = json.dumps(data, indent=2, ensure_ascii=False) + "\n"
    # An existing JSON escape may decode to an unpaired surrogate.
    return text.encode("utf-8", "backslashreplace").decode("utf-8")


def _strict_hooks_object(data: dict[str, Any], *, path: Path) -> dict[str, Any]:
    hooks = data.setdefault("hooks", {})
    if not isinstance(hooks, dict):
        raise ValueError(f"Expected hooks object in {path}")
    return hooks


def _fsync_provider_parent(transaction: PrivateWriteTransaction, path: Path) -> None:
    transaction.fsync_parent(path)


def _verify_provider_install(
    transaction: PrivateWriteTransaction,
    expected_writes: dict[Path, bytes],
) -> None:
    for path, expected in expected_writes.items():
        transaction.verify(path, expected, max_bytes=max(MAX_CONFIG_BYTES, len(expected)))


def _regular_config_has_no_markers(config: Path, markers: tuple[str, ...]) -> bool:
    """Check for an owned marker when a config refused a safe edit."""
    max_bytes = 4 * MAX_CONFIG_BYTES
    try:
        with open(config, "rb", opener=lambda path, flags: os.open(path, flags | os.O_NONBLOCK)) as handle:
            if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
                return False
            data = handle.read(max_bytes + 1)
    except FileNotFoundError:
        return True
    except OSError:
        return False
    if len(data) > max_bytes:
        return False
    text = data.decode("utf-8", "replace").lower()
    return not any(marker in text for marker in markers)


def _require_original_leaf(transaction: PrivateWriteTransaction, leaf: _ValidatedInstallLeaf) -> None:
    transaction.require_original(
        leaf.path, leaf.contents, max_original_bytes=MAX_CONFIG_BYTES,
        expected_identity=leaf.identity, expected_parent_identity=leaf.parent_identity,
    )


def _config_receipt_path(path: Path, *, kind: str = "hooks") -> Path:
    key = digest(os.fsencode(path.absolute()))
    return default_state_dir() / "hook-edits" / f"{key}.{kind}.json"


def _read_config_receipt(path: Path, *, kind: str = "hooks") -> tuple[_ValidatedInstallLeaf, dict] | None:
    try:
        leaf = _validate_install_leaf(_config_receipt_path(path, kind=kind), max_bytes=MAX_CONFIG_BYTES)
        if leaf.contents is not None:
            data = json.loads(leaf.contents)
            if isinstance(data, dict) and data.get("version") == 2:
                return leaf, data
    except (OSError, ValueError):
        pass
    return None


def _remember_config_edit(
    transaction: PrivateWriteTransaction, leaf: _ValidatedInstallLeaf, installed: bytes,
    managed_original: bool, *, kind: str = "hooks",
) -> None:
    original = leaf.contents
    if original is None:
        return
    previous = _read_config_receipt(leaf.path, kind=kind)
    if previous is not None:
        restored = undo_edit(original, previous[1])
        if restored is None and managed_original:
            _require_original_leaf(transaction, previous[0])
            transaction.remove(previous[0].path)
            return
        if restored is not None:
            original = restored
    elif managed_original:
        return
    edits = edit_receipt(original, installed)
    if edits is None or undo_edit(installed, edits) != original:
        return
    target = _config_receipt_path(leaf.path, kind=kind)
    _prepare_install_parent(target)
    record = _validate_install_leaf(target, max_bytes=MAX_CONFIG_BYTES)
    _require_original_leaf(transaction, record)
    transaction.write(
        target, json.dumps(edits), max_original_bytes=MAX_CONFIG_BYTES,
        expected_identity=record.identity, expected_parent_identity=record.parent_identity,
    )


def _publish_uninstall(
    leaf: _ValidatedInstallLeaf, replacement: str | bytes | None, *, receipt_kind: str = "hooks",
) -> None:
    purge_config_backups(leaf.path)
    receipt = _read_config_receipt(leaf.path, kind=receipt_kind)
    if receipt is not None:
        original = undo_edit(leaf.contents or b"", receipt[1])
        if original is not None:
            replacement = original
    with PrivateWriteTransaction() as transaction:
        _require_original_leaf(transaction, leaf)
        if replacement is None:
            transaction.remove(leaf.path, preserve_metadata=True)
        else:
            transaction.write(leaf.path, replacement, max_original_bytes=MAX_CONFIG_BYTES,
                              expected_identity=leaf.identity, expected_parent_identity=leaf.parent_identity,
                              preserve_metadata=True)
            _fsync_provider_parent(transaction, leaf.path)
        if receipt is not None:
            _require_original_leaf(transaction, receipt[0])
            transaction.remove(receipt[0].path)


def _transactional_provider_publish(
    *,
    config_leaf: _ValidatedInstallLeaf,
    target_log: Path,
    writes: dict[Path, str | bytes],
    after_publish=None,
    remember_config: bool = False,
    managed_original: bool = False,
    receipt_kind: str = "hooks",
    preserve_config_metadata: bool = True,
) -> None:
    validated: dict[Path, _ValidatedInstallLeaf] = {config_leaf.path: config_leaf}
    for path in writes:
        target = Path(path).expanduser()
        if target not in validated:
            _prepare_install_parent(target)
            validated[target] = _validate_install_leaf(target, max_bytes=MAX_CONFIG_BYTES)
    _prepare_install_parent(target_log)
    log_leaf = _validate_install_marker(target_log)
    purge_legacy_hook_state()
    purge_config_backups(config_leaf.path)
    expected_writes = {
        Path(path).expanduser(): data.encode("utf-8") if isinstance(data, str) else bytes(data)
        for path, data in writes.items()
    }
    with PrivateWriteTransaction() as transaction:
        for path, payload in expected_writes.items():
            leaf = validated[path]
            _require_original_leaf(transaction, leaf)
            transaction.write(
                path,
                payload,
                max_original_bytes=MAX_CONFIG_BYTES,
                expected_identity=leaf.identity,
                expected_parent_identity=leaf.parent_identity,
                preserve_metadata=preserve_config_metadata and path == config_leaf.path,
            )
        if after_publish is not None:
            after_publish(transaction, expected_writes)
        if remember_config and config_leaf.path in expected_writes:
            _remember_config_edit(transaction, config_leaf, expected_writes[config_leaf.path], managed_original,
                                  kind=receipt_kind)
        transaction.ensure_empty_file(
            target_log,
            expected_identity=log_leaf.identity,
            expected_parent_identity=log_leaf.parent_identity,
        )
        for path in expected_writes:
            _fsync_provider_parent(transaction, path)
        _verify_provider_install(transaction, expected_writes)


class CodexHookTrustStatus(str, Enum):
    """Whether Codex was pre-approved to RUN the hook we just wrote.

    Writing the hook into config.toml is half the install. Codex refuses
    to execute a hook whose hash it has not trusted, so without this
    handshake the user gets "Codex hooks installed." and a Codex that
    never calls JR-Bar. Every ending here used to be one empty dict:
    no Codex binary to ask, a handshake that never answered, and a
    handshake that answered without our hook in it -- all `{}`, all
    swallowed by ``if not trusted_hashes: return``.
    """

    TRUSTED = "trusted"
    #: No `codex` binary anywhere we look, so nothing could be asked.
    CLI_NOT_FOUND = "cli_not_found"
    #: The binary ran and did not come back with our hook's hash.
    NOT_CONFIRMED = "not_confirmed"
    #: A non-default config path. Trust belongs to whoever owns that file.
    NOT_ATTEMPTED = "not_attempted"


#: One fixed product sentence per non-trusted ending. Content-free: no
#: paths, no binary locations, no stderr.
CODEX_TRUST_WARNINGS: Final[dict[CodexHookTrustStatus, str]] = {
    CodexHookTrustStatus.CLI_NOT_FOUND: (
        f"The Codex CLI is not installed here, so {PRODUCT_DISPLAY_NAME} could not "
        "pre-approve its hook. Codex will ask you to trust it the first "
        "time it runs."
    ),
    CodexHookTrustStatus.NOT_CONFIRMED: (
        f"Codex did not confirm the hook, so {PRODUCT_DISPLAY_NAME} could not "
        "pre-approve it. Codex will ask you to trust it the first time "
        "it runs."
    ),
}


@dataclass(frozen=True)
class CodexHookTrust:
    """The handshake's outcome and the hashes it produced, if any."""

    status: CodexHookTrustStatus
    hashes: dict[str, str] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if type(self.status) is not CodexHookTrustStatus:
            raise ValueError("invalid codex hook trust status")
        # The pairing is enforced rather than documented: a status that can
        # disagree with its payload is the defect coming back.
        if (self.status is CodexHookTrustStatus.TRUSTED) != bool(self.hashes):
            raise ValueError("only a trusted handshake carries hashes")


#: What a person has to do after Codex's hooks change. A Codex session reads
#: its hook configuration when it starts, so one that is already running goes
#: on with the hooks it started with. JR-Bar never restarts or closes an agent
#: to pick them up; it says so and leaves that to the person.
CODEX_NEW_SESSION_NOTE = (
    "Start a new Codex session to use them. A session that is already running "
    "keeps the hooks it started with."
)


def install_note(result: InstallResult) -> str:
    """The line to show after an install that really changed something, or "".

    Nothing for a dry run (nothing was installed), for an install that
    found the hooks already in place, or for a provider that picks its
    hooks up without a new session.
    """
    # Read by attribute name: a caller may hand in any result-shaped value.
    if getattr(result, "dry_run", False) or not getattr(result, "changed", False):
        return ""
    if getattr(result, "provider", None) != "codex":
        return ""
    return CODEX_NEW_SESSION_NOTE


@dataclass(frozen=True)
class InstallResult:
    provider: str
    config_path: Path
    log_path: Path
    changed: bool
    backup_path: Path | None = None
    dry_run: bool = False
    #: Codex only. None means "this provider has no trust handshake".
    codex_trust: CodexHookTrustStatus | None = None

    @property
    def public_warning(self) -> str:
        """What is still wrong after a "successful" install, or "".

        The installer reported one bit -- ``changed`` -- and an install
        that wrote the hook but could not get it trusted set that bit to
        True. This is the difference between "installed" and "installed,
        and it will not run yet".
        """
        if self.codex_trust is None:
            return ""
        return CODEX_TRUST_WARNINGS.get(self.codex_trust, "")

    def to_dict(self) -> dict[str, Any]:
        return {
            "provider": self.provider,
            "config_path": str(self.config_path),
            "log_path": str(self.log_path),
            "changed": self.changed,
            "backup_path": str(self.backup_path) if self.backup_path else None,
            "dry_run": self.dry_run,
            "codex_trust": None if self.codex_trust is None else self.codex_trust.value,
            "warning": self.public_warning,
        }



def install_codex_hooks(
    log_path: Path | None = None,
    config_path: Path | None = None,
    dry_run: bool = False,
    python_executable: str | None = None,
    preserve_activation: bool = False,
) -> InstallResult:
    config = config_path or default_codex_config_path()
    target_log = (log_path or detect_log_path("codex")).expanduser()
    config_leaf = _validated_optional_config(config, dry_run=dry_run)
    original = _decode_config(config_leaf)
    if original:
        tomllib.loads(original)

    block = codex_hook_block(target_log, python_executable)
    without_markers = strip_managed_block(original)
    cleaned = remove_codex_hook_blocks_for_log(without_markers, target_log)
    managed_original = cleaned != original
    if is_pristine_codex_hook_install(original, block, target_log):
        new_text = original
    else:
        text = _edit_codex_hook_state(without_markers, cleaned, config)
        if not preserve_activation:
            text = ensure_codex_hooks_feature(text)
        new_text = _ensure_trailing_newline(text) + "\n" + block
        tomllib.loads(new_text)
    changed = new_text != original

    backup = None
    # A non-default config path is the one ending that is not a failure:
    # trust for a file the user pointed us at is theirs to grant. It is
    # still said out loud rather than left as the absence of a warning.
    trust_status: CodexHookTrustStatus = CodexHookTrustStatus.NOT_ATTEMPTED
    if not dry_run:
        refresh_trust = should_refresh_codex_hook_trust(config, config_path)

        def after_publish(
            transaction: PrivateWriteTransaction,
            expected_writes: dict[Path, bytes],
        ) -> None:
            nonlocal changed, trust_status
            if not refresh_trust:
                return
            trust = resolve_codex_hook_trust(config)
            trust_status = trust.status
            trusted_hashes = trust.hashes
            if not trusted_hashes:
                # Still not a raise: the hook IS written and half-working
                # beats no hook. But the caller now learns WHICH of the
                # three reasons this was, instead of an empty dict that
                # looked exactly like "nothing needed doing".
                return
            current = expected_writes.get(config, original.encode("utf-8")).decode("utf-8")
            trusted_text = update_codex_trusted_hashes(current, trusted_hashes)
            if trusted_text == current:
                return
            tomllib.loads(trusted_text)
            payload = trusted_text.encode("utf-8")
            transaction.write(
                config,
                payload,
                max_original_bytes=MAX_CONFIG_BYTES,
                expected_identity=config_leaf.identity,
                expected_parent_identity=config_leaf.parent_identity,
                preserve_metadata=True,
            )
            expected_writes[config] = payload
            changed = True

        if changed:
            backup = _transactional_provider_publish(
                config_leaf=config_leaf,
                target_log=target_log,
                writes={config: new_text},
                remember_config=True,
                managed_original=managed_original,
                after_publish=after_publish,
            )
        elif refresh_trust:
            trust = resolve_codex_hook_trust(config)
            trust_status = trust.status
            trusted_hashes = trust.hashes
            trusted_text = update_codex_trusted_hashes(original, trusted_hashes)
            if trusted_text != original:
                tomllib.loads(trusted_text)
                changed = True
                backup = _transactional_provider_publish(
                    config_leaf=config_leaf,
                    target_log=target_log,
                    writes={config: trusted_text},
                    remember_config=True,
                    managed_original=managed_original,
                )
            else:
                _prepare_install_parent(target_log)
                log_leaf = _validate_install_marker(target_log)
                with PrivateWriteTransaction() as transaction:
                    transaction.ensure_empty_file(
                        target_log,
                        expected_identity=log_leaf.identity,
                        expected_parent_identity=log_leaf.parent_identity,
                    )
        else:
            _prepare_install_parent(target_log)
            log_leaf = _validate_install_marker(target_log)
            with PrivateWriteTransaction() as transaction:
                transaction.ensure_empty_file(
                    target_log,
                    expected_identity=log_leaf.identity,
                    expected_parent_identity=log_leaf.parent_identity,
                )

    return InstallResult(
        "codex",
        config,
        target_log,
        changed,
        backup,
        dry_run,
        codex_trust=trust_status,
    )


def install_claude_hooks(
    log_path: Path | None = None,
    config_path: Path | None = None,
    dry_run: bool = False,
    python_executable: str | None = None,
    preserve_activation: bool = False,
) -> InstallResult:
    config = config_path or default_claude_config_path()
    target_log = (log_path or detect_log_path("claude")).expanduser()

    config_leaf = _validated_optional_config(config, dry_run=dry_run)
    original_text = _decode_config(config_leaf)
    data = _strict_json_object(original_text, path=config)
    original = json.dumps(data, sort_keys=True)
    if not preserve_activation and data.get("disableAllHooks") is True:
        data["disableAllHooks"] = False

    hooks = _strict_hooks_object(data, path=config)
    command = hook_command("claude", target_log, python_executable)
    decide_command = decide_hook_command("claude", target_log, python_executable)
    version = _claude_hook_version()

    for event_name in CLAUDE_EVENTS:
        entries = hooks.get(event_name, [])
        if not isinstance(entries, list):
            raise ValueError(f"Expected hooks.{event_name} array in {config}")
        cleaned = remove_claude_hooks_for_log(entries, target_log)
        minimum = _CLAUDE_HOOK_MINIMUMS.get(event_name)
        if minimum is not None and (version is None or version < minimum):
            if cleaned:
                hooks[event_name] = cleaned
            else:
                hooks.pop(event_name, None)
            continue
        handler: dict[str, Any] = {"type": "command", "command": command}
        if event_name in DECIDE_HOOK_EVENTS and decide_command != command:
            handler = {
                "type": "command",
                "command": decide_command,
                "timeout": DECIDE_HOOK_TIMEOUT_SECONDS,
            }
        entry: dict[str, Any] = {"hooks": [handler]}
        if event_name not in {"TaskCreated", "TaskCompleted", "TeammateIdle"}:
            entry["matcher"] = "*"
        cleaned.append(entry)
        hooks[event_name] = cleaned

    changed = json.dumps(data, sort_keys=True) != original
    backup = None
    if changed and not dry_run:
        backup = _transactional_provider_publish(
            config_leaf=config_leaf,
            target_log=target_log,
            writes={config: _json_config_text(data, config_leaf)},
            remember_config=True,
        )

    return InstallResult("claude", config, target_log, changed, backup, dry_run)


_CLAUDE_HOOK_MINIMUMS = {
    "TaskCompleted": (2, 1, 33),
    "TeammateIdle": (2, 1, 33),
    "TaskCreated": (2, 1, 84),
    "PermissionDenied": (2, 1, 89),
    "PostModelSwitch": (2, 1, 251),
}


def _claude_hook_version() -> tuple[int, ...] | None:
    from .hook_compatibility import installed_versions, parse_version

    installed = installed_versions({"claude": "claude"}).get("claude", {})
    return parse_version(installed.get("version"))


def install_grok_hooks(
    log_path: Path | None = None,
    config_path: Path | None = None,
    dry_run: bool = False,
    python_executable: str | None = None,
) -> InstallResult:
    config = config_path or default_grok_hook_config_path()
    target_log = (log_path or detect_log_path("grok")).expanduser()
    config_leaf = _validated_optional_config(config, dry_run=dry_run)
    data = _strict_json_object(_decode_config(config_leaf), path=config)

    original = json.dumps(data, sort_keys=True)
    hooks = _strict_hooks_object(data, path=config)
    command = hook_command("grok", target_log, python_executable)

    for event_name in GROK_EVENTS:
        entries = hooks.get(event_name, [])
        if not isinstance(entries, list):
            raise ValueError(f"Expected hooks.{event_name} array in {config}")
        cleaned = remove_json_command_hooks_for_log(entries, target_log, "grok")
        cleaned.append(grok_hook_entry(event_name, command))
        hooks[event_name] = cleaned

    changed = json.dumps(data, sort_keys=True) != original
    backup = None
    if changed and not dry_run:
        backup = _transactional_provider_publish(
            config_leaf=config_leaf,
            target_log=target_log,
            writes={config: _json_config_text(data, config_leaf)},
            remember_config=True,
        )

    legacy = config.with_name("sidepulse.json")
    if _strip_legacy_grok_hook_file(legacy, target_log, dry_run=dry_run):
        changed = True
    return InstallResult("grok", config, target_log, changed, backup, dry_run)


def _strip_legacy_grok_hook_file(path: Path, target_log: Path, *, dry_run: bool) -> bool:
    """Drop our hooks from the pre-rename ~/.grok/hooks/sidepulse.json.

    Other tools' entries in that file stay; the file is deleted only when
    nothing but our hooks lived in it.
    """
    if not path.is_file() or path.is_symlink():
        return False
    try:
        leaf = _validated_optional_config(path, dry_run=True)
        data = _strict_json_object(_decode_config(leaf), path=path)
    except (OSError, ValueError, UnicodeError):
        return False
    if not isinstance(data, dict):
        return False
    hooks = data.get("hooks")
    if not isinstance(hooks, dict):
        return False
    original = json.dumps(data, sort_keys=True)
    for event_name, entries in list(hooks.items()):
        if not isinstance(entries, list):
            continue
        cleaned = remove_json_command_hooks_for_log(entries, target_log, "grok")
        if cleaned:
            hooks[event_name] = cleaned
        else:
            hooks.pop(event_name)
    if json.dumps(data, sort_keys=True) == original:
        return False
    if not hooks:
        data.pop("hooks")
    if dry_run:
        return True
    _publish_uninstall(leaf, _json_config_text(data, leaf) if data else None)
    return True


def install_kiro_hooks(
    log_path: Path | None = None,
    config_path: Path | None = None,
    dry_run: bool = False,
    python_executable: str | None = None,
) -> InstallResult:
    """Publish JR-Bar's dedicated Kiro agent file, and only that file.

    Kiro scopes hooks to agent configuration files rather than one global
    hooks document, so SidePulse owns ``~/.kiro/agents/sidepulse.json``
    outright -- launched with ``kiro-cli --agent jrbar``. An existing
    file is overwritten only when it carries the managed description.
    """
    config = config_path or default_kiro_agent_config_path()
    target_log = (log_path or detect_log_path("kiro")).expanduser()
    # Validate the leaf BEFORE reading it, exactly as every other JSON
    # installer does: reads and writes both go through the reviewed leaf,
    # so a symlinked agent file is refused rather than followed.
    config_leaf = _validated_optional_config(config, dry_run=dry_run)
    original = _decode_config(config_leaf)
    if original:
        try:
            current = json.loads(original)
        except json.JSONDecodeError as exc:
            raise ValueError(
                f"refusing to overwrite invalid Kiro agent config: {config}"
            ) from exc
        if (
            not isinstance(current, dict)
            or current.get("description") != KIRO_MANAGED_DESCRIPTION
        ):
            raise ValueError(
                f"refusing to overwrite unmanaged Kiro agent config: {config}"
            )
    command = hook_command("kiro", target_log, python_executable)
    hooks: dict[str, list[dict[str, object]]] = {}
    for event in KIRO_EVENTS:
        entry: dict[str, object] = {"command": command, "timeout_ms": 5000}
        if event in {"PreToolUse", "PostToolUse"}:
            entry["matcher"] = "*"
        hooks[KIRO_NATIVE_EVENT_NAMES[event]] = [entry]
    new_text = (
        json.dumps(
            {
                "name": "jrbar",
                "description": KIRO_MANAGED_DESCRIPTION,
                "tools": ["*"],
                "hooks": hooks,
            },
            indent=2,
        )
        + "\n"
    )
    changed = new_text != original
    backup = None
    if changed and not dry_run:
        backup = _transactional_provider_publish(
            config_leaf=config_leaf,
            target_log=target_log,
            writes={config: new_text},
            preserve_config_metadata=False,
        )
    legacy = legacy_kiro_agent_config_path() if config_path is None else config.with_name("sidepulse.json")
    if _remove_managed_kiro_agent_file(legacy, dry_run=dry_run):
        changed = True
    return InstallResult("kiro", config, target_log, changed, backup, dry_run)


def _remove_managed_kiro_agent_file(path: Path, *, dry_run: bool) -> bool:
    """Delete a Kiro agent file only when it carries the managed description."""
    config_leaf = _validated_optional_config(path, dry_run=True)
    data = _strict_json_object(_decode_config(config_leaf), path=path)
    if data.get("description") != KIRO_MANAGED_DESCRIPTION:
        return False
    if not dry_run:
        _publish_uninstall(config_leaf, None)
    return True


def uninstall_kiro_hooks(
    log_path: Path | None = None,
    config_path: Path | None = None,
    dry_run: bool = False,
) -> InstallResult:
    config = config_path or default_kiro_agent_config_path()
    target_log = (log_path or detect_log_path("kiro")).expanduser()
    config_leaf = _validated_optional_config(config, dry_run=True)
    original = _decode_config(config_leaf)
    data = _strict_json_object(original, path=config)
    changed = data.get("description") == KIRO_MANAGED_DESCRIPTION
    backup = None
    if changed and not dry_run:
        backup = _publish_uninstall(config_leaf, None)
    legacy = legacy_kiro_agent_config_path() if config_path is None else config.with_name("sidepulse.json")
    if _remove_managed_kiro_agent_file(legacy, dry_run=dry_run):
        changed = True
    return InstallResult("kiro", config, target_log, changed, backup, dry_run)


def install_devin_hooks(
    log_path: Path | None = None,
    config_path: Path | None = None,
    dry_run: bool = False,
    python_executable: str | None = None,
) -> InstallResult:
    config = config_path or default_devin_config_path()
    target_log = (log_path or detect_log_path("devin")).expanduser()
    config_leaf = _validated_optional_config(config, dry_run=dry_run)
    data = _strict_json_object(_decode_config(config_leaf), path=config)

    original = json.dumps(data, sort_keys=True)
    hooks = _strict_hooks_object(data, path=config)
    command = hook_command("devin", target_log, python_executable)
    for event_name in DEVIN_EVENTS:
        entries = hooks.get(event_name, [])
        if not isinstance(entries, list):
            raise ValueError(f"Expected hooks.{event_name} array in {config}")
        cleaned = remove_json_command_hooks_for_log(entries, target_log, "devin")
        cleaned.append({"hooks": [{"type": "command", "command": command}]})
        hooks[event_name] = cleaned

    changed = json.dumps(data, sort_keys=True) != original
    backup = None
    if changed and not dry_run:
        backup = _transactional_provider_publish(
            config_leaf=config_leaf,
            target_log=target_log,
            writes={config: _json_config_text(data, config_leaf)},
            remember_config=True,
        )

    return InstallResult("devin", config, target_log, changed, backup, dry_run)


def _remove_flat_jrbar_hooks(entries: list[Any], provider: str) -> list[Any]:
    """Drops JR-Bar's own flat {"command": ...} hook entries, keeping
    everything else byte-identical -- for configs (Cursor, Hermes) whose
    hook entries hold the command directly rather than Claude's nested
    {"hooks": [...]} shape."""
    cleaned: list[Any] = []
    for entry in entries:
        if isinstance(entry, dict):
            command = entry.get("command")
            if _registered_hook_log(command, provider) is not None:
                continue
        cleaned.append(entry)
    return cleaned


def install_cursor_hooks(
    log_path: Path | None = None,
    config_path: Path | None = None,
    dry_run: bool = False,
    python_executable: str | None = None,
) -> InstallResult:
    """Adds JR-Bar's command to ~/.cursor/hooks.json (shared user-level
    file: other tools' hooks and unknown keys are preserved untouched)."""
    config = config_path or default_cursor_config_path()
    target_log = (log_path or detect_log_path("cursor")).expanduser()
    config_leaf = _validated_optional_config(config, dry_run=dry_run)
    data = _strict_json_object(_decode_config(config_leaf), path=config)

    original = json.dumps(data, sort_keys=True)
    data.setdefault("version", 1)
    if not isinstance(data["version"], int) or isinstance(data["version"], bool):
        raise ValueError(f"Expected integer version in {config}")
    hooks = _strict_hooks_object(data, path=config)
    command = hook_command("cursor", target_log, python_executable)
    managed_original = False

    for event_name in CURSOR_EVENTS:
        entries = hooks.get(event_name, [])
        if not isinstance(entries, list):
            raise ValueError(f"Expected hooks.{event_name} array in {config}")
        cleaned = _remove_flat_jrbar_hooks(entries, "cursor")
        managed_original |= len(cleaned) != len(entries)
        cleaned.append({"command": command})
        hooks[event_name] = cleaned

    changed = json.dumps(data, sort_keys=True) != original
    backup = None
    if changed and not dry_run:
        backup = _transactional_provider_publish(
            config_leaf=config_leaf,
            target_log=target_log,
            writes={config: _json_config_text(data, config_leaf)},
            remember_config=True,
            managed_original=managed_original,
        )

    return InstallResult("cursor", config, target_log, changed, backup, dry_run)


def uninstall_cursor_hooks(
    log_path: Path | None = None,
    config_path: Path | None = None,
    dry_run: bool = False,
) -> InstallResult:
    config = config_path or default_cursor_config_path()
    target_log = (log_path or detect_log_path("cursor")).expanduser()
    config_leaf = _validated_optional_config(config, dry_run=True)
    data = _strict_json_object(_decode_config(config_leaf), path=config)

    original = json.dumps(data, sort_keys=True)
    hooks = data.get("hooks")
    if isinstance(hooks, dict):
        for event_name in list(hooks):
            entries = hooks.get(event_name)
            if event_name not in CURSOR_EVENTS or not isinstance(entries, list):
                continue
            cleaned = _remove_flat_jrbar_hooks(entries, "cursor")
            if cleaned:
                hooks[event_name] = cleaned
            else:
                hooks.pop(event_name, None)
        if not hooks:
            data.pop("hooks", None)

    changed = json.dumps(data, sort_keys=True) != original
    backup = None
    if changed and not dry_run:
        backup = _publish_uninstall(config_leaf, _json_config_text(data, config_leaf))

    return InstallResult("cursor", config, target_log, changed, backup, dry_run)


def _hermes_yaml():
    from ruamel.yaml import YAML

    yaml = YAML()
    yaml.preserve_quotes = True
    return yaml


def _hermes_dump(yaml, data) -> str:
    import io

    buffer = io.StringIO()
    yaml.dump(data, buffer)
    return buffer.getvalue()


def install_hermes_hooks(
    log_path: Path | None = None,
    config_path: Path | None = None,
    dry_run: bool = False,
    python_executable: str | None = None,
) -> InstallResult:
    """Adds JR-Bar's shell hooks to ~/.hermes/config.yaml's hooks:
    block. Edited with a round-trip YAML parser (ruamel) specifically so
    the user's own comments and formatting survive -- config.yaml is a
    hand-maintained file for most Hermes users."""
    config = config_path or default_hermes_config_path()
    target_log = (log_path or detect_log_path("hermes")).expanduser()
    yaml = _hermes_yaml()
    config_leaf = _validated_optional_config(config, dry_run=dry_run)
    original_text = _decode_config(config_leaf)
    if original_text:
        data = yaml.load(original_text)
        if data is None:
            data = {}
    else:
        data = {}
    if not isinstance(data, dict):
        raise ValueError(f"Expected a YAML mapping at the top level of {config}")

    original = _hermes_dump(yaml, data)
    hooks = data.get("hooks")
    if hooks is None:
        hooks = {}
        data["hooks"] = hooks
    if not isinstance(hooks, dict):
        raise ValueError(f"Expected hooks mapping in {config}")
    command = hook_command("hermes", target_log, python_executable)
    managed_original = False

    for event_name in HERMES_EVENTS:
        entries = hooks.get(event_name)
        if entries is None:
            entries = []
        elif not isinstance(entries, list):
            raise ValueError(f"Expected hooks.{event_name} list in {config}")
        cleaned = _remove_flat_jrbar_hooks(list(entries), "hermes")
        managed_original |= len(cleaned) != len(entries)
        # Hooks time out per invocation; ours just appends a JSON line,
        # so a tight timeout keeps a wedged filesystem from ever
        # stalling the agent loop.
        cleaned.append({"command": command, "timeout": 10})
        hooks[event_name] = cleaned

    changed = _hermes_dump(yaml, data) != original
    backup = None
    if changed and not dry_run:
        backup = _transactional_provider_publish(
            config_leaf=config_leaf,
            target_log=target_log,
            writes={config: _hermes_dump(yaml, data)},
            remember_config=True,
            managed_original=managed_original,
        )

    return InstallResult("hermes", config, target_log, changed, backup, dry_run)


def uninstall_hermes_hooks(
    log_path: Path | None = None,
    config_path: Path | None = None,
    dry_run: bool = False,
) -> InstallResult:
    config = config_path or default_hermes_config_path()
    target_log = (log_path or detect_log_path("hermes")).expanduser()
    yaml = _hermes_yaml()
    config_leaf = _validated_optional_config(config, dry_run=True)
    original_text = _decode_config(config_leaf)
    if original_text:
        data = yaml.load(original_text)
        if data is None:
            data = {}
    else:
        data = {}
    if not isinstance(data, dict):
        return InstallResult("hermes", config, target_log, False, None, dry_run)

    original = _hermes_dump(yaml, data)
    hooks = data.get("hooks")
    if isinstance(hooks, dict):
        for event_name in list(hooks):
            entries = hooks.get(event_name)
            if event_name not in HERMES_EVENTS or not isinstance(entries, list):
                continue
            cleaned = _remove_flat_jrbar_hooks(list(entries), "hermes")
            if cleaned:
                hooks[event_name] = cleaned
            else:
                del hooks[event_name]
        if not hooks:
            data.pop("hooks", None)

    changed = _hermes_dump(yaml, data) != original
    backup = None
    if changed and not dry_run:
        backup = _publish_uninstall(config_leaf, _hermes_dump(yaml, data))

    return InstallResult("hermes", config, target_log, changed, backup, dry_run)


def openclaw_handler_source(log_path: Path, python_executable: str | None = None) -> str:
    """Return the exact managed OpenClaw handler for the current client."""
    return openclaw_handler_source_for_arguments(
        hook_command_arguments("openclaw", log_path, python_executable)
    )


def _openclaw_owned_entry(entry: object) -> bool:
    return isinstance(entry, dict) and entry.keys() == {"enabled"} and type(entry["enabled"]) is bool


OPENCLAW_HOOK_MD = f"""---
name: {{name}}
description: "Forwards agent activity to {PRODUCT_DISPLAY_NAME} so the LEDs show live status."
metadata:
  openclaw:
    emoji: "\U0001F4A1"
    events: ["command:new", "command:stop", "message:received", "message:sent"]
    export: "default"
---

# {PRODUCT_DISPLAY_NAME} Status

Forwards OpenClaw gateway events to the {PRODUCT_DISPLAY_NAME} agent monitor. Managed
by JR-Bar -- `jrbar agent-monitor uninstall openclaw` removes it.
"""


def install_openclaw_hooks(
    log_path: Path | None = None,
    config_path: Path | None = None,
    dry_run: bool = False,
    python_executable: str | None = None,
    preserve_activation: bool = False,
) -> InstallResult:
    """Two coordinated writes: the handler directory under
    ~/.openclaw/hooks/ (auto-discovered by the gateway) and the enabled
    entry in openclaw.json. Unknown config keys are preserved untouched;
    the gateway needs a restart to pick the hook up."""
    config = config_path or default_openclaw_config_path()
    target_log = (log_path or detect_log_path("openclaw")).expanduser()
    hook_dir = openclaw_hook_dir() if config_path is None else config.parent / "hooks" / OPENCLAW_HOOK_NAME
    legacy_dir = (
        legacy_openclaw_hook_dir() if config_path is None else config.parent / "hooks" / LEGACY_OPENCLAW_HOOK_NAME
    )
    hook_info = _existing_directory_kind(hook_dir)
    config_leaf = _validated_optional_config(config, dry_run=dry_run)
    data = _strict_json_object(_decode_config(config_leaf), path=config)

    original = json.dumps(data, sort_keys=True)
    hooks = _strict_hooks_object(data, path=config)
    internal = hooks.setdefault("internal", {})
    if not isinstance(internal, dict):
        raise ValueError(f"Expected hooks.internal object in {config}")
    internal_was_enabled = internal.get("enabled", True) is not False
    internal["enabled"] = internal_was_enabled if preserve_activation else True
    entries = internal.setdefault("entries", {})
    if not isinstance(entries, dict):
        raise ValueError(f"Expected hooks.internal.entries object in {config}")
    existing_entry = entries.get(OPENCLAW_HOOK_NAME)
    if OPENCLAW_HOOK_NAME in entries and not _openclaw_owned_entry(existing_entry):
        raise ValueError(f"JR-Bar's OpenClaw hook name already has another entry in {config}")
    managed_original = _openclaw_owned_entry(existing_entry)
    if not isinstance(existing_entry, dict):
        existing_entry = entries.get(LEGACY_OPENCLAW_HOOK_NAME)
    entry_was_enabled = not isinstance(existing_entry, dict) or existing_entry.get("enabled", True) is not False
    entries[OPENCLAW_HOOK_NAME] = {
        "enabled": entry_was_enabled if preserve_activation else True
    }
    # The pre-rename entry is ours only when its handler directory is ours
    # (or already gone); a foreign hook that happens to share the old name
    # is left alone.
    legacy_managed = _openclaw_dir_is_managed(legacy_dir)
    if legacy_managed is not False and _openclaw_owned_entry(entries.get(LEGACY_OPENCLAW_HOOK_NAME)):
        entries.pop(LEGACY_OPENCLAW_HOOK_NAME, None)
        managed_original = True

    handler_source = openclaw_handler_source(target_log, python_executable)
    handler_path = hook_dir / "handler.ts"
    hook_md_path = hook_dir / "HOOK.md"
    current_handler = ""
    current_hook_md = ""
    if hook_info is not None:
        if _existing_regular_kind(handler_path) is not None:
            current_handler = read_private_text(
                handler_path,
                tighten=False,
                max_bytes=MAX_CONFIG_BYTES,
            )
            if current_handler and not (
                current_handler.startswith("// Managed by JR-Bar")
                or current_handler.startswith("// Managed by SidePulse")
            ):
                raise OSError(f"refusing unowned OpenClaw handler: {handler_path}")
        if _existing_regular_kind(hook_md_path) is not None:
            current_hook_md = read_private_text(
                hook_md_path,
                tighten=False,
                max_bytes=MAX_CONFIG_BYTES,
            )
            if current_hook_md and not (
                "Managed\nby JR-Bar" in current_hook_md or "Managed\nby SidePulse" in current_hook_md
            ):
                raise OSError(f"refusing unowned OpenClaw metadata: {hook_md_path}")
    wanted_hook_md = OPENCLAW_HOOK_MD.format(name=OPENCLAW_HOOK_NAME)
    files_changed = (
        current_handler != handler_source
        or current_hook_md != wanted_hook_md
    )

    changed = json.dumps(data, sort_keys=True) != original or files_changed
    backup = None
    if changed and not dry_run:
        writes: dict[Path, str] = {}
        if current_handler != handler_source:
            writes[handler_path] = handler_source
        if current_hook_md != wanted_hook_md:
            writes[hook_md_path] = wanted_hook_md
        config_text = _json_config_text(data, config_leaf)
        if json.dumps(data, sort_keys=True) != original:
            writes[config] = config_text
        try:
            backup = _transactional_provider_publish(
                config_leaf=config_leaf,
                target_log=target_log,
                writes=writes,
                remember_config=True,
                managed_original=managed_original,
            )
        except BaseException:
            if hook_info is None:
                try:
                    hook_dir.rmdir()
                except OSError:
                    pass
            raise
    if legacy_managed is True:
        if not dry_run:
            _remove_openclaw_handler(legacy_dir)
        changed = True

    return InstallResult("openclaw", config, target_log, changed, backup, dry_run)


def _openclaw_dir_is_managed(hook_dir: Path) -> bool | None:
    """True when the handler is ours, None when the directory is absent,
    False when something else owns it."""
    if _existing_directory_kind(hook_dir) is None:
        return None
    handler_path = hook_dir / "handler.ts"
    if _existing_regular_kind(handler_path) is None:
        return False
    try:
        handler = read_private_text(handler_path, tighten=False, max_bytes=MAX_CONFIG_BYTES)
    except (OSError, UnicodeError, ValueError):
        return False
    return handler.startswith("// Managed by JR-Bar") or handler.startswith("// Managed by SidePulse")


def uninstall_openclaw_hooks(
    log_path: Path | None = None,
    config_path: Path | None = None,
    dry_run: bool = False,
) -> InstallResult:
    """Removes only JR-Bar's own entry and handler directory --
    hooks.internal.enabled stays as-is (other entries may rely on it)."""
    config = config_path or default_openclaw_config_path()
    target_log = (log_path or detect_log_path("openclaw")).expanduser()
    hook_dir = openclaw_hook_dir() if config_path is None else config.parent / "hooks" / OPENCLAW_HOOK_NAME
    legacy_dir = (
        legacy_openclaw_hook_dir() if config_path is None else config.parent / "hooks" / LEGACY_OPENCLAW_HOOK_NAME
    )
    legacy_managed = _openclaw_dir_is_managed(legacy_dir)
    current_managed = _openclaw_dir_is_managed(hook_dir)
    config_leaf = _validated_optional_config(config, dry_run=True)
    data = _strict_json_object(_decode_config(config_leaf), path=config)

    original = json.dumps(data, sort_keys=True)
    hooks = data.get("hooks")
    internal = hooks.get("internal") if isinstance(hooks, dict) else None
    if isinstance(internal, dict):
        entries = internal.get("entries")
        if isinstance(entries, dict):
            if current_managed is not False and _openclaw_owned_entry(entries.get(OPENCLAW_HOOK_NAME)):
                entries.pop(OPENCLAW_HOOK_NAME, None)
            if legacy_managed is not False and _openclaw_owned_entry(entries.get(LEGACY_OPENCLAW_HOOK_NAME)):
                entries.pop(LEGACY_OPENCLAW_HOOK_NAME, None)
            if not entries:
                internal.pop("entries", None)

    changed = json.dumps(data, sort_keys=True) != original or current_managed is True or legacy_managed is True
    backup = None
    if changed and not dry_run:
        if json.dumps(data, sort_keys=True) != original:
            backup = _publish_uninstall(config_leaf, _json_config_text(data, config_leaf))
        if current_managed is True:
            _remove_openclaw_handler(hook_dir)
        if legacy_managed is True:
            _remove_openclaw_handler(legacy_dir)

    return InstallResult("openclaw", config, target_log, changed, backup, dry_run)


def pi_extension_source(
    command: list[str],
    fallback_command: list[str] | None = None,
) -> str:
    """The managed ``~/.pi/agent/extensions/jrbar.ts``.

    Pi loads extensions in-process (Node) and hands each one its own event
    stream; this file spawns the hook shim per event with a Claude-shaped
    payload on stdin, never awaiting it, so an agent turn is never held up
    by the light. ``command`` is the shim argv baked at install time;
    ``fallback_command`` (the Python hook client) runs only when the shim
    binary cannot be spawned.
    """
    if not command or not all(isinstance(part, str) and part for part in command):
        raise ValueError("pi hook command must be a non-empty argv")
    fallback = list(fallback_command or [])
    handlers = "\n".join(
        f'  pi.on({json.dumps(native)} as any, (event: any, ctx: any) => post(payload(ctx, {json.dumps(canonical)}, event)));'
        for native, canonical in PI_NATIVE_EVENT_NAMES.items()
    )
    return (
        f"// {PI_EXTENSION_MARKER}\n"
        f"// Installed by `jrbar agent-monitor install pi`; reinstall to change, "
        f"`jrbar agent-monitor uninstall pi` to remove.\n"
        "// Posts each pi lifecycle event to the JR-Bar daemon through the hook shim.\n"
        'import {{ spawn }} from "node:child_process";\n'
        'import type {{ ExtensionAPI }} from "@mariozechner/pi-coding-agent";\n'
        "\n"
        f"const HOOK_COMMAND = {json.dumps(command)};\n"
        f"const FALLBACK_COMMAND = {json.dumps(fallback)};\n"
        "\n"
        "function run(argv: string[], text: string, onFail?: () => void): void {{\n"
        "  if (argv.length === 0) return;\n"
        "  try {{\n"
        '    const child = spawn(argv[0], argv.slice(1), {{ stdio: ["pipe", "ignore", "ignore"], windowsHide: true }});\n'
        "    let failed = false;\n"
        "    child.on(\"error\", () => {{ if (!failed && onFail) {{ failed = true; onFail(); }} }});\n"
        '    child.stdin.on("error", () => {{}});\n'
        "    child.stdin.end(text);\n"
        "  }} catch {{\n"
        "    if (onFail) onFail();\n"
        "  }}\n"
        "}}\n"
        "\n"
        "function post(payload: Record<string, unknown>): void {{\n"
        "  const text = JSON.stringify(payload);\n"
        "  run(HOOK_COMMAND, text, () => run(FALLBACK_COMMAND, text));\n"
        "}}\n"
        "\n"
        "function payload(ctx: any, hookEvent: string, event: any): Record<string, unknown> {{\n"
        "  const manager = ctx?.sessionManager;\n"
        "  const out: Record<string, unknown> = {{\n"
        "    hook_event_name: hookEvent,\n"
        "    session_id: manager?.getSessionId?.() ?? process.env.PI_SESSION_ID ?? null,\n"
        "    cwd: ctx?.cwd ?? process.cwd(),\n"
        "    transcript_path: manager?.getSessionFile?.() ?? process.env.PI_SESSION_FILE ?? null,\n"
        '    source: "pi",\n'
        "  }};\n"
        '  if (event && typeof event.toolName === "string") out.tool_name = event.toolName;\n'
        '  if (event && typeof event.reason === "string") out.reason = event.reason;\n'
        "  return out;\n"
        "}}\n"
        "\n"
        "export default function (pi: ExtensionAPI) {{\n"
        f"{handlers}\n"
        "}}\n"
    ).replace("{{", "{").replace("}}", "}")


def install_pi_extension(
    log_path: Path | None = None,
    config_path: Path | None = None,
    dry_run: bool = False,
    python_executable: str | None = None,
) -> InstallResult:
    """Publish JR-Bar's pi extension, and only that file. An existing
    ``jrbar.ts`` is overwritten only when it carries the managed marker."""
    config = config_path or default_pi_extension_path()
    target_log = (log_path or detect_log_path("pi")).expanduser()
    config_leaf = _validated_optional_config(config, dry_run=dry_run)
    original = _decode_config(config_leaf)
    if original and PI_EXTENSION_MARKER not in original:
        raise ValueError(f"refusing to overwrite unmanaged pi extension: {config}")
    command = hook_command_arguments("pi", target_log, python_executable)
    fallback = (
        hook_command_arguments("pi", target_log, sys.executable or "python3")
        if Path(command[0]).name == HOOK_SHIM_NAME
        else []
    )
    new_text = pi_extension_source(command, fallback)
    changed = new_text != original
    backup = None
    if changed and not dry_run:
        backup = _transactional_provider_publish(
            config_leaf=config_leaf,
            target_log=target_log,
            writes={config: new_text},
            preserve_config_metadata=False,
        )
    return InstallResult("pi", config, target_log, changed, backup, dry_run)


def uninstall_pi_extension(
    log_path: Path | None = None,
    config_path: Path | None = None,
    dry_run: bool = False,
) -> InstallResult:
    config = config_path or default_pi_extension_path()
    target_log = (log_path or detect_log_path("pi")).expanduser()
    config_leaf = _validated_optional_config(config, dry_run=True)
    original = _decode_config(config_leaf)
    changed = PI_EXTENSION_MARKER in original
    backup = None
    if changed and not dry_run:
        backup = _publish_uninstall(config_leaf, None)
    return InstallResult("pi", config, target_log, changed, backup, dry_run)


def _gemini_hook_entry(command: str) -> dict[str, Any]:
    return {
        "matcher": "*",
        "hooks": [
            {
                "name": GEMINI_HOOK_NAME,
                "type": "command",
                "command": command,
                "timeout": GEMINI_HOOK_TIMEOUT_MS,
            }
        ],
    }


def install_gemini_hooks(
    log_path: Path | None = None,
    config_path: Path | None = None,
    dry_run: bool = False,
    python_executable: str | None = None,
    preserve_activation: bool = False,
) -> InstallResult:
    """Adds JR-Bar's command under ``hooks`` in ~/.gemini/settings.json
    (a shared user-level file: every other key is preserved untouched).
    Antigravity's separate ``~/.gemini/config/hooks.json`` is never read
    or written here."""
    config = config_path or default_gemini_config_path()
    target_log = (log_path or detect_log_path("gemini")).expanduser()
    config_leaf = _validated_optional_config(config, dry_run=dry_run)
    data = _strict_json_object(_decode_config(config_leaf), path=config)

    original = json.dumps(data, sort_keys=True)
    hooks = _strict_hooks_object(data, path=config)
    settings = data.get("hooksConfig", {})
    if not isinstance(settings, dict):
        raise ValueError(f"Expected hooksConfig object in {config}")
    if "enabled" in settings and type(settings["enabled"]) is not bool:
        raise ValueError(f"Expected hooksConfig.enabled boolean in {config}")
    disabled = settings.get("disabled", [])
    if not isinstance(disabled, list) or not all(isinstance(name, str) for name in disabled):
        raise ValueError(f"Expected hooksConfig.disabled string array in {config}")
    owned_names = {GEMINI_HOOK_NAME}
    for entries in hooks.values():
        if not isinstance(entries, list):
            continue
        for handler in _command_hook_handlers(entries):
            prior_command = handler.get("command")
            if _registered_hook_log(prior_command, "gemini") is not None:
                prior_name = handler.get("name") or prior_command
                if isinstance(prior_name, str):
                    owned_names.add(prior_name)
    if preserve_activation:
        # Refresh changes old command names to the stable managed name.
        # Keep a disabled older hook disabled after that migration.
        if any(name in owned_names for name in disabled) and GEMINI_HOOK_NAME not in disabled:
            settings["disabled"] = [*disabled, GEMINI_HOOK_NAME]
    else:
        if settings.get("enabled") is False:
            settings["enabled"] = True
        if any(name in owned_names for name in disabled):
            settings["disabled"] = [name for name in disabled if name not in owned_names]
    command = hook_command("gemini", target_log, python_executable)

    for event_name in GEMINI_EVENTS:
        entries = hooks.get(event_name, [])
        if not isinstance(entries, list):
            raise ValueError(f"Expected hooks.{event_name} array in {config}")
        cleaned = remove_json_command_hooks_for_log(entries, target_log, "gemini")
        cleaned.append(_gemini_hook_entry(command))
        hooks[event_name] = cleaned

    changed = json.dumps(data, sort_keys=True) != original
    backup = None
    if changed and not dry_run:
        backup = _transactional_provider_publish(
            config_leaf=config_leaf,
            target_log=target_log,
            writes={config: _json_config_text(data, config_leaf)},
            remember_config=True,
        )
    return InstallResult("gemini", config, target_log, changed, backup, dry_run)


def uninstall_gemini_hooks(
    log_path: Path | None = None,
    config_path: Path | None = None,
    dry_run: bool = False,
) -> InstallResult:
    config = config_path or default_gemini_config_path()
    target_log = (log_path or detect_log_path("gemini")).expanduser()
    config_leaf = _validated_optional_config(config, dry_run=True)
    data = _strict_json_object(_decode_config(config_leaf), path=config)

    original = json.dumps(data, sort_keys=True)
    hooks = data.get("hooks")
    if isinstance(hooks, dict):
        for event_name in list(hooks):
            entries = hooks.get(event_name)
            if event_name not in GEMINI_EVENTS or not isinstance(entries, list):
                continue
            cleaned = remove_json_command_hooks_for_log(entries, target_log, "gemini")
            if cleaned:
                hooks[event_name] = cleaned
            else:
                hooks.pop(event_name, None)
        if not hooks:
            data.pop("hooks", None)

    changed = json.dumps(data, sort_keys=True) != original
    backup = None
    if changed and not dry_run:
        backup = _publish_uninstall(config_leaf, _json_config_text(data, config_leaf))
    return InstallResult("gemini", config, target_log, changed, backup, dry_run)


def hook_shim_path() -> Path | None:
    """The compiled hook shim (hook/jrbar-hook.c), when one is available.

    ``JRBAR_HOOK_EXEC`` names it explicitly (an empty value disables the
    shim); a bundled app carries it beside the executable; a source
    checkout has ``hook/build/jrbar-hook`` after ``hook/build.sh``.
    """
    explicit = os.environ.get("JRBAR_HOOK_EXEC")
    if explicit is not None:
        candidate = Path(explicit).expanduser()
        return candidate if explicit and candidate.is_file() and os.access(candidate, os.X_OK) else None
    candidates: list[Path] = []
    if getattr(sys, "frozen", False):
        # The packaged daemon is JR-Bar.app/Contents/Helpers/jrbar-core.app/
        # Contents/MacOS/jrbar-core and the shim sits beside its bundle in
        # Contents/Helpers (packaging/build_macos_pkg.sh); a bare onedir
        # build keeps the shim beside the executable.
        executable = Path(sys.executable).resolve()
        if len(executable.parents) > 3:
            candidates.append(executable.parents[3] / HOOK_SHIM_NAME)
        candidates.append(executable.parent / HOOK_SHIM_NAME)
    candidates.append(Path(__file__).resolve().parents[2] / "hook" / "build" / HOOK_SHIM_NAME)
    # An installed deployment (scripts/install-agents.sh) keeps the shim
    # beside its venv; the daemon gets it through JRBAR_HOOK_EXEC, and the
    # CLI run by hand finds the same copy here.
    prefix = os.environ.get("JRBAR_INSTALL_PREFIX") or "~/.local/share/jrbar"
    candidates.append(Path(prefix).expanduser() / "bin" / HOOK_SHIM_NAME)
    for candidate in candidates:
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return candidate
    return None


#: Where the launcher that stands in for a bundled shim lives, under the
#: person's home. A dev layout keeps its own copy at ``<prefix>/bin``.
STABLE_HOOK_SHIM_DIRECTORY = "~/.local/share/jrbar/hook"


def stable_hook_shim(real: Path | None = None) -> Path | None:
    """The path provider configs should run, or None when there is no shim.

    A packaged shim sits inside ``JR-Bar.app``, so a config that named it
    broke the moment the app was trashed or moved: every tool call in every
    agent then ran a missing program and exited 127. For a shim inside an app
    bundle this writes a small launcher under the home directory that runs
    the bundled shim and exits 0 when the bundle is gone, and returns the
    launcher's path. Any other shim (a dev layout, a source build) is
    returned as it is. If the launcher cannot be written, the bundled shim
    is returned, which is what the hooks used to name.
    """
    real = hook_shim_path() if real is None else real
    if real is None or not any(parent.suffix == ".app" for parent in real.parents):
        return real
    launcher = Path(STABLE_HOOK_SHIM_DIRECTORY).expanduser() / HOOK_SHIM_NAME
    body = (
        "#!/bin/sh\n"
        "# JR-Bar's hook launcher. Provider configs run this path so that a\n"
        "# moved or removed JR-Bar.app never makes an agent's tool call fail.\n"
        f"target={shlex.quote(str(real))}\n"
        """if [ -x "$target" ]; then exec "$target" "$@"; fi
provider= then= statusline= emit_empty=
while [ "$#" -gt 0 ]; do
    case "$1" in
        --provider|--log|--then)
            if [ "$#" -gt 1 ]; then
                case "$1" in
                    --provider) provider=$2 ;;
                    --then) then=$2 ;;
                esac
                shift
            fi ;;
        --statusline) statusline=1 ;;
        --emit-empty-json) emit_empty=1 ;;
    esac
    shift
done
if [ -n "$statusline" ]; then
    if [ -n "$then" ]; then exec /bin/sh -c "$then"; fi
elif [ -n "$emit_empty" ] || [ "$provider" = cursor ] || [ "$provider" = gemini ]; then
    printf '%s\\n' '{}'
fi
exit 0
"""
    )
    try:
        if launcher.is_file() and not launcher.is_symlink() and launcher.read_text(encoding="utf-8") == body \
                and os.access(launcher, os.X_OK):
            return launcher
        launcher.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        scratch = launcher.with_name(f".{launcher.name}.{os.getpid()}.{uuid.uuid4().hex}.tmp")
        try:
            descriptor = os.open(scratch, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o755)
            with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
                handle.write(body)
            os.chmod(scratch, 0o755)
            os.replace(scratch, launcher)
        finally:
            scratch.unlink(missing_ok=True)
    except OSError:
        return real
    return launcher


def remove_stable_hook_shim() -> bool:
    """Take the launcher away (``agent-monitor uninstall all``). True if one was removed."""
    launcher = Path(STABLE_HOOK_SHIM_DIRECTORY).expanduser() / HOOK_SHIM_NAME
    try:
        if launcher.is_symlink() or launcher.is_file():
            launcher.unlink()
            try:
                launcher.parent.rmdir()
            except OSError:
                pass
            return True
    except OSError:
        pass
    return False


def hook_command_arguments(
    provider: str,
    log_path: Path,
    python_executable: str | None = None,
) -> list[str]:
    """Return the hook command as an argument array, never a shell string.

    The compiled shim wins when one is available and no interpreter was
    named explicitly: it hands the payload to the daemon in a few
    milliseconds and never imports Python inside an agent's hook.
    """
    executable = python_executable or sys.executable or "python3"
    target_log = str(log_path.expanduser())
    if python_executable is None:
        shim = stable_hook_shim()
        if shim is not None:
            return [str(shim), "--provider", provider, "--log", target_log]
    if getattr(sys, "frozen", False) and python_executable is None:
        return [
            executable,
            "agent-monitor",
            "hook-client",
            "--provider",
            provider,
            "--log",
            target_log,
        ]
    # Module invocation, NOT a baked absolute path into site-packages.
    # The path form assumed a copied install: the moment the package was
    # installed editable, moved, or symlinked, that exact file stopped
    # existing while `import jrbar` kept working -- so the app looked
    # healthy while EVERY registered hook died at the next prompt, and a
    # blocking hook takes every agent down with it. `-m` resolves the
    # package however it is laid out, so config and install cannot
    # disagree. verify_hook_command() below proves it before we write it.
    return [
        executable,
        "-m",
        "jrbar.hook_client",
        "--provider",
        provider,
        "--log",
        target_log,
    ]


def decides(arguments: list[str]) -> bool:
    """Whether this hook command understands ``--decide``: the compiled
    shim and ``python -m jrbar.hook_client`` do. The frozen ``agent-monitor
    hook-client`` subcommand's parser rejects unknown flags, and a legacy
    entry point never heard of it, so those shapes keep reporting only."""
    return bool(arguments) and (
        Path(arguments[0]).name == HOOK_SHIM_NAME
        or ("-m" in arguments and "jrbar.hook_client" in arguments)
    )


def decide_hook_command(
    provider: str,
    log_path: Path,
    python_executable: str | None = None,
) -> str:
    """The decide lane's PermissionRequest command: the reporting command
    with ``--decide`` on the end, when that command understands it."""
    command = hook_command(provider, log_path, python_executable)
    try:
        arguments = shlex.split(command)
    except ValueError:
        return command
    return f"{command} --decide" if decides(arguments) else command


def verify_hook_command(
    arguments: list[str],
    *,
    env: Mapping[str, str] | None = None,
) -> str | None:
    """Run a candidate hook command once and return an error, or None.

    Registration used to write a path nobody had ever executed. This is
    the missing gate: a hook is only worth writing into a user's agent
    config if it actually runs, because the failure mode is not a
    degraded feature -- it is every prompt in every session blocked.

    ``env`` is the probe's environment; ``None`` inherits the caller's.
    """
    import subprocess

    if not arguments:
        return "empty hook command"
    probe = json.dumps(
        {"hook_event_name": "SessionStart", "session_id": "jrbar-install-probe"}
    )
    try:
        result = subprocess.run(
            arguments,
            input=probe,
            capture_output=True,
            text=True,
            timeout=30,
            env=env,
        )
    except FileNotFoundError:
        return f"interpreter not found: {arguments[0]}"
    except subprocess.TimeoutExpired:
        return "hook command timed out"
    except OSError as exc:
        return f"hook command could not run: {exc}"
    if result.returncode != 0:
        detail = (result.stderr or result.stdout or "").strip().splitlines()
        return f"hook command exited {result.returncode}: {detail[-1] if detail else 'no output'}"
    return None


def opencode_plugin_source(
    log_path: Path,
    python_executable: str | None = None,
) -> str:
    return opencode_plugin_source_for_arguments(
        hook_command_arguments("opencode", log_path, python_executable)
    )


def _read_opencode_plugin_source(
    plugin_path: Path,
) -> tuple[str, tuple[int, int]] | None:
    try:
        return read_private_text_with_identity(
            plugin_path,
            tighten=False,
            max_bytes=32 * 1024,
        )
    except FileNotFoundError:
        return None


def install_opencode_plugin(
    log_path: Path | None = None,
    plugin_path: Path | None = None,
    dry_run: bool = False,
    python_executable: str | None = None,
) -> InstallResult:
    """Install only JR-Bar's global OpenCode plugin, without touching config."""
    plugin = plugin_path or default_opencode_plugin_path()
    target_log = (log_path or detect_log_path("opencode")).expanduser()
    source = opencode_plugin_source(target_log, python_executable)
    if dry_run and not plugin.parent.exists():
        current = None
        plugin_leaf = None
    else:
        _prepare_install_parent(plugin)
        plugin_leaf = _validate_install_leaf(plugin, max_bytes=32 * 1024)
        current = None if plugin_leaf.contents is None else plugin_leaf.contents.decode("utf-8")
    if current is not None and current != source and managed_opencode_plugin_log_path(current) is None:
        raise OSError(f"refusing to replace unowned OpenCode plugin: {plugin}")
    changed = current != source
    if changed and not dry_run:
        if plugin_leaf is None:
            raise OSError("OpenCode plugin validation was not retained")
        _transactional_provider_publish(
            config_leaf=plugin_leaf,
            target_log=target_log,
            writes={plugin: source},
            preserve_config_metadata=False,
        )
    elif not dry_run:
        _prepare_install_parent(target_log)
        log_leaf = _validate_install_marker(target_log)
        with PrivateWriteTransaction() as transaction:
            transaction.ensure_empty_file(
                target_log,
                expected_identity=log_leaf.identity,
                expected_parent_identity=log_leaf.parent_identity,
            )
    legacy_plugin = legacy_opencode_plugin_path() if plugin_path is None else plugin.with_name("sidepulse.js")
    if _remove_managed_opencode_plugin(legacy_plugin, dry_run=dry_run):
        changed = True
    return InstallResult("opencode", plugin, target_log, changed, None, dry_run)


def _remove_managed_opencode_plugin(plugin: Path, *, dry_run: bool) -> bool:
    """Delete an OpenCode plugin file only when it is provably ours."""
    try:
        read_result = _read_opencode_plugin_source(plugin)
    except (OSError, UnicodeError):
        return False
    if read_result is None:
        return False
    current, expected_identity = read_result
    if managed_opencode_plugin_log_path(current) is None and not legacy_opencode_plugin_is_ours(current):
        return False
    if dry_run:
        return True
    return unlink_private_file_if_unchanged(plugin, expected_identity=expected_identity)


def uninstall_opencode_plugin(
    log_path: Path | None = None,
    plugin_path: Path | None = None,
    dry_run: bool = False,
) -> InstallResult:
    """Remove only an exact JR-Bar-managed OpenCode plugin file."""
    plugin = plugin_path or default_opencode_plugin_path()
    target_log = (log_path or detect_log_path("opencode")).expanduser()
    legacy_plugin = legacy_opencode_plugin_path() if plugin_path is None else plugin.with_name("sidepulse.js")
    legacy_removed = _remove_managed_opencode_plugin(legacy_plugin, dry_run=dry_run)
    read_result = _read_opencode_plugin_source(plugin)
    if read_result is None:
        return InstallResult("opencode", plugin, target_log, legacy_removed, None, dry_run)
    current, expected_identity = read_result
    if managed_opencode_plugin_log_path(current) is None:
        raise OSError(f"refusing to remove unowned OpenCode plugin: {plugin}")
    if not dry_run:
        if not unlink_private_file_if_unchanged(plugin, expected_identity=expected_identity):
            return InstallResult("opencode", plugin, target_log, legacy_removed, None, dry_run)
    return InstallResult("opencode", plugin, target_log, True, None, dry_run)


# Antigravity documents its hook loop as synchronous and blocking, so this is
# a ceiling on how long a wedged filesystem may stall the user's agent. Ours
# only appends one JSON line.
ANTIGRAVITY_HOOK_TIMEOUT_SECONDS = 10


def antigravity_hook_command(
    canonical_event: str,
    log_path: Path,
    python_executable: str | None = None,
) -> str:
    """The shell command registered for one Antigravity hooks.json event.

    Three things this command does that a bare hook invocation cannot, each
    forced by Antigravity's own contract:

    1. It stamps the canonical event name on. Antigravity's payload says which
       conversation and which step, but never which hook fired, so the name has
       to come from the registration site -- the same job the OpenClaw handler
       and the OpenCode plugin do for their gateways.
    2. It sends JR-Bar's own output to /dev/null and prints `{}` itself.
       Antigravity feeds a command hook's stdout back into the agent, and every
       event we register documents `{}` (or an absent decision) as the no-op
       result. Without this, JR-Bar could put text into a user's session.
    3. It always exits 0. A hook error is reported to the agent, so a broken
       status bar must not become the agent's problem.

    `-m sidepulse.hook_client`, not a baked path into site-packages: the path
    form stops existing the moment the package is moved, symlinked or installed
    editable, while `import jrbar` keeps working -- which is how every
    registered hook once died at once.
    """
    if canonical_event not in ANTIGRAVITY_CANONICAL_EVENTS.values():
        raise ValueError(f"Unsupported Antigravity hook event: {canonical_event}")
    forward = " ".join(
        shlex.quote(argument)
        for argument in hook_command_arguments("antigravity", log_path, python_executable)
    )
    return _wrap_antigravity_command(canonical_event, forward)


def _wrap_antigravity_command(canonical_event: str, forward: str) -> str:
    envelope = (
        f"{{{json.dumps('hook_event_name')}:{json.dumps(canonical_event)},"
        f"{json.dumps(ANTIGRAVITY_ENVELOPE_KEY)}:%s}}"
    )
    # `${payload:-null}` keeps the envelope valid JSON even when Antigravity
    # hands the hook nothing at all; the payload is printf's ARGUMENT, never
    # its format, so it cannot be read as format directives.
    return (
        f"payload=\"$(cat)\"; printf {shlex.quote(envelope)} \"${{payload:-null}}\""
        f" | {forward} >/dev/null 2>&1; printf '{{}}'"
    )


def _antigravity_handler(command: str) -> dict[str, Any]:
    return {
        "type": "command",
        "command": command,
        "timeout": ANTIGRAVITY_HOOK_TIMEOUT_SECONDS,
    }


def _antigravity_entry(
    target_log: Path,
    python_executable: str | None,
) -> dict[str, Any]:
    entry: dict[str, Any] = {"enabled": True}
    for event_name in ANTIGRAVITY_EVENTS:
        handler = _antigravity_handler(
            antigravity_hook_command(
                ANTIGRAVITY_CANONICAL_EVENTS[event_name],
                target_log,
                python_executable,
            )
        )
        entry[event_name] = (
            [{"matcher": "*", "hooks": [handler]}]
            if event_name in ANTIGRAVITY_GROUPED_EVENTS
            else [handler]
        )
    return entry


def _antigravity_entry_is_ours(entry: Any) -> bool:
    """True only when every command under our named hook is JR-Bar's own."""
    if not isinstance(entry, dict):
        return False
    commands: list[tuple[str, str]] = []
    for event_name, entries in entry.items():
        if event_name == "enabled" or not isinstance(entries, list):
            continue
        for candidate in entries:
            if not isinstance(candidate, dict):
                return False
            grouped = candidate.get("hooks")
            handlers = grouped if isinstance(grouped, list) else [candidate]
            for handler in handlers:
                if not isinstance(handler, dict):
                    return False
                command = handler.get("command")
                if not isinstance(command, str):
                    return False
                commands.append((event_name, command))
    return bool(commands) and all(
        _antigravity_command_is_ours(event, command) for event, command in commands
    )


def _antigravity_command_is_ours(event: str, command: str) -> bool:
    if _registered_hook_log(command, "antigravity") is not None:
        return True
    canonical_event = ANTIGRAVITY_CANONICAL_EVENTS.get(event)
    suffix = " >/dev/null 2>&1; printf '{}'"
    _, separator, remainder = command.partition(" | ")
    forward = remainder.removesuffix(suffix)
    return bool(
        canonical_event and separator and command == _wrap_antigravity_command(canonical_event, forward)
        and _registered_hook_log(forward, "antigravity") is not None
    )


def install_antigravity_hooks(
    log_path: Path | None = None,
    config_path: Path | None = None,
    dry_run: bool = False,
    python_executable: str | None = None,
    preserve_activation: bool = False,
) -> InstallResult:
    """Claim one named hook in ~/.gemini/config/hooks.json.

    hooks.json is keyed by hook NAME rather than by event, and it is a shared
    user-level file: other tools' named hooks, and any key we do not own, are
    left byte-identical.
    """
    config = config_path or default_antigravity_config_path()
    target_log = (log_path or detect_log_path("antigravity")).expanduser()
    config_leaf = _validated_optional_config(config, dry_run=dry_run)
    data = _strict_json_object(_decode_config(config_leaf), path=config)

    original = json.dumps(data, sort_keys=True)
    existing = data.get(ANTIGRAVITY_HOOK_NAME)
    if existing is not None and not _antigravity_entry_is_ours(existing):
        raise OSError(f"refusing to replace unowned Antigravity hook: {config}")
    replacement = _antigravity_entry(target_log, python_executable)
    if preserve_activation and isinstance(existing, dict) and existing.get("enabled") is False:
        replacement["enabled"] = False
    data[ANTIGRAVITY_HOOK_NAME] = replacement
    legacy_entry = data.get(LEGACY_ANTIGRAVITY_HOOK_NAME)
    if legacy_entry is not None and _antigravity_entry_is_ours(legacy_entry):
        data.pop(LEGACY_ANTIGRAVITY_HOOK_NAME, None)

    changed = json.dumps(data, sort_keys=True) != original
    backup = None
    if changed and not dry_run:
        backup = _transactional_provider_publish(
            config_leaf=config_leaf,
            target_log=target_log,
            writes={config: _json_config_text(data, config_leaf)},
            remember_config=True,
        )

    return InstallResult("antigravity", config, target_log, changed, backup, dry_run)


def uninstall_antigravity_hooks(
    log_path: Path | None = None,
    config_path: Path | None = None,
    dry_run: bool = False,
) -> InstallResult:
    config = config_path or default_antigravity_config_path()
    target_log = (log_path or detect_log_path("antigravity")).expanduser()
    config_leaf = _validated_optional_config(config, dry_run=True)
    data = _strict_json_object(_decode_config(config_leaf), path=config)

    original = json.dumps(data, sort_keys=True)
    entry = data.get(ANTIGRAVITY_HOOK_NAME)
    if entry is not None and not _antigravity_entry_is_ours(entry):
        raise OSError(f"refusing to remove unowned Antigravity hook: {config}")
    data.pop(ANTIGRAVITY_HOOK_NAME, None)
    legacy_entry = data.get(LEGACY_ANTIGRAVITY_HOOK_NAME)
    if legacy_entry is not None and _antigravity_entry_is_ours(legacy_entry):
        data.pop(LEGACY_ANTIGRAVITY_HOOK_NAME, None)

    changed = json.dumps(data, sort_keys=True) != original
    backup = None
    if changed and not dry_run:
        backup = _publish_uninstall(config_leaf, _json_config_text(data, config_leaf))

    return InstallResult("antigravity", config, target_log, changed, backup, dry_run)


def uninstall_codex_hooks(
    log_path: Path | None = None,
    config_path: Path | None = None,
    dry_run: bool = False,
) -> InstallResult:
    config = config_path or default_codex_config_path()
    target_log = (log_path or detect_log_path("codex")).expanduser()
    config_leaf = _validated_optional_config(config, dry_run=True)
    original = _decode_config(config_leaf)

    text = strip_managed_block(original)
    new_text = remove_codex_hook_blocks_for_log(text, target_log)
    new_text = _edit_codex_hook_state(text, new_text, config)
    if new_text != original:
        tomllib.loads(new_text)
    changed = new_text != original

    backup = None
    if changed and not dry_run:
        backup = _publish_uninstall(config_leaf, new_text)

    return InstallResult("codex", config, target_log, changed, backup, dry_run)


def uninstall_claude_hooks(
    log_path: Path | None = None,
    config_path: Path | None = None,
    dry_run: bool = False,
) -> InstallResult:
    config = config_path or default_claude_config_path()
    target_log = (log_path or detect_log_path("claude")).expanduser()

    config_leaf = _validated_optional_config(config, dry_run=True)
    data = _strict_json_object(_decode_config(config_leaf), path=config)

    original = json.dumps(data, sort_keys=True)
    hooks = data.get("hooks")
    if isinstance(hooks, dict):
        for event_name in list(hooks):
            entries = hooks.get(event_name)
            if event_name not in CLAUDE_EVENTS or not isinstance(entries, list):
                continue

            cleaned = remove_claude_hooks_for_log(entries, target_log)
            if cleaned:
                hooks[event_name] = cleaned
            else:
                hooks.pop(event_name, None)

        if not hooks:
            data.pop("hooks", None)

    changed = json.dumps(data, sort_keys=True) != original
    backup = None
    if changed and not dry_run:
        backup = _publish_uninstall(config_leaf, _json_config_text(data, config_leaf))

    return InstallResult("claude", config, target_log, changed, backup, dry_run)


def uninstall_grok_hooks(
    log_path: Path | None = None,
    config_path: Path | None = None,
    dry_run: bool = False,
) -> InstallResult:
    config = config_path or default_grok_hook_config_path()
    target_log = (log_path or detect_log_path("grok")).expanduser()
    config_leaf = _validated_optional_config(config, dry_run=True)
    data = _strict_json_object(_decode_config(config_leaf), path=config)

    original = json.dumps(data, sort_keys=True)
    hooks = data.get("hooks")
    if isinstance(hooks, dict):
        for event_name in list(hooks):
            entries = hooks.get(event_name)
            if event_name not in GROK_EVENTS or not isinstance(entries, list):
                continue

            cleaned = remove_json_command_hooks_for_log(entries, target_log, "grok")
            if cleaned:
                hooks[event_name] = cleaned
            else:
                hooks.pop(event_name, None)

        if not hooks:
            data.pop("hooks", None)

    changed = json.dumps(data, sort_keys=True) != original
    backup = None
    if changed and not dry_run:
        backup = _publish_uninstall(config_leaf, _json_config_text(data, config_leaf) if data else None)

    return InstallResult("grok", config, target_log, changed, backup, dry_run)


def uninstall_devin_hooks(
    log_path: Path | None = None,
    config_path: Path | None = None,
    dry_run: bool = False,
) -> InstallResult:
    config = config_path or default_devin_config_path()
    target_log = (log_path or detect_log_path("devin")).expanduser()
    config_leaf = _validated_optional_config(config, dry_run=True)
    data = _strict_json_object(_decode_config(config_leaf), path=config)

    original = json.dumps(data, sort_keys=True)
    hooks = data.get("hooks")
    if isinstance(hooks, dict):
        for event_name in list(hooks):
            entries = hooks.get(event_name)
            if event_name not in DEVIN_EVENTS or not isinstance(entries, list):
                continue

            cleaned = remove_json_command_hooks_for_log(entries, target_log, "devin")
            if cleaned:
                hooks[event_name] = cleaned
            else:
                hooks.pop(event_name, None)

        if not hooks:
            data.pop("hooks", None)

    changed = json.dumps(data, sort_keys=True) != original
    backup = None
    if changed and not dry_run:
        backup = _publish_uninstall(config_leaf, _json_config_text(data, config_leaf))

    return InstallResult("devin", config, target_log, changed, backup, dry_run)


INSTALLERS = {
    "codex": install_codex_hooks,
    "claude": install_claude_hooks,
    "devin": install_devin_hooks,
    "grok": install_grok_hooks,
    "cursor": install_cursor_hooks,
    "hermes": install_hermes_hooks,
    "openclaw": install_openclaw_hooks,
    "opencode": install_opencode_plugin,
    "antigravity": install_antigravity_hooks,
    "kiro": install_kiro_hooks,
    "pi": install_pi_extension,
    "gemini": install_gemini_hooks,
}

UNINSTALLERS = {
    "codex": uninstall_codex_hooks,
    "claude": uninstall_claude_hooks,
    "devin": uninstall_devin_hooks,
    "grok": uninstall_grok_hooks,
    "cursor": uninstall_cursor_hooks,
    "hermes": uninstall_hermes_hooks,
    "openclaw": uninstall_openclaw_hooks,
    "opencode": uninstall_opencode_plugin,
    "antigravity": uninstall_antigravity_hooks,
    "kiro": uninstall_kiro_hooks,
    "pi": uninstall_pi_extension,
    "gemini": uninstall_gemini_hooks,
}


class HookVerificationError(RuntimeError):
    """The hook command failed its pre-registration probe run."""


@contextmanager
def hook_mutation_lock(
    *, state_dir: Path | None = None, lock_path: Path | None = None,
    timeout: float = 5.0,
):
    path = Path(lock_path) if lock_path is not None else Path(state_dir or default_state_dir()) / "hooks.lock"
    ensure_private_directory(path.parent)
    flags = os.O_RDWR | os.O_CREAT
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    if hasattr(os, "O_CLOEXEC"):
        flags |= os.O_CLOEXEC
    descriptor = os.open(path, flags, 0o600)
    try:
        info = os.fstat(descriptor)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_nlink != 1:
            raise OSError(f"refusing unsafe hook lock: {path}")
        os.fchmod(descriptor, 0o600)
        deadline = time.monotonic() + max(0.0, timeout)
        while True:
            try:
                fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise TimeoutError(f"hook mutation lock timed out: {path}")
                time.sleep(0.01)
        yield
    finally:
        try:
            fcntl.flock(descriptor, fcntl.LOCK_UN)
        finally:
            os.close(descriptor)


def _probe_registration_command(provider: str, python_executable: str | None) -> None:
    """Run the exact command once against a scratch log before writing it.

    This is the gate verify_hook_command was written for (wired
    2026-08-26): a registered hook that cannot run does not degrade a
    feature -- it blocks every prompt in every session for that agent.
    The scratch log keeps the probe's fake session out of the provider's
    log, and the compiled shim is also given a scratch state dir, so its
    fake SessionStart reaches neither the live daemon's ingress nor the
    real spool.
    """
    import tempfile

    with tempfile.TemporaryDirectory(prefix="jrbar-hook-probe-") as scratch:
        arguments = hook_command_arguments(
            provider,
            Path(scratch) / "probe.jsonl",
            python_executable,
        )
        # The Python client probes both XDG state and HOME's fallback;
        # the shim uses JRBAR_STATE_DIR. Isolate all three so a synthetic
        # SessionStart can never reach the installed daemon or its spool.
        env = {
            **os.environ,
            "JRBAR_STATE_DIR": scratch,
            "XDG_STATE_HOME": str(Path(scratch) / "state"),
            "XDG_CONFIG_HOME": str(Path(scratch) / "config"),
            "XDG_CACHE_HOME": str(Path(scratch) / "cache"),
            "HOME": scratch,
        }
        error = verify_hook_command(arguments, env=env)
    if error is not None:
        raise HookVerificationError(
            f"refusing to register {provider} hooks -- the command does not "
            f"run: {error}"
        )


def _install_provider_hooks_unlocked(provider: str, **kwargs: Any) -> InstallResult:
    if not kwargs.get("dry_run"):
        _probe_registration_command(provider, kwargs.get("python_executable"))
    return INSTALLERS[provider](**kwargs)


def _uninstall_provider_hooks_unlocked(provider: str, **kwargs: Any) -> InstallResult:
    return UNINSTALLERS[provider](**kwargs)


def _mutation_state_dir(kwargs: dict[str, Any]) -> Path:
    if kwargs.get("state_dir") is not None:
        return Path(kwargs.pop("state_dir"))
    if kwargs.get("log_path") is not None:
        return Path(kwargs["log_path"]).expanduser().parent
    return default_state_dir()


def install_provider_hooks(provider: str, **kwargs: Any) -> InstallResult:
    state_dir = _mutation_state_dir(kwargs)
    timeout = float(kwargs.pop("lock_timeout", 5.0))
    if kwargs.get("dry_run"):
        return _install_provider_hooks_unlocked(provider, **kwargs)
    with hook_mutation_lock(state_dir=state_dir, timeout=timeout):
        return _install_provider_hooks_unlocked(provider, **kwargs)


def uninstall_provider_hooks(provider: str, **kwargs: Any) -> InstallResult:
    state_dir = _mutation_state_dir(kwargs)
    timeout = float(kwargs.pop("lock_timeout", 5.0))
    if kwargs.get("dry_run"):
        return _uninstall_provider_hooks_unlocked(provider, **kwargs)
    with hook_mutation_lock(state_dir=state_dir, timeout=timeout):
        purge_legacy_hook_state(state_dir)
        config = kwargs.get("config_path") or kwargs.get("plugin_path") or PROVIDER_REGISTRY[provider].config_path(None)
        _purge_provider_backups(provider, Path(config))
        return _uninstall_provider_hooks_unlocked(provider, **kwargs)


def refresh_managed_hooks(
    *, home: Path | None = None, state_dir: Path | None = None,
    dry_run: bool = False, python_executable: str | None = None,
    lock_timeout: float = 5.0,
) -> dict[str, InstallResult | Exception]:
    directory = Path(state_dir or default_state_dir(home))

    def refresh() -> dict[str, InstallResult | Exception]:
        results: dict[str, InstallResult | Exception] = {}
        for provider, spec in sorted(PROVIDER_REGISTRY.items()):
            try:
                detected = spec.detector(home)
            except Exception as exc:
                results[provider] = exc
                continue
            if not detected.managed:
                continue
            if len(detected.log_paths) > 1:
                results[provider] = ValueError(
                    f"ambiguous managed hook log paths for {provider}"
                )
                continue
            target_log = detected.log_paths[0] if detected.log_paths else default_log_path(provider, home)
            kwargs: dict[str, Any] = {
                "log_path": target_log,
                "dry_run": dry_run,
                "python_executable": python_executable,
            }
            path_key = _refresh_path_argument(provider)
            kwargs[path_key] = spec.config_path(home)
            if provider in {"codex", "claude", "openclaw", "antigravity", "gemini"}:
                kwargs["preserve_activation"] = True
            try:
                results[provider] = _install_provider_hooks_unlocked(provider, **kwargs)
            except Exception as exc:
                results[provider] = exc
        return results

    if dry_run:
        return refresh()
    with hook_mutation_lock(state_dir=directory, timeout=lock_timeout):
        return refresh()


def _refresh_path_argument(provider: str) -> str:
    if provider == "opencode":
        return "plugin_path"
    return "config_path"


def hook_command(
    provider: str,
    log_path: Path,
    python_executable: str | None = None,
) -> str:
    return " ".join(
        shlex.quote(argument)
        for argument in hook_command_arguments(provider, log_path, python_executable)
    )


def grok_hook_entry(event_name: str, command: str) -> dict[str, Any]:
    entry: dict[str, Any] = {"hooks": [{"type": "command", "command": command}]}
    if event_name in {"PreToolUse", "PostToolUse", "PostToolUseFailure", "PermissionDenied", "Notification"}:
        entry["matcher"] = "*"
    return entry


def codex_hook_block(
    log_path: Path,
    python_executable: str | None = None,
) -> str:
    command = hook_command("codex", log_path, python_executable)
    decide_command = decide_hook_command("codex", log_path, python_executable)
    lines = [
        MANAGED_START,
        "# Provider-neutral status collection. Do not edit inside this block.",
    ]
    for event_name in CODEX_EVENTS:
        decides = event_name in DECIDE_HOOK_EVENTS and decide_command != command
        entry = [
            f"[[hooks.{event_name}]]",
            'matcher = "*"',
            f"[[hooks.{event_name}.hooks]]",
            'type = "command"',
            f"command = '''{decide_command if decides else command}'''",
        ]
        if event_name in {"SessionEnd", "Interrupt"}:
            # Codex runs these during teardown with a one-second default
            # and a three-second cap. Ask for the cap: a cold interpreter
            # must still land the record before the process is gone.
            entry.append("timeout = 3")
        if decides:
            entry.append(f"timeout = {DECIDE_HOOK_TIMEOUT_SECONDS}")
            entry.append(f'statusMessage = "{CODEX_DECIDE_STATUS_MESSAGE}"')
        entry.append("")
        lines.extend(entry)
    lines.append(MANAGED_END)
    return "\n".join(lines) + "\n"


def should_refresh_codex_hook_trust(config: Path, explicit_config: Path | None) -> bool:
    default_config = default_codex_config_path()
    try:
        return config.expanduser().resolve() == default_config.expanduser().resolve()
    except OSError:
        return explicit_config is None


def resolve_codex_hook_trust(
    config_path: Path,
    cwd: Path | None = None,
    timeout_seconds: float = 8.0,
) -> CodexHookTrust:
    """Ask Codex for the hook's current hash, and say what came back.

    ``resolve_codex_hook_hashes`` answers the same question with a dict,
    and an empty dict is the same value for "no Codex binary exists",
    "the app-server never answered" and "it answered without our hook".
    The install path treated all three as "nothing to do", which is how
    an install could report success and leave a hook Codex will not run.
    """
    # Codex's trust hash is a pure function of the hook's config identity
    # (see codex_hook_trust). Compute it locally first: it is instant,
    # works while Codex is busy, and needs no app-server round trip. The
    # RPC remains the fallback for a config shape the local model does
    # not understand.
    local = local_codex_hook_hashes(config_path)
    if local:
        return CodexHookTrust(CodexHookTrustStatus.TRUSTED, local)
    if codex_cli_path() is None:
        return CodexHookTrust(CodexHookTrustStatus.CLI_NOT_FOUND)
    hashes = resolve_codex_hook_hashes(config_path, cwd, timeout_seconds)
    if not hashes:
        return CodexHookTrust(CodexHookTrustStatus.NOT_CONFIRMED)
    return CodexHookTrust(CodexHookTrustStatus.TRUSTED, dict(hashes))


def local_codex_hook_hashes(config_path: Path) -> dict[str, str]:
    from .codex_hook_trust import trusted_hashes_for_config

    try:
        text = read_private_text(config_path.expanduser(), tighten=False)
    except (OSError, ValueError):
        return {}

    def is_ours(command: str) -> bool:
        try:
            parts = shlex.split(command)
        except ValueError:
            return False
        return _is_jrbar_hook_invocation(parts)

    return trusted_hashes_for_config(text, config_path.expanduser(), is_ours=is_ours)


def resolve_codex_hook_hashes(
    config_path: Path,
    cwd: Path | None = None,
    timeout_seconds: float = 8.0,
) -> dict[str, str]:
    codex = codex_cli_path()
    if codex is None:
        return {}

    try:
        process = subprocess.Popen(
            [str(codex), "app-server", "--stdio"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            bufsize=1,
            cwd=str(cwd or Path.cwd()),
        )
    except OSError:
        return {}

    messages: queue.Queue[tuple[str, str]] = queue.Queue()

    def read_stream(name: str, stream: Any) -> None:
        for line in stream:
            messages.put((name, line.rstrip("\n")))

    for name, stream in (("out", process.stdout), ("err", process.stderr)):
        if stream is not None:
            threading.Thread(target=read_stream, args=(name, stream), daemon=True).start()

    def send(payload: dict[str, Any]) -> bool:
        if process.stdin is None:
            return False
        try:
            process.stdin.write(json.dumps(payload, separators=(",", ":")) + "\n")
            process.stdin.flush()
        except OSError:
            return False
        return True

    def wait_for_id(message_id: int) -> dict[str, Any] | None:
        deadline = time.monotonic() + timeout_seconds
        while time.monotonic() < deadline:
            try:
                name, line = messages.get(timeout=0.1)
            except queue.Empty:
                continue
            if name != "out":
                continue
            try:
                payload = json.loads(line)
            except json.JSONDecodeError:
                continue
            if payload.get("id") == message_id:
                return payload
        return None

    try:
        if not send(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "clientInfo": {"name": "jrbar", "version": "0"},
                    "capabilities": None,
                },
            }
        ):
            return {}
        wait_for_id(1)
        if not send(
            {
                "jsonrpc": "2.0",
                "id": 2,
                "method": "hooks/list",
                "params": {"cwds": [str(cwd or Path.cwd())]},
            }
        ):
            return {}
        response = wait_for_id(2)
    finally:
        process.terminate()
        try:
            process.wait(timeout=1)
        except subprocess.TimeoutExpired:
            process.kill()

    if not response:
        return {}

    try:
        hooks = response["result"]["data"][0]["hooks"]
    except (KeyError, IndexError, TypeError):
        return {}

    source_path = str(config_path.expanduser())
    trusted_hashes: dict[str, str] = {}
    for hook in hooks:
        if not isinstance(hook, dict):
            continue
        command = hook.get("command")
        current_hash = hook.get("currentHash")
        key = hook.get("key")
        if hook.get("sourcePath") != source_path:
            continue
        if not isinstance(command, str) or not (
            "hook_entry.py" in command
            or any(module in command for module in HOOK_CLIENT_MODULES)
        ):
            continue
        if not isinstance(current_hash, str) or not isinstance(key, str):
            continue
        trusted_hashes[key] = current_hash
    return trusted_hashes


def codex_cli_path() -> Path | None:
    env_path = os.environ.get("CODEX_CLI_PATH")
    candidates = [
        Path(env_path).expanduser() if env_path else None,
        Path("/Applications/ChatGPT.app/Contents/Resources/codex"),
        Path("/Applications/Codex.app/Contents/Resources/codex"),
        Path(shutil.which("codex")).expanduser() if shutil.which("codex") else None,
    ]
    for candidate in candidates:
        if candidate and candidate.exists():
            return candidate
    return None


def update_codex_trusted_hashes(text: str, trusted_hashes: dict[str, str]) -> str:
    if not trusted_hashes:
        return text

    result = _ensure_hooks_state_table(text)
    for key, trusted_hash in trusted_hashes.items():
        result = _set_codex_trusted_hash(result, key, trusted_hash)
    return result


def _ensure_hooks_state_table(text: str) -> str:
    lines = text.splitlines(keepends=True)
    if any(re.fullmatch(r"\[hooks\.state\][ \t]*(?:#.*)?", lines[index].strip())
           for index in _toml_top_level_lines(lines)):
        return text
    return _ensure_trailing_newline(text) + "\n[hooks.state]\n"


def _set_codex_trusted_hash(text: str, key: str, trusted_hash: str) -> str:
    header = f'[hooks.state."{toml_basic_string_escape(key)}"]'
    lines = text.splitlines(keepends=True)
    top_level = _toml_top_level_lines(lines)
    header_index = None
    for index in sorted(top_level):
        stripped = lines[index].strip()
        if stripped.startswith(header) and (not stripped[len(header):].strip()
                                           or stripped[len(header):].lstrip().startswith("#")):
            header_index = index
            break

    if header_index is None:
        block = f'\n{header}\ntrusted_hash = "{toml_basic_string_escape(trusted_hash)}"\n'
        return _ensure_trailing_newline(text) + block

    end = _codex_table_end(header_index, _toml_tables(lines, top_level), len(lines))

    trusted_line = f'trusted_hash = "{toml_basic_string_escape(trusted_hash)}"\n'
    for index in range(header_index + 1, end):
        if index in top_level and re.match(r"\s*trusted_hash\s*=", lines[index]):
            lines[index] = trusted_line
            return "".join(lines)

    lines[header_index] = _ensure_trailing_newline(lines[header_index])
    lines.insert(header_index + 1, trusted_line)
    return "".join(lines)


def toml_basic_string_escape(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"')


def strip_managed_block(text: str) -> str:
    # Codex can write other tables between the markers. Only remove our markers here.
    lines = text.splitlines(keepends=True)
    top_level = _toml_top_level_lines(lines)
    kept = []
    for index, line in enumerate(lines):
        if index in top_level and line.strip() in MANAGED_MARKERS:
            continue
        if index in top_level and index - 1 in top_level and lines[index - 1].strip() in {
            MANAGED_START, LEGACY_MANAGED_START,
        }:
            if line.strip() == "# Provider-neutral status collection. Do not edit inside this block.":
                continue
        kept.append(line)
    return "".join(kept)


_CODEX_TABLE_LINE = re.compile(r"^[ \t]*\[.*\][ \t]*(?:#.*)?$")


def _toml_top_level_lines(lines: list[str]) -> set[int]:
    """Find lines where a table or comment can start outside a value."""
    top_level = set()
    quote = ""
    depth = 0
    for index, line in enumerate(lines):
        if not quote and not depth:
            top_level.add(index)
        offset = 0
        while offset < len(line):
            char = line[offset]
            if quote:
                if quote[0] == '"' and char == "\\":
                    offset += 2
                    continue
                if line.startswith(quote, offset):
                    offset += len(quote)
                    if len(quote) == 3:
                        while offset < len(line) and line[offset] == quote[0]:
                            offset += 1
                    quote = ""
                    continue
            elif char == "#":
                break
            elif char in ('"', "'"):
                quote = char * 3 if line.startswith(char * 3, offset) else char
                offset += len(quote)
                continue
            elif char in "[{":
                depth += 1
            elif char in "]}":
                depth -= 1
            offset += 1
    return top_level


def _toml_tables(lines: list[str], top_level: set[int]) -> list[int]:
    return [index for index in sorted(top_level) if _CODEX_TABLE_LINE.fullmatch(lines[index].rstrip("\r\n"))]


def _codex_table_end(begin: int, tables: list[int], length: int) -> int:
    next_table = bisect_right(tables, begin)
    return tables[next_table] if next_table < len(tables) else length


def _is_codex_hook_command(command: object) -> bool:
    return _registered_hook_log(command, "codex", allow_legacy_default_log=True) is not None


def _codex_chunk(lines: list[str], first: int, end: int, top_level: set[int]) -> tuple[str, str]:
    # Standalone comments and blank lines at the end can describe the next table.
    last = end
    while (
        last > first + 1 and last - 1 in top_level
        and (not lines[last - 1].strip() or lines[last - 1].lstrip().startswith("#"))
    ):
        last -= 1
    return "".join(lines[first:last]), "".join(lines[last:end])


def remove_codex_hook_blocks_for_log(text: str, _log_path: Path) -> str:
    lines = text.splitlines(keepends=True)
    top_level = _toml_top_level_lines(lines)
    tables = _toml_tables(lines, top_level)
    out = []
    index = 0
    while index < len(lines):
        match = re.fullmatch(r"\s*\[\[hooks\.([A-Za-z0-9_]+)\]\][ \t]*(?:#.*)?", lines[index].rstrip("\r\n"))
        if index not in top_level or match is None or match[1] not in CODEX_EVENTS:
            out.append(lines[index])
            index += 1
            continue
        event = match[1]
        end = _codex_table_end(index, tables, len(lines))
        group, after_group = _codex_chunk(lines, index, end, top_level)
        index = end
        kept = []
        removed = False
        nested = re.compile(rf"\s*\[\[hooks\.{re.escape(event)}\.hooks\]\][ \t]*(?:#.*)?")
        while index < len(lines) and nested.fullmatch(lines[index].rstrip("\r\n")):
            end = _codex_table_end(index, tables, len(lines))
            handler, tail = _codex_chunk(lines, index, end, top_level)
            record = tomllib.loads(handler)["hooks"][event]["hooks"][0]
            if _is_codex_hook_command(record.get("command")):
                removed = True
                kept.append((False, tail))
            else:
                kept.append((True, handler + tail))
            index = end
        if not removed or any(foreign for foreign, _ in kept):
            out.append(group)
        out.append(after_group)
        out.extend(chunk for _, chunk in kept)
    return "".join(out)


def _edit_codex_hook_state(original: str, text: str, config: Path) -> str:
    from .codex_hook_trust import trusted_hashes_for_config

    owned = trusted_hashes_for_config(original, config, is_ours=_is_codex_hook_command)
    if not owned:
        return text
    document = tomllib.loads(original)
    state = document.get("hooks", {}).get("state")
    if not isinstance(state, dict):
        return text
    old_hashes = trusted_hashes_for_config(original, config, is_ours=lambda _command: True)
    surviving_hashes = trusted_hashes_for_config(text, config, is_ours=lambda _command: True)
    owned_digests = {digest for digest in owned.values()}
    prefixes = {key.rsplit(":", 2)[0] for key in owned}
    keys = set()
    for key, entry in state.items():
        if not isinstance(entry, dict) or key.rsplit(":", 2)[0] not in prefixes:
            continue
        digest = entry.get("trusted_hash")
        if not isinstance(digest, str) or digest not in owned_digests or surviving_hashes.get(key) == digest:
            continue
        if key in owned or old_hashes.get(key) != digest:
            keys.add(key)
    def state_header(key: str) -> str:
        return f'[hooks.state."{toml_basic_string_escape(key)}"]'

    headers = {state_header(key) for key in keys}
    # The indexes are part of Codex's trust key. Removing a preceding
    # JR-Bar command must not strand a surviving command's approval.
    previous = defaultdict(deque)
    for key, digest in old_hashes.items():
        if key not in owned:
            previous[(key.rsplit(":", 3)[1], digest)].append(key)
    moves = {}
    for key, digest in surviving_hashes.items():
        candidates = previous[(key.rsplit(":", 3)[1], digest)]
        if candidates:
            old = candidates.popleft()
            if old != key and isinstance(state.get(old), dict) and state[old].get("trusted_hash") == digest:
                moves[old] = key
    renamed = {
        state_header(old): state_header(key)
        for old, key in moves.items()
        if key not in state or key in keys or key in moves
    }
    if keys == state.keys():
        headers.add("[hooks.state]")
    lines = text.splitlines(keepends=True)
    top_level = _toml_top_level_lines(lines)
    tables = _toml_tables(lines, top_level)
    out = []
    index = 0
    while index < len(lines):
        header = lines[index].strip()
        if index in top_level and header in headers:
            end = _codex_table_end(index, tables, len(lines))
            _, tail = _codex_chunk(lines, index, end, top_level)
            out.append(tail)
            index = end
        else:
            if index in top_level and header in renamed:
                out.append(lines[index].replace(header, renamed[header], 1))
            else:
                out.append(lines[index])
            index += 1
    return "".join(out)


def is_pristine_codex_hook_install(text: str, block: str, log_path: Path) -> bool:
    if ensure_codex_hooks_feature(text) != text or text.count(block) != 1:
        return False
    unmanaged_text = text.replace(block, "", 1)
    return remove_codex_hook_blocks_for_log(unmanaged_text, log_path) == unmanaged_text


def remove_claude_hooks_for_log(entries: list[Any], log_path: Path) -> list[dict[str, Any]]:
    return remove_json_command_hooks_for_log(entries, log_path, "claude")


def remove_json_command_hooks_for_log(
    entries: list[Any],
    log_path: Path,
    provider: str,
) -> list[Any]:
    cleaned_entries: list[Any] = []
    for entry in entries:
        hooks = entry.get("hooks") if isinstance(entry, dict) else None
        if not isinstance(hooks, list) or not hooks:
            cleaned_entries.append(entry)
            continue
        cleaned_hooks = []
        for hook in hooks:
            command = hook.get("command") if isinstance(hook, dict) else None
            if is_jrbar_json_hook_command(command, log_path, provider) or _is_legacy_managed_command(
                command, provider
            ):
                continue
            cleaned_hooks.append(hook)
        if cleaned_hooks:
            kept = dict(entry)
            kept["hooks"] = cleaned_hooks
            cleaned_entries.append(kept)
    return cleaned_entries


def _registered_hook_log(
    command: object, provider: str, *, allow_legacy_default_log: bool = False,
) -> str | None:
    """Recognize the complete invocation written by a hook installer."""
    if not isinstance(command, str):
        return None
    try:
        lexer = shlex.shlex(command, posix=True, punctuation_chars=True)
        lexer.whitespace_split = True
        lexer.commenters = ""
        arguments = list(lexer)
    except ValueError:
        return None
    if arguments and arguments[-1] in {"--decide", "--emit-empty-json"}:
        arguments.pop()
    if len(arguments) >= 5 and arguments[-4:-1] == ["--provider", provider, "--log"]:
        prefix, log = arguments[:-4], arguments[-1]
        if not log or log in {"|", "&&", "||", ";"}:
            return None
    elif allow_legacy_default_log and len(arguments) >= 4 and arguments[-2:] == ["--provider", provider]:
        prefix, log = arguments[:-2], ""
    else:
        return None
    stage = _jrbar_hook_stage(arguments)
    legacy_script = (
        len(prefix) == 2 and Path(prefix[0]).name.startswith("python")
        and Path(prefix[1]).name == "hook_entry.py" and (prefix[1] == "hook_entry.py" or stage == arguments)
    )
    legacy_cli = len(prefix) == 2 and Path(prefix[0]).name == "sidepulse" and prefix[1] in {"hook-log", "hook-client"}
    if not log and not (legacy_script or legacy_cli):
        return None
    if stage != arguments and not (legacy_script or legacy_cli):
        return None
    if Path(prefix[0]).name == HOOK_SHIM_NAME:
        prefix_length = 1
    elif prefix[1:2] in (["-m"], ["agent-monitor"]):
        prefix_length = 3
    else:
        prefix_length = 2
    if len(prefix) != prefix_length:
        return None
    return log


def _is_legacy_managed_command(command: Any, provider: str) -> bool:
    log = _registered_hook_log(command, provider)
    return log is not None and is_legacy_log_path(Path(log))


def is_jrbar_json_hook_command(
    command: Any,
    log_path: Path,
    provider: str,
) -> bool:
    return _registered_hook_log(command, provider) == str(log_path.expanduser())


def ensure_codex_hooks_feature(text: str) -> str:
    document = tomllib.loads(text)
    features = document.get("features", {})
    if not isinstance(features, dict) or ("hooks" in features and type(features["hooks"]) is not bool):
        raise ValueError("Codex features.hooks must be a boolean. Set it to true and retry.")
    if features.get("hooks") is True:
        return text
    expected = {**document, "features": {**features, "hooks": True}}
    lines = text.splitlines(keepends=True)
    top_level = sorted(_toml_top_level_lines(lines))
    tables = _toml_tables(lines, set(top_level))
    features_index = next((index for index in tables if tomllib.loads(lines[index]) == {"features": {}}), None)

    def checked(candidate: str) -> str | None:
        try:
            return candidate if tomllib.loads(candidate) == expected else None
        except tomllib.TOMLDecodeError:
            return None

    def edited(start: int, end: int, value: str) -> str:
        return "".join(lines[:start]) + value + "".join(lines[end:])

    if features_index is None and "features" not in document:
        return _ensure_trailing_newline(text) + "\n[features]\nhooks = true\n"

    if features_index is not None:
        start = features_index + 1
        limit = _codex_table_end(features_index, tables, len(lines))
    else:
        start, limit = 0, tables[0] if tables else len(lines)

    if "hooks" not in features:
        assignment = "hooks = true\n" if features_index is not None else "features.hooks = true\n"
        before = "".join(lines[:limit])
        candidate = checked(_ensure_trailing_newline(before) + assignment + "".join(lines[limit:]))
        if candidate is not None:
            return candidate

    # Parse a single assignment at a time to find the feature declaration.
    # Validate the whole edit so a match in a string or comment cannot change it.
    boundaries = [index for index in top_level if start <= index < limit] + [limit]
    for first, last in pairwise(boundaries):
        statement = "".join(lines[first:last])
        try:
            entry = tomllib.loads(statement)
        except tomllib.TOMLDecodeError:
            continue
        if features_index is not None:
            if entry.get("hooks") is not False:
                continue
        elif not isinstance(entry.get("features"), dict):
            continue

        if features.get("hooks") is False:
            for match in re.finditer(r"\bfalse\b", statement):
                candidate = checked(edited(first, last, statement[:match.start()] + "true" + statement[match.end():]))
                if candidate is not None:
                    return candidate
        else:
            insertion = ", hooks = true" if entry["features"] else "hooks = true"
            for match in reversed(list(re.finditer(r"\}", statement))):
                candidate = checked(edited(first, last, statement[:match.start()] + insertion + statement[match.start():]))
                if candidate is not None:
                    return candidate
    raise ValueError("JR-Bar could not safely edit Codex features.hooks. Set it to true in config.toml and retry.")


def purge_config_backups(config: Path, *, dry_run: bool = False) -> list[Path]:
    if _existing_directory_kind(config.parent) is None:
        return []
    prefix = re.escape(config.name)
    generated = re.compile(rf"{prefix}\.bak\.\d{{8}}T\d{{6}}\.\d{{6}}Z\.\d+\.\d+\.[0-9a-f]{{32}}")
    backups = []
    for candidate in config.parent.glob(_backup_pattern(config.name)):
        if generated.fullmatch(candidate.name) is None:
            continue
        try:
            info = candidate.lstat()
        except FileNotFoundError:
            continue
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_nlink != 1:
            continue
        if dry_run or unlink_private_file_if_unchanged(candidate, expected_identity=(info.st_dev, info.st_ino)):
            backups.append(candidate)
    return sorted(backups)


def _purge_provider_backups(provider: str, config: Path) -> None:
    purge_config_backups(config)
    if provider in {"grok", "kiro"}:
        purge_config_backups(config.with_name("sidepulse.json"))


def purge_legacy_hook_state(state_dir: Path | None = None) -> None:
    """Remove the old full-config and status-line copies without reading them."""
    roots = {default_state_dir(), Path.home() / ".local/state/jrbar"}
    if state_dir is not None:
        roots.add(state_dir)
    for root in roots:
        statusline = root / "claude-statusline-backup.json"
        if (info := _existing_regular_kind(statusline)) is not None:
            unlink_private_file_if_unchanged(statusline, expected_identity=(info.st_dev, info.st_ino))
        directory = root / "hook-originals"
        if _existing_directory_kind(directory) is None:
            continue
        for path in directory.iterdir():
            if re.fullmatch(r"[a-f0-9]{64}\.json", path.name) and (info := _existing_regular_kind(path)) is not None:
                unlink_private_file_if_unchanged(path, expected_identity=(info.st_dev, info.st_ino))


def purge_legacy_hook_backups() -> None:
    purge_legacy_hook_state()
    for provider, spec in PROVIDER_REGISTRY.items():
        _purge_provider_backups(provider, spec.config_path(None))


def _existing_directory_kind(path: Path) -> os.stat_result | None:
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    if (
        stat.S_ISLNK(info.st_mode)
        or not stat.S_ISDIR(info.st_mode)
        or info.st_uid != os.getuid()
        or stat.S_IMODE(info.st_mode) & 0o022
    ):
        raise OSError(f"refusing non-directory hook path: {path}")
    return info


def _existing_regular_kind(path: Path) -> os.stat_result | None:
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    if (
        stat.S_ISLNK(info.st_mode)
        or not stat.S_ISREG(info.st_mode)
        or info.st_nlink != 1
        or info.st_uid != os.getuid()
        or stat.S_IMODE(info.st_mode) & 0o022
    ):
        raise OSError(f"refusing non-regular hook path: {path}")
    return info


def _remove_openclaw_handler(path: Path) -> None:
    """Remove JR-Bar's handler and metadata, even if a user added other files."""
    handler = _validated_optional_config(path / "handler.ts", dry_run=True)
    if not _decode_config(handler).startswith(("// Managed by JR-Bar", "// Managed by SidePulse")):
        raise OSError(f"refusing to remove a changed OpenClaw handler: {handler.path}")
    metadata = _validated_optional_config(path / "HOOK.md", dry_run=True)
    text = _decode_config(metadata)
    owned = [handler]
    if "Managed\nby JR-Bar" in text or "Managed\nby SidePulse" in text:
        owned.append(metadata)
    with PrivateWriteTransaction() as transaction:
        for leaf in owned:
            _require_original_leaf(transaction, leaf)
        for leaf in owned:
            transaction.remove(leaf.path)
    try:
        path.rmdir()
    except OSError as error:
        if error.errno not in {errno.ENOENT, errno.ENOTEMPTY}:
            raise


def _ensure_trailing_newline(text: str) -> str:
    return text if not text or text.endswith("\n") else text + "\n"
