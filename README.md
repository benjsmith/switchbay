# Switch Bay

<img width="3437" height="1398" alt="image" src="https://github.com/user-attachments/assets/d1abbde7-650a-4b02-b318-426024709220" />

> **An agentic second brain you grow.** Feed it your notes, docs, and
> sources; capable agents curate them into expert knowledge graphs that
> compound — richer every session, owned and guided by you.
> **Route it. Grow it. Use it.**

Switch Bay turns a folder of raw material — notes, documents, sources,
tasks — into a private, compounding **knowledge graph**, and gives you a
cockpit where AI agents work over it: chat grounded in what you know,
curate captured material into linked wiki pages, run Auto orchestration
(one agent or a sparse DAG of Runs), and render rich answers as documents.
It runs **entirely on your machine**, against whatever models you choose,
and nothing leaves unless you send it.

- **Local & private** — a Switchbay daemon on your machine (auto-starts
  curiosity-engine + okstratr) and your files. No cloud, no accounts; your
  data and API keys stay on your machine. See
  [`docs/architecture.md`](docs/architecture.md).
- **Bring your own models** — hosted APIs (Anthropic, xAI Grok, OpenAI,
  Gemini, Meta Muse Spark), subscription coding CLIs (Claude Code, Grok
  Build, Muse Code, Codex, Copilot), or fully-local models (llama.cpp /
  Ollama). Mix them per task with a model ladder. Grok Build is the
  signed-in `grok` command: [install and sign in](docs/grok.md).
- **Knowledge that compounds** — capture → curate → graph. Every session
  leaves the graph richer, so the next one starts smarter. Agents propose
  wiki edits; a stronger reviewer (and you) keep them honest.
