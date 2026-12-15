# Koma fork

This is a fork of
[langfuse/Claude-Observability-Plugin](https://github.com/langfuse/Claude-Observability-Plugin).
Branch `koma` carries our changes on top of an upstream release tag; remote
`upstream` is the original repository.

Changes against upstream:

- `CC_LANGFUSE_MAX_HISTORY_CHARS` caps the conversation history repeated in
  every generation input (upstream 1.2.0 onward sends the whole, uncapped
  history; see upstream PR #80). Mirrors `max_history_chars` of the Codex
  plugin, but the budget covers the whole input, including the steps of the
  current turn.
- Every export carries the header `x-cc-langfuse-plugin-version: <version>`,
  and traces get `release = claude-observability-plugin@<version>` unless
  `LANGFUSE_RELEASE` is set. The proxy in front of Langfuse can then reject
  clients without the header, and ClickHouse shows which build wrote what.
  The SDK sends the release as the OTel resource attribute
  `langfuse.release`; Langfuse 4.36 keeps it in observation metadata as
  `resourceAttributes.langfuse.release` and leaves the `release` field empty.

- The Stop hook no longer reads the whole transcript on every firing. It took
  seconds and gigabytes of memory on long sessions, and Claude Code waits for
  it ("running stop hooks"). Three changes:
  - The generation history is read backwards from the end of the transcript,
    only as far as `CC_LANGFUSE_MAX_HISTORY_CHARS` needs (upstream 1.2.0
    rebuilt it from the whole file). Inputs are unchanged. When the read
    stops before the start of the file, the omitted count is unknown, and the
    marker and metadata say so.
  - A fork's subagent transcript (`isFork` in its meta, no `toolUseId`) no
    longer triggers a scan of the whole transcript for a launching tool call
    with its name. Forks are started by the user, so the scan found nothing.
  - Each session keeps its state in `<state dir>/langfuse_sessions/<key>.json`
    instead of one shared `langfuse_state.json`, which every firing loaded and
    rewrote in full. The shared file is split up and removed on first use. A
    sweep, at most once a day, deletes session files unused for 30 days and
    their orphaned lock files.
- Exports are gzip-compressed unless a compression variable is set
  (`LANGFUSE_OTEL_COMPRESSION=none` turns it off). Our server runs Langfuse
  4.36; gzip needs 3.30 or later. Before this, each host had to set the
  variable in its `~/.claude/settings.json`.

The plugin and marketplace names are unchanged on purpose, so the plugin id
stays `langfuse-observability@langfuse-observability` and existing
`pluginConfigs` / `pluginSecrets` entries keep applying after a client switches
its marketplace source to this repository.

## Versions

`<upstream version>-koma.<n>`, bumped in `.claude-plugin/plugin.json` with
every change: Claude Code caches plugins by version, so a change shipped under
an unchanged version never reaches clients that already have it.

## Rebasing onto a new upstream release

```sh
git fetch upstream --tags
git rebase --onto <new-tag> <old-tag> koma
# resolve, then set version to <new-tag without v>-koma.1
uv run --frozen pytest -q
```
