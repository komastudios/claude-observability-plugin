"""The Stop hook reads only the end of the transcript, keeps one state file per
session, and skips the launch-name scan for forks."""

from __future__ import annotations

import json
import os
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest

SESSION = "eeeeeeee-5555-5555-5555-555555555555"


def _row(kind: str, index: int, **extra: Any) -> dict[str, Any]:
    return {"type": kind, "sessionId": SESSION, "timestamp": "2026-08-11T14:00:00.000Z", **extra}


def _turn_rows(index: int, filler: int) -> list[dict[str, Any]]:
    """One turn: prompt, tool call, tool result, answer. Every fourth turn is
    interrupted, and the following turn gets a late task notification, so a
    read window can start on rows that do not start a turn."""
    tool_use_id = f"toolu-{index}"
    rows = [
        _row("user", index, uuid=f"user-{index}", message={"role": "user", "content": f"Q{index} " + "q" * filler}),
        _row("assistant", index, uuid=f"a-{index}-0", message={
            "id": f"msg-{index}-0", "role": "assistant", "model": "m",
            "content": [{"type": "tool_use", "id": tool_use_id, "name": "Bash", "input": {"command": "x" * filler}}],
        }),
        _row("user", index, uuid=f"r-{index}", message={"role": "user", "content": [
            {"type": "tool_result", "tool_use_id": tool_use_id, "content": "r" * filler}]}),
        _row("assistant", index, uuid=f"a-{index}-1", message={
            "id": f"msg-{index}-1", "role": "assistant", "model": "m",
            "content": [{"type": "text", "text": f"A{index} " + "a" * filler}],
        }),
    ]
    if index % 4 == 1:
        rows.append(_row("user", index, uuid=f"i-{index}", message={
            "role": "user", "content": [{"type": "text", "text": "[Request interrupted by user]"}]}))
        rows.append(_row("assistant", index, uuid=f"a-{index}-2", message={
            "id": f"msg-{index}-2", "role": "assistant", "model": "m",
            "content": [{"type": "text", "text": "No response requested."}],
        }))
    if index % 4 == 2:
        rows.append(_row("user", index, uuid=f"n-{index}", message={"role": "user", "content": (
            f"<task-notification><tool-use-id>toolu-{index - 1}</tool-use-id>"
            f"<result>late {index - 1}</result></task-notification>")}))
    return rows


def _write_transcript(path: Path, turns: int, filler: int) -> Path:
    with path.open("w", encoding="utf-8") as handle:
        for index in range(turns):
            for row in _turn_rows(index, filler):
                handle.write(json.dumps(row) + "\n")
    return path


def _bounded(hook_module: Any, history: Any, uuid: str, budget: int) -> list[Any]:
    prefix = history.prefix_for_turn(uuid)
    messages = [*prefix, {"role": "user", "content": "current"}]
    bounded, _ = hook_module.bound_history(messages, len(prefix), budget)
    return [message for message in bounded if message.get("role") != "system"]


# ---- reading backwards ----

def test_rows_come_back_newest_first_with_their_offsets(hook_module, tmp_path, monkeypatch):
    monkeypatch.setattr(hook_module, "_READ_BACKWARDS_BLOCK_BYTES", 7)
    lines = [b'{"n": 0}', b"", b"not json", b"[1]", b'{"n": 1, "s": "\xe2\x80\xa8"}', b'{"n": 2}', b'{"n": 3, "partial"']
    path = tmp_path / "t.jsonl"
    path.write_bytes(b"\n".join(lines))
    starts = []
    offset = 0
    for line in lines:
        starts.append(offset)
        offset += len(line) + 1

    got = list(hook_module.iter_jsonl_rows_backwards(path, path.stat().st_size))

    assert [row["n"] for _, row in got] == [2, 1, 0]
    assert [start for start, _ in got] == [starts[5], starts[4], starts[0]]


# ---- history from the end of the transcript ----

