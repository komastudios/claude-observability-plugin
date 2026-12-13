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
