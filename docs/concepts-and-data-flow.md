# Concepts & data flow

> **An agentic second brain you grow.** Feed it your notes, docs, and
> sources; capable agents curate them into expert knowledge graphs that
> compound — richer every session, owned and guided by you. **Route it.
> Grow it. Use it.**

How Switch Bay is put together, in one read. It defines the core
vocabulary (**Workspace → Thread → Run → Turn**), the runtime shape, and
the data flows behind the things you do most: chatting with an agent,
running tools, and turning raw material into a knowledge graph.

> If a detail here disagrees with the code, the code wins — this doc is
> the map, not the territory.

Skill hosting (same-origin embed proxy, dual-mount Graph, core-skills auto-start, pack/ingest queues, Settings → okstratr registry): **[`architecture.md`](architecture.md)**.

---

## The core loop

Everything serves one compounding loop:

```
  you bring raw material            AI helps you curate it
  (notes, docs, tasks,      ─────▶  into a private knowledge
   comms, projects)                 graph (wiki + vault + graph)
        ▲                                      │
        │                                      ▼
  the graph gets richer            you and agents work OVER
  and the next session      ◀─────  the graph (chat, tools,
  is smarter                        Auto orchestration, capture)
```

You **curate and direct**; agents do the legwork; the **knowledge graph**
is the shared substrate that compounds — every session leaves it richer,
so the next one starts smarter. It's **yours end-to-end**: one machine,
one user, your files on disk, and **any model you choose** doing the
work — a hosted API, a subscription coding CLI, or a model running fully
local. Nothing leaves unless you send it.

---

## Runtime shape

Your browser, the Switchbay daemon, auto-started core skills, and your
files. No cloud, no accounts. Hosting / embed detail:
**[`architecture.md`](architecture.md)**.

```
 ┌─────────────────────────┐         ┌──────────────────────────────┐
 │  Browser frontend (PWA)  │  WS +   │  Switchbay daemon            │
 │  installed from          │◀──HTTP─▶│  always-on launchd agent     │
 │  http://127.0.0.1:8765   │  :8765  │  :8765                       │
 │  Power mode · Zen mode   │         │                              │
 └─────────────────────────┘         │  reverse-proxy /embed/…       │
                                      │    /embed/ce/*       → :8766 │
                                      │    /embed/okstratr/* → :8767 │
                                      │  ┌────────────────────────┐  │
   Your knowledge base                │  │ LLM gateway (providers) │  │
   (a "workspace"):                   │  │  APIs: Anthropic · xAI  │  │
     <ws>/wiki/     docs + graph      │  │    · OpenAI · Gemini ·  │  │
     <ws>/vault/    raw sources       │  │    Meta                 │  │
     <ws>/.workbench/  config+state ◀─┼──┤  CLIs: Claude Code ·    │  │
                                      │  │    Grok Build · Muse ·  │  │
                                      │  │    Codex · Copilot      │  │
                                      │  │  local: llama.cpp/Ollama│  │
                                      │  │ tools · MCP bridge      │  │
                                      │  │ conversations.db (rail) │  │
                                      │  └────────────────────────┘  │
                                      └──────────────────────────────┘
```

- **Frontend**: a pure-browser PWA (no Electron/Tauri). Talks to the
  daemon over a WebSocket (live events) plus REST (`/api/*`). Installed
  from `http://127.0.0.1:8765` so it gets a dock icon + standalone
  window. In dev, vite serves `:5173` and proxies `/api` + `/ws` +
  `/embed`.
- **Daemon**: one always-on process (launchd agent, restart on crash).
  Owns the LLM providers, tool registry, rail history, managed local
  model server, PTY sessions, and same-origin `/embed` reverse proxy.
  **Auto-starts** curiosity-engine (`:8766`) and okstratr (`:8767`).
  Closing the window does **not** stop work — runs live in the daemon.
  Skill UI mounts (dual-mount Graph, pack/ingest queues, Settings →
  okstratr harness): see [`architecture.md`](architecture.md).
- **Knowledge base**: a **curiosity-engine**-shaped folder (curiosity-
  engine is bundled as a first-party skill). Durable, user-facing files
  (`wiki/`, `vault/`, figures,
  sketches, config) live in the workspace so they roam across machines;
  machine-local regenerable state (fan-out runs, caches) lives under the
  OS app-state root and never syncs.