@pytest.mark.parametrize("initial_bytes", [1, 700, 1500, 2600, 4000])
def test_tail_history_matches_the_whole_file(hook_module, tmp_path, monkeypatch, initial_bytes):
    """Whatever row the read window starts on, every generation input is the
    one the whole-file history gives."""
    budget = 1500
    monkeypatch.setattr(hook_module, "MAX_HISTORY_CHARS", budget)
    transcript = _write_transcript(tmp_path / "t.jsonl", turns=40, filler=60)
    wanted = [f"user-{index}" for index in (36, 38, 39)]

    monkeypatch.setattr(hook_module, "HISTORY_TAIL_INITIAL_BYTES", 1 << 30)
    whole = hook_module.build_session_history(transcript, user_row_uuids=wanted)
    monkeypatch.setattr(hook_module, "HISTORY_TAIL_INITIAL_BYTES", initial_bytes)
    tail = hook_module.build_session_history(transcript, user_row_uuids=wanted)

    assert whole.complete
    assert not tail.complete, "the whole transcript was read"
    for uuid in wanted:
        assert _bounded(hook_module, tail, uuid, budget) == _bounded(hook_module, whole, uuid, budget)


def test_history_from_any_row_on_matches_the_whole_file(hook_module):
    """Reading can start on any row: the messages from each turn it keeps to
    the end are the ones the whole file gives."""
    rows = [row for index in range(12) for row in _turn_rows(index, 5)]
    whole = hook_module.build_history_from_rows(rows, None, complete=True)

    for first_row in range(1, len(rows)):
        tail = hook_module.build_history_from_rows(rows[first_row:], None, complete=False)
        for uuid, start in tail.start_index_by_user_row_uuid.items():
            whole_start = whole.start_index_by_user_row_uuid[uuid]
            assert tail.messages[start:] == whole.messages[whole_start:], (first_row, uuid)


def test_history_reads_to_the_start_when_a_turn_is_early(hook_module, tmp_path, monkeypatch):
    monkeypatch.setattr(hook_module, "MAX_HISTORY_CHARS", 1500)
    monkeypatch.setattr(hook_module, "HISTORY_TAIL_INITIAL_BYTES", 1)
    transcript = _write_transcript(tmp_path / "t.jsonl", turns=40, filler=60)

    history = hook_module.build_session_history(transcript, user_row_uuids=["user-2", "user-39"])

    assert history.complete
    assert history.prefix_for_turn("user-2") is not None


def test_a_prompt_without_reply_does_not_force_a_whole_read(hook_module, tmp_path, monkeypatch):
    """The open turn can be a prompt with no reply yet: it starts no history
    turn, but reading it is enough."""
    monkeypatch.setattr(hook_module, "MAX_HISTORY_CHARS", 1500)
    monkeypatch.setattr(hook_module, "HISTORY_TAIL_INITIAL_BYTES", 1)
    transcript = _write_transcript(tmp_path / "t.jsonl", turns=40, filler=60)
    with transcript.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(_row("user", 40, uuid="user-40", message={"role": "user", "content": "Q40"})) + "\n")

    history = hook_module.build_session_history(transcript, user_row_uuids=["user-39", "user-40"])

    assert not history.complete
    assert history.prefix_for_turn("user-39") is not None


def test_history_reads_to_the_start_for_an_unknown_turn(hook_module, tmp_path, monkeypatch):
    monkeypatch.setattr(hook_module, "HISTORY_TAIL_INITIAL_BYTES", 1)
    transcript = _write_transcript(tmp_path / "t.jsonl", turns=10, filler=60)

    history = hook_module.build_session_history(transcript, user_row_uuids=["no-such-turn"])

    assert history.complete


def test_marker_leaves_out_the_count_it_does_not_know(hook_module):
    messages = [{"role": "user", "content": "x" * 100} for _ in range(5)]

    known, omitted = hook_module.bound_history(messages, 4, 250)
    unknown, _ = hook_module.bound_history(messages, 4, 250, count_known=False)

    assert f"[{omitted} earlier message(s) omitted" in known[0]["content"]
    assert unknown[0]["content"].startswith("[earlier messages omitted")
    assert known[1:] == unknown[1:]