- **[Auto orchestration](docs/concepts-and-data-flow.md#data-flow-3--auto-orchestration-and-fan-out)**
  — chooses one Run or an adaptive multi-agent DAG for complex, long-running
  work; independent workers can use different available models and providers.
  Named desks (`/curate`, `/work`, `/code`, one Deck for HTML slideshows)
  reuse a chief across waves; wiki lookup questions do not seat.
- **Two cockpits** — **Power** mode (3-column: browser · tabs · rail) and
  **Zen** mode (think *at* the graph). Same data, your choice. Optional
  **VS Code** install (no always-on daemon): [`docs/vscode.md`](docs/vscode.md).
- **Product profiles** — Workbench, Coder, Scientist, Engineer and
  Assistant. The product glyph in the top left switches profile and opens
  profile Settings. [`docs/product-profiles.md`](docs/product-profiles.md).
  The main Settings dialog lists Models, Voice, Agents and tools,
  Workspace, and Sharing and history on the left, and shows the
  chosen section on the right. Each section starts with what it
  controls. Less common options sit under Advanced. A profile can
  still hide a section. Help links on each section open the matching
  Help topic.
- **Custom tabs** — describe the view you want and an agent builds it
  just-in-time over your own data. Pin the keepers (globally or per
  workspace); throw the rest away.

New here? Read **[`docs/concepts-and-data-flow.md`](docs/concepts-and-data-flow.md)**
— how Switch Bay is put together in one read: the core vocabulary
(**Workspace → Thread → Run → Turn**), the runtime shape, and the data
flows behind the things you do most. Hosting / embed architecture:
**[`docs/architecture.md`](docs/architecture.md)**. Provider coverage (what's
first-class vs preview, including Muse Code) is
**[`docs/providers.md`](docs/providers.md)**. The default **open**
profile is today's consumer product. An optional **enterprise** profile
(`SWITCHBAY_PROFILE=enterprise` or a machine admin file) locks to GitHub
Copilot + local models and turns EDR-noisy hooks off — admins can still
enable Hugging Face downloads. Packaging:
**[`docs/enterprise.md`](docs/enterprise.md)**. Controls, access,
network, and configuration:
**[`docs/enterprise/index.md`](docs/enterprise/index.md)**. [Install](#install)
shows both paths side by side.

A workspace is any folder with a **curiosity-engine**-shaped layout
(`vault/` raw sources + `wiki/` docs & graph); Switch Bay degrades
gracefully on folders that don't have one yet.

## Install

Switch Bay has two install paths. They run the same code. The profile
decides what is on by default and who can change it.

| | User install | Enterprise install |
|---|---|---|
| Profile | `open` (the default) | `enterprise` |
| Source | A git checkout, built with `make install` | A release archive (`switchbay-enterprise-*`) that IT bakes and deploys |
| Providers | Every provider: Grok Build, Claude Code and the other subscription CLIs, hosted APIs, local models | GitHub Copilot and local models, plus whatever the baked file turns on |
| Policy | Optional `admin.json`. `SWITCHBAY_PROFILE` selects the profile | `admin.baked.json` is the floor. The profile cannot be overridden, and an overlay can only restrict |
| Port | `--port`, default 8765 | Set by the policy's `network` section |
| Updates | Settings → Update, or check out a newer tag and re-run `make install` | Replace the package |

The release archives are enterprise payloads. For a user install, use a
checkout.

### User install (open profile)

On a fresh clone, this checks prerequisites (auto-installs `uv`; tells
you how to get Node + pnpm if missing), installs deps, builds the
frontend, and registers the always-on service. It supports macOS
(launchd) and Linux (`systemd --user`):

```sh
make install                 # lean install — recall runs FTS-only
make install SEMANTIC=1      # + local semantic embeddings (fastembed/ONNX, ~150 MB)
```

Then open `http://127.0.0.1:8765` and install it as an app. You can add
local semantic embeddings later with `make sync-semantic`.

A checkout runs the open profile unless an `admin.json` in the checkout,
or `SWITCHBAY_PROFILE`, says otherwise; `make install` writes neither. To
confirm, `GET /api/health` reports the profile under `policy`.

Grok Build and Claude Code use the `grok` and `claude` commands you are
signed in to, so no API key is needed. Grok setup is in
[`docs/grok.md`](docs/grok.md).

To move to a newer release, either use Settings → Update, or from the
checkout:

```sh
git fetch --tags
git checkout v<version>      # a release tag; see CHANGELOG.md
make install                 # syncs deps, rebuilds the frontend, restarts the service
```

The installer also sets up a local browser for the rail assistant:
Playwright 1.65.1's `playwright cli`, the `playwright-cli` skill, and
the same browser builds the UI tests use. Skip the browser with
`make install NO_BROWSER=1`. Details: [`docs/browser.md`](docs/browser.md).

Browser use and Computer use are separate from the local browser.
The rail header's Permissions button opens them, together with Web,
for the thread you are looking at. Both start off. A new thread
copies the last thread where you set the three, unless Settings
starts new threads with all three off.

Voice chat is the waveform on the rail and in Zen chat. The
microphone beside it is dictation and still only types into the box.
On Grok Build the call speaks through the browser and does not call
the Voice API, unless local voice models are on disk. Native Grok
Voice is used when xAI is selected, the model is grok-4.7, and a
key is saved in Settings. Local voice is `make sync-voice` plus the
models in Settings. Details: [`docs/voice.md`](docs/voice.md).

The locked Python install includes kuzu, which the first graph rebuild
uses when the workspace does not yet have its own `.venv`.

> **Prerequisites:** `git`, **Node.js 24 or newer + pnpm** (the installer
> guides you if they're missing or too old), and `uv` (auto-installed). Python ≥3.11 is
> provisioned by `uv`. The base install is ~50 MB of Python deps;
> `SEMANTIC=1` adds ~150 MB (fastembed, no PyTorch). Semantic recall is
> fail-soft — without it, `recall_rail` degrades to full-text search
> only. For byte-exact interop with a curiosity-engine vault index you
> can instead use the PyTorch backend: `make sync-semantic-torch`.

### Enterprise install

Enterprise machines run a release archive that has been baked and
deployed by IT, not a checkout. The baked `admin.baked.json` sets the
enterprise profile and does not allow a profile override, so
`SWITCHBAY_PROFILE=open` and an overlay's `profile` are ignored.
Under the enterprise profile `serve` takes its bind host and port from the
policy's `network` section instead of `--host` and `--port`, and refuses a
non-loopback host. Enterprise installs skip the local browser unless an
admin turns `browser_use` on.

Packaging and deployment steps are in
[`enterprise/packaging/README.md`](enterprise/packaging/README.md); the
policy file and its flags are in [`docs/enterprise.md`](docs/enterprise.md).

To try the enterprise profile from a checkout without machine admin
rights, run `make install ENTERPRISE_USER=1`. This writes a gitignored
`admin.json` that still allows a profile override. `make open-local` removes it.

### macOS permission prompts (expected)

The daemon is a `python3.13` process (the venv interpreter `uv`
provisions). On first install / first start, macOS may show one or
both of these sheets **from python3.13**, not from an app named
Switch Bay. That is the same process. **Allow** is the intended
choice for a normal install.

| Prompt | What it is for | If you click Don’t Allow |
|--------|----------------|--------------------------|
| **“…would like to access data from other apps.”** | Looking under `~/Library/Containers/` for Hugging Face / MLX weight caches other Mac apps already downloaded (so Settings can offer **Use this** instead of fetching the same files again). Switch Bay does not read those apps’ documents or accounts. | Local models still work. You just won’t see weights that only live in another app’s sandbox; install or point at a snapshot yourself. |
| **“…wants to use the keychain”** / **“…wants to access keychain”** | Storing provider API keys (and comms-stream secrets) in the macOS Keychain via `keyring`, service `switchbay`. Keys are not written as plaintext in config files. The first Settings → Providers key save, or a daemon boot that checks the keychain, can trigger this. | You can still run the app, but saving an API key in Settings will fail (`OS keychain unavailable`) until you Allow. |

These can also appear later (first Key save, first local-model scan).
The process name stays `python3.13` because launchd starts
`.venv/bin/python` directly.

## Run (dev)

One-time install:

```sh
make sync           # uv sync (base Python deps; add `make sync-semantic` for embeddings)
make sync-frontend  # pnpm install in frontend/
```

Dev needs the daemon and Vite. The daemon **auto-starts** curiosity-engine
(`:8766`) + okstratr (`:8767`); Vite is only for hot frontend reload. In
one terminal:

```sh
WORKSPACE=/path/to/workspace make dev-daemon
```

In another:

```sh
make dev-frontend
```

Then open the URL vite prints (default `http://localhost:5173`). Vite
proxies `/api`, `/ws`, and `/embed` to the daemon on `:8765`. Architecture:
[`docs/architecture.md`](docs/architecture.md).

## Test

```sh
make test    # hermetic unit suite (tests/unit) — pytest, no daemon needed
make check   # unit tests + daemon import smoke + frontend typecheck/build
make e2e     # Playwright browser smoke (needs the dev servers running)
```

CI (`.github/workflows/ci.yml`) runs the unit suite + import smoke and
the frontend build on every push/PR. The live-daemon round-trip in
`tests/integration/` is run by hand (it needs a running daemon + a real
workspace).

## Install as an app

`make install` already does this. To re-register only the service on an
existing install, run it by hand. It is an installable PWA over an
always-on local daemon:

```sh
make install-service   # builds the frontend + registers the service
```

The daemon then serves the built app at `http://127.0.0.1:8765`; open it
and install it (dock icon + standalone window). Closing the window does
**not** stop work — runs live in the daemon. `make stop` / `make restart`
/ `make status` manage the service; `make uninstall-service` removes it.
On macOS, the first start may show the python3.13 permission sheets
documented [above](#macos-permission-prompts-expected).

## Install in VS Code (no daemon)

Same wiki, Graph/Atlas, and agents, as a VS Code extension. No always-on
Python HTTP server. Closing VS Code stops work.

```sh
make vsix
code --install-extension dist/switchbay-vs-0.3.17.vsix
```

Open a curiosity-engine folder, then **Switch Bay VS: Configure Python…**
and point at this checkout. Full walkthrough (update path, Agent
Dashboard, local models, F5): **[`docs/vscode.md`](docs/vscode.md)**.
Not on the Marketplace yet; sideload from this repo. Requires VS Code
1.134+.

### Iterating without quitting the PWA

While developing against the dock app, keep the window open and run:

```sh
make refresh              # restart daemon; open PWA auto-reloads
make refresh BUILD=1      # rebuild frontend/dist, then restart
```

The client polls `GET /api/health` on loopback and reloads when the
daemon’s `boot_id` or the built `frontend/dist` mtime changes — so you
don’t need to quit and reopen the PWA after each restart.

> **Why no `switchbay` console script?** uv-managed venvs on macOS get
> the `UF_HIDDEN` flag re-applied to their files asynchronously
> (LaunchServices / Spotlight). Python ≥3.13's `site.py` skips hidden
> `.pth` files, breaking editable installs racily. We invoke via
> `python -m switchbay` with `PYTHONPATH=src` instead — see
> `[tool.uv] package = false` in `pyproject.toml`.

## More

- **[`docs/enterprise/index.md`](docs/enterprise/index.md)** — enterprise controls, access, network, storage, audit, and configuration.
- **[`docs/enterprise.md`](docs/enterprise.md)** — enterprise packaging and where the admin file is installed.
- **[`docs/thread-sharing.md`](docs/thread-sharing.md)** — share a thread through a self-hosted sync server.
- **[`docs/saved-prompts.md`](docs/saved-prompts.md)** — `/prompts` and the saved-prompts JSONL file.
- **[`docs/remote-preview.md`](docs/remote-preview.md)** — share Live Preview on the tailnet without sharing the UI.
- **[`docs/architecture.md`](docs/architecture.md)** — how Switchbay hosts CE and okstratr (embed proxy, core-skills, pack/ingest queues).
- **[`docs/concepts-and-data-flow.md`](docs/concepts-and-data-flow.md)** — the map: concepts + data flows.
- **[`docs/product-profiles.md`](docs/product-profiles.md)** — Workbench, Coder, Scientist, Engineer, Assistant.
- **[`docs/wiki-health.md`](docs/wiki-health.md)** — background link and asset checks, and the curate usage cap.
- **[`docs/known-issues.md`](docs/known-issues.md)** — rough edges + deliberate deferrals in this release.
- **[`docs/THIRD-PARTY-NOTICES.md`](docs/THIRD-PARTY-NOTICES.md)** — third-party attributions.
- **[`docs/license-risk-report.md`](docs/license-risk-report.md)** — dependency-license review.
- **[`CLAUDE.md`](CLAUDE.md)** — orientation for AI coding sessions.
