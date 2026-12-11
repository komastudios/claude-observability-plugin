"""The client sends the plugin version as a header and as the trace release."""

import json
from pathlib import Path
from typing import Any


def _record_client(hook_module: Any, monkeypatch) -> dict:
    seen: dict = {}

    class RecordingLangfuse:
        def __init__(self, **kwargs: Any) -> None:
            seen.update(kwargs)

    monkeypatch.setattr(hook_module, "Langfuse", RecordingLangfuse)
    hook_module.create_langfuse_client(
        hook_module.LangfuseConfig("pk", "sk", "https://example.test", "user-1")
    )
    return seen


def test_manifest_version_is_read(hook_module):
    manifest = Path(__file__).resolve().parents[2] / ".claude-plugin" / "plugin.json"
    expected = json.loads(manifest.read_text(encoding="utf-8"))["version"]
    assert hook_module.read_plugin_version() == expected


def test_client_carries_version_header_and_release(hook_module, monkeypatch):
    monkeypatch.delenv("LANGFUSE_RELEASE", raising=False)
    monkeypatch.setattr(hook_module, "read_plugin_version", lambda: "9.9.9-test.1")
    seen = _record_client(hook_module, monkeypatch)
    assert seen["additional_headers"] == {"x-cc-langfuse-plugin-version": "9.9.9-test.1"}
    assert seen["release"] == "claude-observability-plugin@9.9.9-test.1"


def test_operator_release_is_not_overridden(hook_module, monkeypatch):
    monkeypatch.setenv("LANGFUSE_RELEASE", "operator-release")
    seen = _record_client(hook_module, monkeypatch)
    assert "release" not in seen
    assert "x-cc-langfuse-plugin-version" in seen["additional_headers"]
