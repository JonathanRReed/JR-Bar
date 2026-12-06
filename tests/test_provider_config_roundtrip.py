from __future__ import annotations

import sys
from pathlib import Path

import pytest

from jrbar.install import install_provider_hooks, uninstall_provider_hooks
from jrbar.providers import HOOK_PROVIDERS


@pytest.mark.parametrize("provider", HOOK_PROVIDERS)
@pytest.mark.parametrize("unusual", [False, True], ids=["typical", "unusual"])
def test_provider_round_trip_preserves_config_bytes(tmp_path: Path, provider: str, unusual: bool) -> None:
    dedicated = {
        "kiro": ("jrbar.json", "daily.json", b'{"name":"daily","tools":["read"]}'),
        "pi": ("jrbar.ts", "custom.ts", b"export default function custom() {}\r\n"),
        "opencode": ("jrbar.js", "custom.js", "export default { name: 'café' };\n".encode()),
    }
    if provider in dedicated:
        managed_name, foreign_name, foreign = dedicated[provider]
        config = tmp_path / managed_name
        user_config = tmp_path / foreign_name
        original = foreign if unusual else foreign.rstrip() + b"\n"
        user_config.write_bytes(original)
        keep_visible = original
    else:
        config = user_config = tmp_path / "config.json"
        if provider == "codex":
            config = user_config = tmp_path / "config.toml"
            keep_visible = b"model = 'synthetic'"
            original = keep_visible + (b"\r\n\r\n[features]\r\nfoo = true" if unusual else b"\n")
        elif provider == "hermes":
            config = user_config = tmp_path / "config.yaml"
            keep_visible = b"model: 'synthetic' # keep this comment"
            original = keep_visible + (b"\n\nhooks: {pre_tool_call: []}\n" if unusual else b"\n")
        else:
            keep_visible = ('"label"  : "café\\u0021"'.encode() if unusual else b'"label": "sample"')
            original = b"{\r\n\t" + keep_visible + b"\r\n}\r\n" if unusual else b"{\n  " + keep_visible + b"\n}\n"
        config.write_bytes(original)

    log_dir = tmp_path / "local-state"
    config_kwarg = "plugin_path" if provider == "opencode" else "config_path"
    options = {config_kwarg: config, "log_path": log_dir / f"{provider}.jsonl"}
    installed = install_provider_hooks(provider, **options, python_executable=sys.executable)
    assert installed.changed
    assert keep_visible in user_config.read_bytes()

    assert uninstall_provider_hooks(provider, **options).changed
    assert user_config.read_bytes() == original
    if config != user_config:
        assert not config.exists()