def test_generation_metadata_of_a_tail_history(hook_module, tmp_path, monkeypatch, fake_langfuse):
    """The generation of the last turn says earlier messages were left out,
    without a total it cannot know."""
    monkeypatch.setattr(hook_module, "MAX_HISTORY_CHARS", 1500)
    monkeypatch.setattr(hook_module, "HISTORY_TAIL_INITIAL_BYTES", 1)
    transcript = _write_transcript(tmp_path / "t.jsonl", turns=40, filler=60)
    config = hook_module.LangfuseConfig("public", "secret", "https://example.test", "user-1")

    hook_module.emit_new_turns_from_transcript(
        fake_langfuse, config, SESSION, transcript, flush_deferred_agent_turns=True
    )
    first_firing = len(fake_langfuse.observations)
    with transcript.open("a", encoding="utf-8") as handle:
        for index in (40, 41):
            for row in _turn_rows(index, 60):
                handle.write(json.dumps(row) + "\n")
    reads: list[bool] = []
    build = hook_module.build_session_history

    def recording_build(*args: Any, **kwargs: Any) -> Any:
        history = build(*args, **kwargs)
        reads.append(history.complete)
        return history

    monkeypatch.setattr(hook_module, "build_session_history", recording_build)
    hook_module.emit_new_turns_from_transcript(
        fake_langfuse, config, SESSION, transcript, flush_deferred_agent_turns=True
    )

    assert reads == [False], "the second firing read the whole transcript"
    assert len(fake_langfuse.observations) > first_firing
    generations = [o for o in fake_langfuse.observations if getattr(o, "as_type", None) == "generation"]
    last = generations[-1].kwargs
    assert last["metadata"]["history"]["earlier_messages_omitted"] is True
    assert "omitted_messages" not in last["metadata"]["history"]
    assert last["input"][0]["content"].startswith("[earlier messages omitted")


# ---- forks ----

def _meta(directory: Path, agent_id: str, meta: dict[str, Any]) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    (directory / f"agent-{agent_id}.meta.json").write_text(json.dumps(meta), encoding="utf-8")
    (directory / f"agent-{agent_id}.jsonl").write_text("", encoding="utf-8")


def test_fork_without_tool_use_id_skips_the_name_scan(hook_module, tmp_path, monkeypatch):
    transcript = tmp_path / "s.jsonl"
    transcript.write_text("", encoding="utf-8")
    _meta(tmp_path / "s" / "subagents", "f1", {"agentType": "fork", "isFork": True, "name": "please-also"})

    def scan(_path: Path) -> dict[str, str]:
        raise AssertionError("the transcript was scanned for a fork's launch")

    monkeypatch.setattr(hook_module, "get_agent_launch_tool_use_ids_by_name", scan)

    assert hook_module.get_subagent_transcripts_by_tool_use_id(transcript) == {}


def test_named_agent_without_tool_use_id_still_resolves_by_name(hook_module, tmp_path, monkeypatch):
    transcript = tmp_path / "s.jsonl"
    transcript.write_text("", encoding="utf-8")
    _meta(tmp_path / "s" / "subagents", "t1", {"agentType": "general-purpose", "name": "helper"})
    monkeypatch.setattr(hook_module, "get_agent_launch_tool_use_ids_by_name", lambda _p: {"helper": "toolu-9"})

    found = hook_module.get_subagent_transcripts_by_tool_use_id(transcript)

    assert list(found) == ["toolu-9"]


# ---- state files ----

def _iso(days_ago: int) -> str:
    return (datetime.now(timezone.utc) - timedelta(days=days_ago)).isoformat()


