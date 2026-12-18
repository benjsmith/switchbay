# LLM providers — implementation status

How far each gateway is actually wired. The picker lists everyone below;
**listed ≠ first-class.** First-class here means: live-validated stream,
per-workspace Switch Bay MCP (`propose_*`, wiki tools, `create_report`),
and (for CLIs that support it) a rail approval card on novel tool calls.

HTTP providers never get a shell. They only see Switch Bay's tool
registry — which now includes the full curiosity-engine script
surface (`ce_run`, `ce_sweep`, `ce_graph_rebuild`, `ce_ingest`, …)
so Copilot / Anthropic / xAI / local models can curate without a
CE-aware sandbox. A CLI with `shell` + `file_write` can still run
the skill's own bash allowlist (see `llmgateway.can_execute`).

Last updated **2026-12-18**. Remaining Muse Code work waits on a live
`muse` install. `/curate` and Deck run through the host tool loop on
any provider with `tools: true` (Copilot, MLX, llama.cpp). Ollama is
chat-only (`tools: false`) and cannot curate.

## Status key

| Mark | Meaning |
|---|---|
| **First-class** | Exercised against a live binary/API. MCP + stream + (CLI) rail cards or a documented equivalent. |
| **Usable** | Ships and will dispatch. One or more first-class surfaces missing or only docs-validated. |
| **Preview** | In the picker. Spawn/HTTP path written from public docs; not yet run live in this tree. |

## Subscription CLIs

| Provider | Status | MCP | Rail card | Notes |
|---|---|---|---|---|
| **Claude Code** (`claude-code`) | First-class | per-workspace `--mcp-config` | PreToolUse hook → rail | Scoped allowlist + CE toolscope. The reference CLI integration. A PostToolUse hook logs each tool it runs itself. Signed-in check: `claude auth status`. |
| **Grok Build** (`grok-build`) | First-class | `grok mcp add` (project) | PreToolUse + `bypassPermissions` | Live `grok models` list (grok-4.6 as of CLI 1.0.3). Hook **fails open** — every error path emits deny. Voice chat speaks through the browser: the CLI has no voice channel, and Switch Bay does not call the Voice API. |
| **OpenAI Codex** (`openai-codex`) | Usable | per-launch profile (`--profile`) | no | Workspace-write sandbox only. Its hooks only log; they never approve or deny a call, so there is no rail card. Native web search is off. Signed-in check: `codex login status`. Needs a Codex CLI with profiles (0.134 or later); tested with 0.172.0. |
| **Muse Code** (`muse-code`) | Preview | **no** | **no** | See [Muse Code](#muse-code) below. |
| **GitHub Copilot** (`github_copilot`) | Usable | n/a (HTTP) | n/a | Device-flow + Enterprise SSO. Chat completions or Responses per model catalog. HTTP tools; host executes `ce_*` / `create_slideshow`. No shell. |

### What a retry can repeat

With a subscription CLI, the CLI runs its own agent loop. What Switch
Bay can record differs by CLI:

| CLI | Switch Bay tool calls | The CLI's own tools (shell, file edits, web) |
|---|---|---|
| Grok Build | Recorded. A retry gets the earlier result instead of running the call again. | Not recorded |
| Claude Code | Recorded, same as Grok Build | Logged through a hook: tool, arguments and whether it worked. A retry is told about them but they are not skipped. |
| Codex | Recorded, same as Grok Build | Logged through hooks: tool and arguments, and the result. Codex does not say whether a shell command failed, so the log shows it as returned. Hosted web search is not logged (it is off). Not logged while you have hooks of your own for Codex. A retry is told about them but they are not skipped. |
| Muse Code | None: Muse Code has no MCP support, so it has no Switch Bay tools | Not recorded |

For all four, Switch Bay logs each launch that is part of a run: the
command line (with the prompt left out) and how it ended (finished,
failed with its exit code, or stopped). A launch with no recorded end
was cut off while it ran, for example when Switch Bay itself stopped.
When the run is retried or resumed, the new launch is told about the
earlier ones and asked to check the workspace before it redoes a step.
That lowers the chance of repeated work but does not rule it out: the
CLI may still redo something its earlier launch already did.

For Claude Code and Codex the note also lists the last 20 calls the earlier
launches made with the CLI's own tools, oldest first, each with its outcome.
A call with no outcome was cut off or its result was not seen. The list is a
log, not a guard: a call that appears in it still runs if the agent makes it
again. The log keeps each call's arguments (a shell command line, a file
path) in the workspace's conversation log, cut to 1,000 characters per
field, and the first 600 characters of the result.

Codex only runs hooks it has been told to trust. Switch Bay passes
`--dangerously-bypass-hook-trust` for a launch, which covers every hook
Codex loads for that launch. So Switch Bay adds its logging hooks only when
no other Codex hooks exist: none in `$CODEX_HOME/hooks.json` or its
`config.toml`, and none in a `.codex` folder of the workspace or above it. With
hooks of your own, Codex still runs, and its own tools are not logged.
Hooks that come from a Codex plugin are not detected.

GitHub Copilot is a subscription too, but Switch Bay calls it over
HTTP and runs every tool call itself, so all of its calls are recorded.
Switch Bay has no Cursor launcher. okstratr can run Cursor's CLI as a
worker; see its documentation for what it logs.