---

## Vocabulary: Workspace → Thread → Run → Turn

The scope hierarchy, aligned to the AG-UI ecosystem:

| Concept | What it is | Lives as |
|---|---|---|
| **Workspace** | A knowledge base you work in — `wiki/` (docs + graph), `vault/` (raw sources), `.workbench/` (config + state). You register several and switch between them. | A folder on disk + a registry entry |
| **Thread** | The **switchable unit of work** — a durable, focusable conversation you return to. Has a `kind`. Tabs and terminals are *attached* to a thread, not part of it. | Rows in `conversations.db` (`conversation_id` **is** the thread id) |
| **Run** | One **dispatch** inside a thread — a single agent execution. Streams a lifecycle of events. Fan-out spawns child runs (`parent_run_id`). | A `run_id`; events tagged with it |
| **Turn** | One user↔assistant **exchange** inside a run: the model speaks + maybe calls tools, tools execute, results feed back, repeat until it stops (bounded by a turn cap). | Message/ToolCall primitives in the run stream |

**Thread kinds:**
- `structured-agent` — an AI agent conversation. Its run stream is
  AG-UI events; the rail renders a transcript (assistant text, tool
  cards, reasoning blocks, permission cards).
- `interactive-pty` — a real terminal (`bash`/`claude`/`tail -f …`) via
  `terminals.py`. The rail renders an xterm surface. Still emits AG-UI
  *lifecycle* events so the Agent Dashboard sees all threads uniformly.

---

## Three protocols (agent↔tool · agent↔frontend · agent↔agent)

Switch Bay adopts three open agent protocols, one per plane. It uses each
one's **stable core only** and keeps everything switchbay-specific in the
extension slots, so spec drift can't reach our surfaces.

**MCP (Model Context Protocol) — agent → tools.** How subprocess agents
reach Switch Bay's Python tools. The daemon runs an in-tree MCP server
(`switchbay.mcp_server`, stdio JSON-RPC, no wheel dependency); Claude
Code, Grok Build, and Codex are each pointed at it per-workspace, so the
same tool surface (`propose_*`, `create_report`, the wiki tools,
`save_skill`, …) works whoever is driving. Muse Code is **not** on that
bridge yet. You can also register **your own MCP servers** (Settings →
MCP servers, verified with a real `initialize` handshake at add time);
enabled ones are fanned into the CLI configs that support them, and
their tools card in the rail like any other.

Which provider is first-class vs preview (MCP, rail cards, live
validation) is in **[`providers.md`](providers.md)** — read that before
assuming every picker row is equivalent.

**AG-UI — agent → you (frontend).** Agent runs speak the AG-UI lifecycle
over the WebSocket: `RUN_STARTED` · `STEP_*` ·
`TEXT_MESSAGE_{START,CONTENT,END}` · `TOOL_CALL_{START,ARGS,END,RESULT}` ·
`RUN_FINISHED` / `RUN_ERROR`. Everything switchbay-specific rides on
AG-UI **`CUSTOM`** events — `hello`, workspace/thread focus,
`files_changed`, `artifact` (Zen pulse), `reasoning` (collapsible
chain-of-thought), permission cards, selection, pasteboard, slash results
— and the frontend unwraps `CUSTOM` at the socket boundary so each
handler sees the inner shape.

**A2A — agent → agent.** Threads can collaborate. The daemon serves an
Agent Card at `/.well-known/agent-card.json` and JSON-RPC `message/send`
/ `tasks/get` at `/a2a`, mapping A2A's `contextId` → thread, `Task` →
run, `Message` → a turn. The `list_threads` / `ask_thread` agent tools
use it to delegate to another thread — in this workspace or another
registered one (e.g. "ask the thread that already solved X"). Busy / PTY
threads refuse. `message/stream`, push, and multi-machine federation are
deferred until a real second consumer (an iPhone companion, a second
machine) exists.

The stack composes: MCP gives an agent its tools, AG-UI streams what it's
doing to you, A2A lets one agent hand work to another.

---

## Data flow 1 — a rail chat turn

You type in the rail; an agent answers, calling tools as it goes.