def test_legacy_state_is_split_into_session_files_once(hook_module, isolated_hook_state):
    fresh, old, kept, replaced = "a" * 64, "b" * 64, "c" * 64, "d" * 64
    isolated_hook_state.mkdir(parents=True, exist_ok=True)
    hook_module.STATE_FILE.write_text(json.dumps({
        fresh: {"offset": 1, "updated": _iso(0)},
        old: {"offset": 2, "updated": _iso(40)},
        kept: {"offset": 3, "updated": _iso(2)},
        replaced: {"offset": 5, "updated": _iso(0)},
        "not-a-key": {"offset": 4},
    }), encoding="utf-8")
    # Session files from an earlier migration; an older plugin version kept
    # writing the shared file since.
    hook_module.save_session_entry(kept, {"offset": 30, "updated": _iso(1)})
    hook_module.save_session_entry(replaced, {"offset": 50, "updated": _iso(1)})

    assert hook_module.load_session_entry(fresh)["offset"] == 1

    assert not hook_module.STATE_FILE.exists()
    assert hook_module.load_session_entry(old)["offset"] == 2
    assert hook_module.load_session_entry(kept)["offset"] == 30, "a newer session file was overwritten"
    assert hook_module.load_session_entry(replaced)["offset"] == 5, "a newer shared entry was dropped"
    old_mtime = hook_module.get_session_state_path(old).stat().st_mtime
    assert old_mtime < time.time() - 39 * 86400, "the migrated file does not carry its entry's age"


def test_sweep_removes_expired_sessions_at_most_once_a_day(hook_module, isolated_hook_state):
    stale, live = "a" * 64, "b" * 64
    hook_module.save_session_entry(stale, {"offset": 1})
    hook_module.save_session_entry(live, {"offset": 2})
    long_ago = time.time() - 31 * 86400
    os.utime(hook_module.get_session_state_path(stale), (long_ago, long_ago))

    hook_module.collect_stale_state()

    assert not hook_module.get_session_state_path(stale).exists()
    assert hook_module.get_session_state_path(live).exists()

    os.utime(hook_module.get_session_state_path(live), (long_ago, long_ago))
    hook_module.collect_stale_state()

    assert hook_module.get_session_state_path(live).exists(), "the sweep ran again within a day"


def test_emit_keeps_one_state_file_per_session(
    hook_module, fixture_transcript_path, fake_langfuse, isolated_hook_state
):
    config = hook_module.LangfuseConfig("public", "secret", "https://example.test", "user-1")
    transcript = fixture_transcript_path("simple_turn")

    hook_module.emit_new_turns_from_transcript(
        fake_langfuse, config, "session-simple", transcript, flush_deferred_agent_turns=True
    )

    key = hook_module.get_session_state_key("session-simple", str(transcript))
    assert hook_module.load_session_entry(key)["turn_count"] == 1
    assert not hook_module.STATE_FILE.exists()


# ---- compression ----

def _client_env(hook_module: Any, monkeypatch: pytest.MonkeyPatch) -> str | None:
    monkeypatch.setattr(hook_module, "Langfuse", lambda **_kwargs: object())
    hook_module.create_langfuse_client(
        hook_module.LangfuseConfig("pk", "sk", "https://example.test", None)
    )
    return os.environ.get("LANGFUSE_OTEL_COMPRESSION")


def _clear_compression(monkeypatch: pytest.MonkeyPatch, hook_module: Any) -> None:
    for name in hook_module.COMPRESSION_ENV_VARS:
        monkeypatch.delenv(name, raising=False)


def test_exports_are_gzipped_by_default(hook_module, monkeypatch):
    _clear_compression(monkeypatch, hook_module)
    assert _client_env(hook_module, monkeypatch) == "gzip"


def test_compression_can_be_turned_off(hook_module, monkeypatch):
    _clear_compression(monkeypatch, hook_module)
    monkeypatch.setenv("LANGFUSE_OTEL_COMPRESSION", "none")
    assert _client_env(hook_module, monkeypatch) == "none"


def test_standard_otel_compression_variable_is_respected(hook_module, monkeypatch):
    _clear_compression(monkeypatch, hook_module)
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_COMPRESSION", "none")
    assert _client_env(hook_module, monkeypatch) is None