If you need every tool call recorded and safe to retry, use GitHub
Copilot, a hosted API provider or a local model. Switch Bay then runs
every tool call itself.

## Hosted APIs (BYOK)

| Provider | Status | Tools | Live model list | Notes |
|---|---|---|---|---|
| **Anthropic** (`anthropic`) | First-class | native | yes | Canonical tool dialect. |
| **xAI Grok** (`xai`) | First-class | OpenAI-compat | `GET /v1/models` | Sibling of Grok Build, not a substitute for it. With grok-4.7 and a key saved in Settings, voice chat uses Grok Voice and bills that key. A key only in the environment is not used for voice. |
| **OpenAI** (`openai`) | First-class | OpenAI-compat | yes | Sibling of Codex. |
| **Meta (Muse Spark)** (`meta`) | Usable | OpenAI-compat | `GET /v1/models` | Docs-validated (`https://api.meta.ai/v1`). Sibling of Muse Code. `reasoning_effort: none` is a 400 — Muse Spark always reasons. Contributor-tier ids may train on your data; default is `muse-spark-1.2`. Not live-keyed in this tree yet. |
| **Google Gemini** (`gemini`) | Usable | **no** | static + fetch | Chat/stream only; no tool loop. |

## Local

| Provider | Status | Notes |
|---|---|---|
| **llama.cpp** (`llamacpp`) | First-class | Managed `llama-server`, HF GGUF install. Fail-soft if nothing is installed. |
| **MLX** (`mlx`) | First-class | Apple silicon only; hidden elsewhere. |
| **Ollama** (`ollama`) | Usable | Uses whatever `ollama` is on PATH. Chat only (`tools: false`) — will not drive `/curate` or Deck. Prefer MLX or llama.cpp for those desks. |

## Muse Code

Ships so you can pick it once `muse` is on PATH. Written from
[Meta's public docs](https://dev.meta.ai/docs/muse-code) (2026-08), **not**
from a live binary in this checkout. Treat it as preview until the
items below land.

**What works on paper**

- Picker + Settings row (`muse-code`), default `muse-spark-1.2`
- Headless spawn: `muse exec --json --workspace … --trust-workspace --disable-approval --disable-web-tools --sandbox-network restricted`
- Reasoning rungs `minimal` … `xhigh` (never `none` / `ultra`)
- Session continue via `--session-id`
- `can_execute` is true — Meta's OS sandbox stays on (we never pass `--yolo`)
- Optional `META_API_KEY` / Settings Meta key forwarded if the env is empty

**What is not first-class yet** (needs a live `muse` install — none on this machine, no Meta account to ping)

1. **JSONL stream contract** — `parse_exec_event` accepts sibling-CLI shapes. The real `muse exec --json` schema has not been captured.
2. **Rail approval cards** — spawn uses `--disable-approval` (headless cannot answer prompts). Official docs now name `PreToolUse` / `PermissionRequest` project hooks (`.muse/hooks.json`) but do not specify the stdin JSON dialect. Grok taught us empty hook output can mean *allow* — do not wire a guessed dialect.
3. **Per-workspace MCP** — Muse's documented MCP block is user-global (`~/.config/muse/settings.json`). Baking `CSWY_WORKSPACE` there would pin every project to one folder. No Switch Bay `propose_*` / wiki tools until there is a workspace-scoped injection.
4. **CE toolscope + hard denies** at the hook (home-wide `find` / `mdfind`).
5. **System/rules append** — no documented `--rules` flag; we prepend to the user prompt.
6. **`validate_key` / live model list** — binary presence only; `muse models` is best-effort. Native web is refused (`--disable-web-tools` + `--sandbox-network restricted`) until a card exists.

Until then: use Claude Code or Grok Build when you need per-call rail cards or Switch Bay MCP tools. Prefer `muse-spark-1.2` over `muse-spark-1.2-contributor` unless you opt into Meta training on prompts.

## Harnesses (not picker rows)

A **harness** is how one hired node runs. It is not a model vendor in the picker.

| Harness | Status | Notes |
|---|---|---|
| **Rail / llmgateway** | First-class | Existing ChatRequest + tool loop. |
| **Grok Build** | First-class | Same specialist job via the grok-build provider (MCP `ce_*`). |
| **Pi** (`pi --mode rpc`) | Preview | Optional PATH binary (or `SWITCHBAY_PI` / repo `.local/pi-spike`). Not a lockfile pin. Off by default: hired nodes use the rail until the user switches it on in Settings → Optional harness · Pi. The admin flag `pi_harness` permits the toggle in the open profile and denies it in enterprise. Same class as Claude Code / Codex / Grok Build — never stacked under a signed-in coding CLI; used when a local model or API key is doing the work. The pack at `src/switchbay/kernel/pi_packages/curator/` starts one `python -m switchbay.pi_tool_server` per Pi session and sends every tool call to it, so a call does not start a new Python process. A Pi run stops after 60 turns or 120 tool calls. Pi can drive `xai`, `anthropic`, `openai`, `gemini`, `mlx` and `llamacpp`. `--no-builtin-tools --no-skills`. Model calls use HTTP providers (xAI API), **not** `grok -p`. Never the rail. |

## How to read the picker

Subscriptions first, then BYOK, then local (`llmgateway.PROVIDERS` order).
A provider with `has_key: false` is listed but cannot be set as default.
Paste-any-model-id is allowed (`force: true`); the live list is a
convenience, not a lock.