```mermaid
sequenceDiagram
    participant UI as Frontend (rail)
    participant D as Daemon (_dispatch_chat)
    participant P as LLM provider
    participant T as Tool registry

    UI->>D: WS user_input {text}
    D->>D: rail.parse (chat / !cmd / /slash)
    D->>D: append user event · load working set
    loop each turn (bounded)
        D->>P: chat_stream(messages, system, tools)
        P-->>D: TextChunk / ReasoningChunk / ToolUseChunk / Done
        D-->>UI: TEXT_MESSAGE_* · reasoning · TOOL_CALL_*
        alt stop_reason == tool_use
            D->>T: execute(tool, workspace, input)
            T-->>D: result
            D-->>UI: TOOL_CALL_RESULT
            D->>D: feed result back → next turn
        else done
            D-->>UI: RUN_FINISHED
        end
    end
```

Key points:
- **Rail prefixes** route the input: *(none)* = chat · `!` = shell
  command (spawns an `interactive-pty` thread) · `/foo` = slash command
  · `!exc`/`!sql`/`!py` = interpreted.
- **Tools run in the daemon**, cwd = workspace, scoped to it. Subprocess
  providers can't call Switch Bay's Python tools directly. Claude Code,
  Grok Build, and Codex reach them through the **MCP bridge**
  (`switchbay.mcp_server`, stdio JSON-RPC), registered per-workspace.
  Muse Code cannot yet — see [`providers.md`](providers.md).
- **Provider-agnostic**: the same loop drives a hosted API (Anthropic,
  **xAI Grok**, OpenAI, Gemini, Meta), a subscription coding CLI (Claude Code,
  **Grok Build**, Muse Code, Codex, Copilot), or a fully-local llama.cpp/Ollama
  model — **your choice, your keys, your machine**. A per-rung **model
  ladder** mixes providers by difficulty: the lead/orchestrator model
  follows your picker, while worker and trivial tiers route to cheaper
  rungs, so one Auto orchestration or fan-out can span several providers.
  When only one provider is configured — GitHub Copilot in the enterprise
  profile is the usual case — independent workers use **different models
  from that provider's catalog** (for Copilot: GPT vs Claude vs Gemini vs
  o-series) rather than repeating the same id. The ladder and admin
  policy still decide what is allowed.
- **Local model harness**: for the local model only, a small, editable,
  self-tuning operating-rules block is appended to the system prompt and
  a loop-guard breaks repeated identical tool calls (Settings → Local
  agent model → *Model harness (advanced)*).
- **Named results and the progress reviewer**: when a request names a
  result (a report in the Library, a report in Reviews, a slideshow) and
  the agent stops before that result exists, a reviewer reads a summary
  of the run: the goal, the requested result, whether it exists, the
  outline progress and the recent steps with their results. It answers
  *continue* (the agent gets another prompt with the next step),
  *done* (accepted only when the result is on disk) or *stop*. On a stop,
  and when the safety limit for runaway loops is reached, the rail shows
  what was done, what is missing and why the run looks stuck, and asks
  how you want to go on. If the agent makes no new tool calls after a
  prompt to continue, the run stops the same way without another review.
  Long runs are also reviewed every 12 steps or after 5 minutes without
  new output; change this in `.workbench/progress-review.json`:

  ```json
  {"every_steps": 12, "every_seconds": 300}
  ```

  In Auto runs the reviewer is a separate node after the final
  synthesis, shown in the run graph with its decisions.
- **Whole-KB work**: `kb_survey` gives the page total, counts by type,
  sections with the pages to read first, hubs and orphans. For a long
  write-up the agent records an outline in the work plan
  (`set_outline`) and ticks sections off (`tick_outline`).
- **Results during long runs**: after more than six tool calls, new plots,
  reports and slideshows arrive as a notice with an Open button
  instead of switching tabs. Zen mode never switches.
- **Questions about the screen**: the agent can read the open tabs and
  the active one (`ui_state`) and bring a tab forward when you ask
  (`open_tab`, or `open_reviews` and `/reviews` for Reviews). The
  built-in `switchbay-interface` skill, generated from the slash
  commands, describes the tabs and where results land.

---

## Data flow 2 — capture → curation → graph (how knowledge compounds)

The graph isn't hand-built; it grows from what you capture.

```mermaid
flowchart LR
    A["capture<br/>(/note, /todo,<br/>/project, ingest,<br/>comms streams)"] --> B["CE staging shapes<br/>in wiki/ (notes,<br/>todos, decisions)"]
    B --> C["curiosity-engine<br/>curation sweep<br/>(links, dedupes,<br/>promotes)"]
    C --> D["wiki graph<br/>rebuilt →<br/>data.json"]
    D --> E["Graph tab /<br/>Zen graph +<br/>MiniGraph in Editor"]
    D -.grounds.-> F["rail Q&A via<br/>wiki tools"]
```

- **Capture** writes curiosity-engine's own staging shapes; the CE
  sweeps *are* the async curation half. Ingesting a file (Browser `+`)
  or a **watch folder** (Settings → Watch folders) stages a copy into
  `vault/` and runs curiosity-engine `local_ingest.py` for supported
  formats (text, HTML, PDF, CSV, XLSX, **PPTX**). Watch ingest writes
  vault extracts only — it does **not** create wiki pages; Curate does
  that later. Watch folders only pick up files that arrive *after* you
  add the folder (existing contents are baselined). On macOS, iCloud
  Drive placeholders in a folder you already authorized are downloaded
  on demand — that file only, overall wait bounded at 8s per attempt
  including helper calls — before ingest; other cloud providers are
  not auto-hydrated. A file is not marked seen until staging +
  extraction succeed; placeholders, timeouts, and corrupt PPTX stay
  pending/retryable rather than counting as ingested. Each ingest file
  uses the interpreter that already has that extractor: workspace CE
  venv for pypdf/openpyxl when present, Switch Bay host for
  `python-pptx` when the workspace lacks it. Graph rebuild and the
  viewer use the workspace `.venv` when that venv can import kuzu,
  and otherwise the Switch Bay interpreter (`uv sync --locked`
  installs kuzu). Old vault extracts that say
  `PPTX extraction unavailable` need an explicit re-ingest; Switch
  Bay does not rewrite them. The extract's `source_path` /
  `extracted_from` record the authorized original watch path.
- **Curation** (curiosity-engine, a bundled first-party skill) links and
  promotes captured material into the wiki graph. A wiki write schedules
  a background graph rebuild → `data.json`.
- **Propose → review, never blind writes.** An agent doesn't edit the
  wiki directly — the rail's write tools (`propose_wiki_page` /
  `propose_page_edit`) **stage** a page. A stronger **reviewer model**
  then vets it (accuracy weighted hardest — the gate against a small
  model's confident hallucinations) and rules **accept · edit · reject**:
  a clean page files itself; a rejected one is dropped with the reason; a
  borderline one becomes an **accept/reject card** in the rail whose
  *View* opens the draft + the reviewer's annotations as a Report
  artifact. So a weak-but-cheap model can safely *do* curation while a
  strong model + you keep the graph honest. There is **no delete-page
  tool** — writes stage, they never destroy.
- **Grounding**: the rail answers "what do we know about X?" via
  read-only **wiki tools** (`search_wiki` / `read_wiki_page` /
  `list_wiki_pages` / `find_wiki_pages` / `wiki_neighbors`) — provably-safe reads never
  interrupt you with a permission card.

---

## Data flow 3 — Auto orchestration (and fan-out)

The default for ordinary rail chat is **Auto orchestration**. You pick a
cost/performance preference (Economy → Balanced → Maximum). That app-wide
preference sets **utility weights** (how much extra expected quality is
worth in cost and latency). It does **not** set N. Switch Bay scores a small
set of candidate policies and runs the highest-utility one; N is an observed
output. Auto may legitimately choose **one agent**. Extra workers only
appear when their marginal utility is positive. This is not a swarm:
investigators do not chat with each other. Extra workers may run on
other keyed providers (a second evidence path); the rail announces
that probe and remembers outages so it does not keep retrying a
weekly-limited or down channel. Provider health is not mixed into
the policy bandit. Learned recipe weights (which DAG to buy for similar
tasks) and last-good provider roster are **per workspace** — one workspace
does not train another. The learner's quality proxy rewards
completed, source-diverse, verifier-supported work, wiki/report artifacts
that landed, and desk pages retrieved again later; it does not use Reviews
clicks. Reviews stays an undo backlog. Buckets already split research /
finance / code / science; Settings' **Reset learned policy** clears only the
focused vault's bandit statistics, not its desk artifacts. Package
roles stay computational kinds (investigate / verify / synthesize /
execute), not job titles. **Standing desks** (Curate, Work, Code, Deck,
Auto) reuse a chief and org across waves: working while a run is live,
quiet after Stop or a finished wave, dismissed only when you drop the
row. `/curate`, `/work`, and `/code` always seat — including a duration
brief such as `/curate for 10 mins`. Authoring an HTML slideshow
reuses one Deck desk; a wiki question (`what do we know about X`)
does not seat. Recurring Auto prompts live in the
**Schedules** tab (per workspace; the daemon fires due items even when
that vault is not focused). A desk may keep `.orchestrator/APPROACH.md`
as the overnight problem-solving sequence.

```
  Auto policy
      │
      ├─ N=1 ── ordinary Run (_dispatch_chat)
      │
      └─ sparse DAG of ordinary Runs
            investigate…  (independent slices + distinct retrieval;
                           no planner LLM; read-only wiki/graph tools)
            execute?      (orthogonal; parallel with investigators)
                 │
            evidence blackboard  (typed claims + provenance; compact views)
                 │
              verify  (evidence, not consensus; fresh context)
                 │
            optional targeted expansion  (new model family / method)
                 │
            synthesize → rail reply + optional create_report
                 │
            propose_wiki_page → Reviews  (durable wiki; same CE path)
                 │
            .orchestrator/  (desk artifacts: watchlist, briefs, cache)
```

Each DAG node is a Switch Bay **Run** (`parent_run_id`, optional
`orchestration_id` / `node_id`). Historical Runs without those fields
stay valid. Child tools are a **narrower** subset of the parent
allowlist — investigators get read-only retrieval, never wiki writes or
shell. A single **execute** node may inherit `run_command` / SQL the
parent already has; it runs in parallel with investigators as an
independent measurement path, not a second chat.

Downstream nodes receive a **compact blackboard view** (claims,
evidence, verdicts), never worker transcripts. Reducers see only their
sibling pair. Verifiers see unclassified candidates, not prior
verdicts. The synthesizer sees one classified row per claim and keeps
minority / unsupported findings.

Auto decomposes with method-specific retrieval queries rather than a
planner LLM, so parallel workers do not inherit one correlated framing.
Explicit `n≥2` fan-out still uses the historical planner.

**Fan-out** (explicit `n≥2` on the wire, `/route`, saved route-skills)
is the compatibility strategy: planner → N independent workers → concat
merge. Same executor, same bounds. The primary UI is Auto + preference,
not a worker-count dial.

Intra-run coordination is the **evidence blackboard**, not a shared
chat and not a pile of sibling markdown. A workspace-local
**`.orchestrator/`** folder (like CE's `.curator/`) holds *desk*
artifacts across runs: optional `watchlist.csv`, dated unreviewed
`briefs/`, download `cache/`, last-run timestamps. Investigators may
*read* the watchlist as shared input; they do not write conclusions
there. The synthesizer may `propose_wiki_page` so verified findings
enter the knowledge graph through the existing Reviews path. When it
names concrete recommendations (tickers, people, trades), it must
also emit per-item analysis and evidence wiki pages and link them
from the report so a user can check for unsourced leaps.

Run checkpoints still live under the machine-local `runs/<orchestration_id>/`
directory (`plan.json`, `results.json`, `blackboard.json`, per-node artifacts). A
crash or daemon restart can **resume** the DAG and skip finished nodes.
A node that was running when the process stopped, including a stop by
SIGTERM, runs again from its start. A tool call it had already made is
not run again: the resumed node gets the recorded result. The same holds
for a provider retry, which keeps the failed run's id. With a subscription
CLI (Grok Build, Claude Code, Codex) this covers only calls to Switch Bay
tools; the CLI's built-in tools may run again. Claude Code and Codex log
them through hooks and the next attempt is told what they were; Grok Build
and Muse Code do not log them. Muse Code has no Switch Bay tools at all. For
each CLI launch, Switch Bay logs the command and how it ended, and tells the
next attempt about it (see
[What a retry can repeat](providers.md#what-a-retry-can-repeat)). A user
cancel is stored as cancelled and is not
auto-resumed. The parent
Run is the **chief of staff** and is **not** capped at 15 minutes: it
keeps spawning investigators / verifiers / synthesizers until the
synthesizer emits `OBJECTIVE_MET: yes`, marginal utility drops to zero
(idle stop), a wave produces no new evidence, or you kill the run. A
missing `OBJECTIVE_MET` line also stops safely instead of idling
indefinitely. Per-child workers still have a stuck timeout (~15 min).
If every usable provider is in cooldown (weekly limit, dead local server,
empty API credits) the chief **pauses**
(`waiting_limits`) and **auto-resumes** when a window reopens, unless
you cancelled. A local model server that is configured but down is
started only after an Approve card; spending BYOK API credits after
subscriptions are exhausted is the same kind of prompt, and credit
exhaustion is reported instead of retried.

Every node still emits AG-UI lifecycle events, so the **Agent Dashboard**
shows the graph: an agent-space projection of the live DAG, handoff
pulses, stages, models, verification conflicts, expansions, token cost.
Click the chief of staff for the team overview; click a worker for that
node's transcript. Handoffs are typed findings and compact views, not a
group chat.

### Vocabulary (orchestration)

| Concept | What it is |
|---|---|
| **Ordinary Run** | One agent execution inside a Thread. Auto's usual choice. |
| **Standing desk** | Reused chief + org for Curate / Work / Code / Deck / Auto. Working, quiet, or dismissed. Listed on the Agents dashboard. |
| **Fan-out** | Explicit fixed parallelism (compatibility / advanced N). |
| **Auto orchestration** | Default adaptive sparse computation from task, evidence, resources, and the user's cost/performance preference. |
| **Evidence blackboard** | Transient orchestration-local claims + provenance. Not the wiki. |
| **Knowledge graph** | Durable accepted knowledge (`wiki/` + graph). Writes still go through propose → reviewer. |
| **A2A** | Agent/thread interoperability (`message/send`). Not the orchestration algorithm. |
| **Model ladder** | Available model/provider capability and cost hierarchy. The orchestrator may use it; it must not bypass it. |

### Live seats (Settings)

Each standing desk has a **live-seat** cap — queue / backpressure, not a lifetime stop. When every seat is taken, extra workers wait; they are not dropped, and the desk does not shut down. The **chief of staff is counted**. Floor **4** (chief + verifier + synthesizer + specialist), default **8**, current hard max **8**. Settings → Auto orchestration (`desk_max_live_workers`) cannot go below 4 or above the hard max. Admin policy may only **tighten** the ceiling:

```json
{
  "orchestration": { "max_live_workers": 5 }
}
```

A baked enterprise cap is never raised or erased by a missing, zero, or malformed overlay. Nested Curate workers and Comms wiki curation share the same per-workspace Curate desk gate.

---

## Data flow — Comms streams

Email and chat accounts are **curation sources**, not Switch Bay threads. Discovery is **metadata only** (headers, labels, channel names). No body content is fetched or written to the wiki until you **explicitly approve** a thread for a **specific workspace**. **Revoke** stops future retrieval for that source. Auto-relevance may suggest a workspace; it never approves.

**Secret / Top Secret** (and unknown or missing classification under enterprise) is refused **before any body fetch**. Tenant secret label GUIDs can be listed in admin policy (`comms.tenant_label_ids`) and match when they appear inside `MSIP_Labels`. Gmail system labels such as `INBOX` / `UNREAD` are not classifications.

**Teams and Slack message bodies are not retrieved**, even after Approve. Their adapters currently lack trustworthy pre-body classification; listing and review remain, and the UI does not imply content will flow. Wiki ingest of approved Gmail / Outlook / IMAP mail needs a **keyed, allowlisted, file-capable CLI** (Claude Code, Grok Build, Codex, Muse Code) — not an HTTP-only provider.

---

## Data flow 4 — rich answers become artifacts (not chat walls)

When a question deserves a document — an analysis, a comparison, a
structured breakdown — a capable model doesn't dump it into the rail. It
calls the **`create_report`** tool with a self-contained HTML page; the
daemon renders it in a **Report tab** (a sandboxed `<iframe>`, no
external loads) and the chat reply shrinks to a **one-line summary +
link**.

```
  capable model → create_report(title, summary, html)
                       │
     saved to state ◀──┤──▶ Report tab (sandboxed iframe)
     (machine-local)   │        rail keeps a one-line summary
```

- **Gated to capable models** — the local model isn't offered the tool
  (it can't produce artifact-quality HTML); the ladder decides who
  qualifies.
- **Provider-uniform** — the tool runs in the daemon (hosted APIs) or in
  the MCP subprocess (Claude Code / Grok Build); either way the daemon
  scans for reports produced during the run and opens the tab, so the
  path is identical no matter who's driving.
- **Kept in the Library on request** — a report from `create_report`
  lives in machine-local state and shows in the tab titled **Reviews**,
  next to proposed wiki pages. When you ask for a report to be kept or
  put in the Library, the agent calls `save_report_to_library`, which
  copies it to `reports/<slug>/` in the workspace. The Library tab lists
  everything under `reports/`, `slideshows/` and `worksheets/`, plus
  generated plots. `/report-doc promote <id>` does the same by hand.
- **Reopening Reviews** — closing the Reviews tab accepts the drafts
  still in it and removes the tab. Type `/reviews`, or ask the agent to
  open Reviews, to bring it back.

The agent's reads (wiki pages, searches, graph walks) run in the
background: they don't change your selection or switch your tab. Only a
result the agent made, such as a plot, sheet, sketch, slideshow or
report, announces itself.

---

## The two modes (same data, two cockpits)

Both modes render the same threads, runs, and graph — they differ in
layout.

- **Power mode** — the 3-column cockpit: **BROWSER** (left: pages, files,
  sources) · **TABS** (center, one visible: Graph · Editor · Table ·
  Sheet · Plot · Sketch · Library · Projects · Agents · Report · Intro ·
  Terminal + pack tabs) · **RAIL** (right: the agent conversation), with
  the Agent Dashboard as an overlay.
- **Zen mode** — think *at* the graph: the graph fills the left, a single
  surface (any non-graph tab) the right, and the conversation floats as a
  resizable box over both. One-click jumps from an agent's output to the
  exact artifact it produced.

Selection, the tab-swap button, and the multi-slot pasteboard are
cross-tab primitives (persisted under `.workbench/state/`) so a thing you
pick in one surface is actionable in another.

### Plots, extracted figures, and the Library

The Plot tab is split into two sections.

- **Extracted Figures** are figures taken from source documents.
- **Plots** are charts generated in the workspace (a Vega-Lite spec under
  `.workbench/plots/`).

The search box on that tab filters both sections as you type. It matches
the title, the caption, axis titles, and the series legend. The full-size
chart stays on this tab.

Each generated plot is also saved as a figure page in `wiki/figures/`,
with the caption, axis titles, series legend, the plot file it came from,
and where the data came from. The Library lists those generated plots
with a small thumbnail. Extracted figures are not listed there.

---

## Where state lives

| Kind | Location | Syncs? |
|---|---|---|
| Wiki docs, figures, sketches, plots, analyses, small config JSON | `<workspace>/.workbench/` (+ `wiki/`) | Yes — roams across machines |
| Rail history (`conversations.db`) | Machine-local by default (off cloud-sync — a live WAL DB corrupts there); Settings toggle to roam with the workspace | Default no |
| Fan-out / orchestration `runs/`, caches, the local model + its log | OS app-state root (`statedir.state_root()`) | Never |
| API keys | Daemon-owned (`~/.config/switchbay/secrets.json` 0600, or OS keychain) | Never |

Cloud-sync services dehydrate files; the daemon reads everything
off-thread and returns a "syncing…" state for evicted files so a placeholder
read can never wedge it.

---

## Portability & interop

Your knowledge is never locked in. A workspace is plain files — a
markdown `wiki/` with YAML frontmatter and a raw-source `vault/` — so the
graph is readable, diff-able, and git-able without Switch Bay running at
all. Two interop layers sit on top:

- **Live (agents):** the three protocols above — MCP, AG-UI, A2A — let
  external agents and clients drive and observe a running workspace.
- **At-rest (knowledge):** the curiosity-engine skill can project a wiki
  into an **OKF (Open Knowledge Format)** bundle — Google Cloud's draft
  interop format (v0.1, Apache-2.0) — via `okf_export.py`. Markdown stays
  the source of truth (the export is read-only and never mutates `wiki/`);
  CE-only structure that OKF has no home for round-trips through `x_ce_*`
  extension keys, so nothing is lost on the way out or back.

### Meta-ontology

A workspace may carry `.curator/meta-ontology.yaml`. The file lists
node types, edge types, and frontmatter keys. Each entry has the
instruction the curator should follow. `examples/meta-ontology.yaml`
is the vocabulary the graph already shows, plus hypothesis and
assumption. Copy it into a workspace to opt in. Switch Bay does not
read the copy in the repo.

An edge type may name the node types it runs between (`source` and
`target`) and when the curator should draw it. The example draws
`supports` and `contradicts` from an evidence page to a hypothesis
page. On the evidence page, wikilink the hypothesis and list it
under that edge's name. A hypothesis page states the claim, its
scope, the predictions it makes, its status, confidence and
uncertainty, the evidence on either side, and what would change
the verdict. An analysis page does not write those hypotheses
inline: author or update the hypothesis pages, then summarize and
link them.

Leave `source` and `target` off an edge to keep describing an edge
the graph already draws. A file with no edges, and a workspace
with no file, leave curate prompts, the graph, and OKF export
unchanged.

With a file:

- Curate prompts include each term and its instruction. A typed
  edge includes its endpoints.
- The graph legend uses each node's label. A colour in the file
  replaces the default for that type. Page titles are not rewritten.
  Typed edges are drawn from the frontmatter lists. `supports` and
  `contradicts` use different colours, and the legend names each
  edge. A node type the viewer does not know, such as hypothesis,
  keeps the type written on the page.
- After `okf_export.py`, the concept `type` stays as Curiosity Engine
  wrote it. The export adds `x_ce_type_label` and
  `x_ce_type_description`, and writes the same terms to
  `x_ce_ontology.yaml` in the export directory. A typed edge is
  also written on the source concept as `x_ce_edges`.
- Figure and table pages are labelled even when the workspace file
  does not list those types. The labels are the default figure and
  table descriptions: a figure names its data, and a table keeps the
  source numbers. A type the file does define keeps the file's text.
  An `extracted-table` page uses the table term.

### Case pages and claim lint

`python -m switchbay.claim_lint <workspace>` checks the wiki. It does
not run on its own during curate.

- On a fact, evidence, hypothesis, or assumption page, every claim
  paragraph contains a `(vault:...)` citation, a `(table:...)`
  citation, a `(figure:...)` citation, or a `[[wikilink]]`. Notes
  and todos are skipped. A meta-ontology file can mark more types
  with `claims: true`, or exempt one with `claims: false`.
- Each of those citations has to resolve. A vault citation needs
  that file. A table citation needs that table page, or a CSV or
  parquet file when the citation names one. A figure citation needs
  that figure page or image. A wikilink needs that page. `#anchor`
  needs that heading. `#row=` or `#id=` needs that row, and
  `#column=` needs that column. Row checks read markdown tables and
  CSV files. A parquet citation checks column names in the file.
  The message names the claim, the citation, and the file, page,
  table, figure, row, column, or anchor that is missing.
- A figure page needs a non-empty `sources` list.
- A page with `role: case` or `type: case` needs Objectives,
  Constraints, Evaluation methods, Success criteria, and System
  context. `switchbay.case_page.render` fills
  `src/switchbay/templates/case_page.md` with those sections.
- `confidence` (0 to 1), `uncertainty` (`attested`, `inferred`, or
  `unattested`), and `role` are checked when a page sets them. A
  blank value, such as `confidence:`, is reported as blank. Keys
  declared in the meta-ontology file are checked the same way.
- A typed edge is checked when a page lists targets under that
  edge's name. The target page has to exist, and the source and
  target page types have to match the edge. Edges that do not
  name endpoints are not checked. With no meta-ontology file,
  this check does not run.

---

## See also

- [`architecture.md`](architecture.md) — how Switchbay hosts CE and okstratr (v0.13).
- `README.md` — what Switch Bay is and how to run it.
- `CLAUDE.md` — orientation for AI coding sessions.
- `src/switchbay/` — the daemon; each module's docstring carries its rationale.
