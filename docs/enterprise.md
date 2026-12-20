# Enterprise packaging

How a company package is built and how the admin file is delivered.
Controls, access, network, storage, and configuration:
**[Enterprise](enterprise/index.md)**.

Switch Bay ships one codebase with two profiles:

- **`open`** (default on a git checkout, the user install) — every
  provider, Hugging Face downloads on. See
  [Install](../README.md#install).
- **`enterprise`** (a baked release archive, `SWITCHBAY_PROFILE=enterprise`,
  or an admin file with `"profile": "enterprise"`) — GitHub Copilot + local
  models; EDR-noisy hooks off. **Admins can turn individual flags back
  on** in the admin file, including **`hf_model_download`**.

The release archives (`switchbay-enterprise-*`) are enterprise payloads. Each
carries an `admin.baked.json` and a `SWITCHBAY_PROFILE` file containing
`enterprise`. The baked file does not allow a profile override
(`allow_profile_override` false or absent), so
`SWITCHBAY_PROFILE=open` and an overlay's `profile` are ignored on a
payload. In the enterprise profile `switchbay serve` takes its bind host and
port from the policy's `network` section (`bind_host`, `bind_port`; the
template uses 127.0.0.1:8765) instead of `--host` and `--port`, and it
refuses a non-loopback host. To run the open profile, install from a
checkout (see [Install](../README.md#install)).

The daemon **never writes** the policy file. MDM / a company portal
drops it.

## Admin policy file

Search order (first existing file wins):

1. `$SWITCHBAY_ADMIN_POLICY` (absolute path)
2. `%ProgramData%\SwitchBay\admin.json` (Windows MDM)
3. `/Library/Application Support/SwitchBay/admin.json` (macOS MDM)
4. `/etc/switchbay/admin.json`
5. `<checkout>/admin.json` (optional drop-in; gitignored). Testers:
   `python -m switchbay service install --enterprise-user` writes this
   without machine-admin rights.

A template lives at [`config/admin.enterprise.json`](../config/admin.enterprise.json).
Copy it to one of the paths above, or use `--enterprise-user`. MDM copies
should be root-owned, mode `0644`.

```json
{
  "profile": "enterprise",
  "copilot": { "host": "github.com", "sso_slug": "" },
  "providers": {
    "github_copilot": true,
    "llamacpp": true,
    "mlx": true,
    "ollama": true,
    "anthropic": false
  },
  "features": {
    "in_app_update": false,
    "ce_auto_setup": false,
    "ce_bundled_setup": true,
    "hf_model_download": false
  }
}
```

Set `copilot.host` to github.com or your GitHub Enterprise URL at bake.
`hf_model_download` may be set **true** when IT wants Settings → Find & install.

- **`providers`** — per gateway id, on/off. Missing keys inherit the
  profile default (enterprise = Copilot + local only; `open` = all on).
- **Auto orchestration** — independent investigators do **not** require
  extra BYOK providers. On Copilot they are assigned distinct models
  from the subscription catalog (`GET /models`, cached). If that list
  is cold, static suggestions are the current Copilot chat ids
  (gpt-5.4, claude-sonnet-4.6, gemini-3.x, grok-4.6 — not gpt-4o).
  Copilot models that only advertise `/responses` (newer GPT/Codex
  rows) still appear in the picker; Switch Bay posts `/responses` for
  those and `/chat/completions` when the catalog lists it. A 400
  `unsupported_api_for_model` retries the other endpoint so switching
  models stays seamless. Rows with `tool_calls: false` stay hidden —
  the rail sends tools.
  The **rail model picker** is the primary model for questions,
  `/curate`, and the chief of staff. Independent investigators and
  CE Phase 2 workers may still use other models checked under the
  Agent Dashboard DAG when that adds opinion independence or token
  efficiency (local backends are treated as maximally token-efficient;
  quality and speed depend on the box and the weights). Uncheck a
  row to deny it. The effort slider buys fan-out and how readily
  Auto recruits flagship models for those extra tasks.
  Admin-disallowed providers are never used, even if a workspace
  ladder still names them. `/curate` always seats the Curate desk
  (one CE curator package — not an investigator DAG) on the picker
  model. Copilot, MLX, and llama.cpp drive `ce_*` through Switch Bay's
  tool loop (no shell). Ollama is listed but `tools: false`, so it
  cannot curate or author a Deck. A wiki question without `/curate`
  does not seat a desk.
- **`features`** — see table below. Missing keys inherit the profile.
- **`SWITCHBAY_PROFILE=open`** selects the open profile on a checkout with no baked
  file. It has no effect once a baked file has locked the profile.

Provider ids: `github_copilot`, `llamacpp`, `mlx`, `ollama`,
`claude-code`, `grok-build`, `muse-code`, `openai-codex`, `anthropic`,
`xai`, `meta`, `openai`, `gemini`.

| Feature | Enterprise default | Why |
|---|---|---|
| `in_app_update` | off | Settings → Update. Off: disabled “IT package” control; updates via the company package. On (bake `--in-app-update`): git checkout of `updates.repo`, keeping bake policy files. Packaged non-git trees still skip. |
| `install_skills_npx` | **on** (IT may set false) | `npx` / `uvx skills add` like VS Code. Restrict with `skills.allowlist` (`*` or a list of refs / globs). |
| `ce_auto_setup` | off | CE `scripts/setup.sh` + `uv venv` per workspace |
| `ce_bundled_setup` | **on** (IT may set false) | Allows only `<install-root>/vendor/curiosity-engine/scripts/setup.sh`, after real-path validation, with fixed non-interactive argv and a scrubbed environment. Global, workspace, symlink-escaped, or otherwise arbitrary scripts remain blocked. |
| `uv_python_install` | off | `uv python install 3.13` (downloads a toolchain) |
| `scan_other_app_caches` | off | Walks `~/Library/Containers/*/…/huggingface` (TCC + EDR) |
| `interactive_terminal` | **on** | Rail shell (POSIX PTY / Windows ConPTY). Same default as VS Code. |
| `agent_run_command` | **on** | Copilot/HTTP agents may run workspace commands (approval + hard-deny still apply). |
| `hf_model_download` | off (admin may set **true**) | Hugging Face / Ollama pulls from Settings. On-disk models still work when off. |
| `local_voice_download` | off (admin may set **true**) | First-use download of Whisper, Silero VAD, and Kokoro voice models. Pre-seeded files under the state `models/voice` folder still work when off. |
| `comms_streams` | off | IMAP / Gmail / Outlook / Slack / Teams as **discovery** sources. Metadata-only until an explicit per-workspace thread/channel approve. Teams and Slack **bodies stay blocked**. Connecting an account is not thread approval. See [Comms classification](#comms-classification-and-tenant-labels). |
| `github_share` | off | `gh` publish of a workspace |
| `media_generation` | off | External image/video APIs |
| `user_mcp_servers` | on | Local MCP add is useful and stays on-box |
| `watch_folders` | on | Local directory poll. New arrivals only (existing files are baselined). Watcher writes a **deterministic vault extract**; it does not immediately author wiki pages (Curate does that later). macOS iCloud hydration is per-file, not a tree pin — not live-cloud certified in CI. |
| `web_egress` | off | Web on/off for the thread you are looking at. Off: no search/fetch. On: the user may still enable Web per thread (a new thread starts off unless it copies a thread where Web was on). Each search/fetch still needs a once/deny card that is **never remembered**. Model API transport is a separate allowlist. |
| `pi_harness` | off | Optional PATH harness for hired packages. Off until IT opts in. When on, each user still switches Pi on in Settings; hired nodes use the rail until then. |
| `browser_use` | off | Local browser for agents (Playwright 1.65.1 `playwright cli`, its skill, and the same browser builds as the UI tests). Off: install skips that step, and agents do not receive the skill or the `playwright_cli` tool. On: the user can still turn it off in Settings → Local browser. See [Local browser](browser.md). |
| `computer_use` | off | Browser use and Computer use, opened from the rail's Permissions button with Web. Off: both stay off. On: the user may enable either or both for the thread they are looking at (a new thread starts off unless it copies a thread where a switch was on). The Act browser starts only while Browser use is on for that thread. Separate from `browser_use`. A baked false cannot be turned back on by a later overlay. |
| `thread_sharing` | off | Share a thread through a sync server. Off: the rail hides Share unless that thread is already shared. On is not enough by itself: `thread_sync.server_url` must be set, or the user must be allowed to set one. See [Thread sharing](thread-sharing.md). |

## Thread sharing

`features.thread_sharing` is **off** in enterprise until IT opts in.
Turning it on does not publish anything. Sharing stays disabled until
a sync server URL is set.

```json
{
  "profile": "enterprise",
  "features": { "thread_sharing": true },
  "thread_sync": {
    "lock": true,
    "backends": ["e2ee"],
    "server_url": "https://sync.example"
  }
}
```

- **`backends`** — `e2ee` is the self-hosted server shipped in this
  version. `teams` and `slack` are reserved names for later adapters
  on the same client interface. A name that is not in the list is
  rejected. An empty list is treated as `e2ee`.
- **`server_url`** — HTTPS URL of the sync server. Required for
  `e2ee` before anyone can share.
- **`lock`** — when true, the Settings field and the share dialog
  cannot point at a different URL or backend. A baked lock is kept
  if a later overlay also tries to set one; a baked `"lock": true`
  is not cleared by an overlay.

The feature flag is `features.thread_sharing`. The sync settings
live in the `thread_sync` block. Those two names are the ones the
code, this file, and `config/admin.enterprise.json` use.

The sync server is a separate process (`switchbay sync-server`).
Its own OIDC check is configured there, not in this file. Message
bodies and files are encrypted before upload. Web, Browser use, and
Computer use stay off in a shared thread. Tool calls do not leave
the endpoint unless the editor shares a trace. See
[Thread sharing](thread-sharing.md).

## Live worker ceiling

Each standing desk (Curate / Work / Code / Deck / Auto / Research) has a
**live-seat** cap — queue / backpressure, not a lifetime spawn budget.
The chief of staff is counted. Floor **4** (chief + verifier +
synthesizer + specialist), default **8**, current hard max **8**.
Settings → Auto orchestration (`desk_max_live_workers`) cannot go below
4 or above the hard max. Admin policy may only **tighten** the ceiling:

```json
{
  "orchestration": { "max_live_workers": 5 }
}
```

A baked enterprise cap is never raised or erased by a missing, zero, or
malformed overlay. Nested Curate workers and Comms wiki curation share
the same per-workspace Curate desk gate.

## Comms classification and tenant labels

`features.comms_streams` stays **off** in enterprise until IT opts in.
When on:

- Discovery stores headers, labels, and channel names only. Bodies are
  not fetched until the operator **Approves for workspace** on a stable
  thread/channel key (provider + account + id — not the subject line).
- **Revoke** is durable and wins races with polling.
- Suggested relevance never auto-approves. An existing connected mailbox
  does **not** imply any thread is approved.
- **Secret / Top Secret** is refused before any body fetch. Under
  enterprise (or `comms.require_classification: true`), **unknown** and
  **missing** classification are also refused before body fetch.
- Gmail system labels (`INBOX`, `UNREAD`, …) are not classifications.
- Teams and Slack listing/review remain; **message bodies are not
  retrieved** even after Approve (no trustworthy pre-body classification
  on those adapters).
- Wiki ingest of approved Gmail / Outlook / IMAP mail needs a **keyed,
  workspace-allowlisted, file-capable CLI** (Claude Code, Grok Build,
  Codex, Muse Code — `shell` + `file_write`). Copilot / other HTTP-only
  providers cannot write that path. Direct Comms curation does not use
  the HTTP tool loop. Enterprise packages hide those CLIs by default, so
  enabling `comms_streams` without enabling a file-capable provider
  still cannot land wiki pages.

Tenant secret **MIP / Purview label GUIDs** belong in admin policy.
They match when the GUID appears inside `MSIP_Labels` (or as a label
id). Replace the example id with your tenant's secret label GUIDs —
the value below is the fixture used in unit tests, not a real tenant:

```json
{
  "profile": "enterprise",
  "features": { "comms_streams": true },
  "comms": {
    "require_classification": true,
    "classification_headers": [
      "Sensitivity",
      "Classification",
      "X-MS-Exchange-Organization-Classification",
      "MSIP_Labels",
      "X-Microsoft-Classification",
      "X-Sensitivity",
      "X-Tenant-Class"
    ],
    "secret_names": [
      "secret",
      "top secret",
      "top-secret",
      "classified secret",
      "Restricted-Tenant"
    ],
    "tenant_label_ids": [
      "a3a2f242-b872-42f3-89a6-ffffeeeedddd"
    ]
  }
}
```

Default secret names and the Microsoft header list are always on; extra
`classification_headers` / `secret_names` extend them. A baked
enterprise overlay cannot turn `require_classification` off.

### Fixture tests vs a real tenant

CI and `tests/unit/test_comms_*.py` / `test_release_acceptance.py` use a
**clean configuration**: tmp `admin.json`, synthetic GUIDs, fake IMAP /
Graph responses, no live mailbox, no production LLM. They prove the
gate (secret / unknown / missing / revoke / workspace isolation) on
those fixtures.

They do **not** prove your tenant's MIP label GUIDs, Exchange
`MSIP_Labels` blob shape, Gmail label set, or Graph application
permissions. IT still needs a real-tenant pass: drop the production
secret label ids into `comms.tenant_label_ids`, connect a non-prod
mailbox, confirm Secret mail is blocked before body fetch, confirm a
normal-sensitivity thread stays pending until explicit Approve, and
confirm Revoke stops a subsequent poll. Do not treat a green unit suite
as tenant certification.

Release notes: [`releases/v0.13.0.md`](releases/v0.13.0.md); prior [`releases/v0.12.19.md`](releases/v0.12.19.md).

## SentinelOne / EDR

In testing, SentinelOne flagged **persistent `uv` and `pnpm` jobs** and
**`setup.sh`**. Those are real: a consumer install runs them at first
launch and again when a workspace has no CE `.venv`.

**Design around it: do not run package managers at daemon start.**

This branch:

- Does **not** call `uv python install` or `npx skills add` unless the matching
  feature is explicitly enabled.
- In enterprise mode, Add Workspace may create its pinned `.venv` and run only
  the resolved, vendored CE `scripts/setup.sh --yes`. The trusted script must
  remain under the resolved Switch Bay install root; global skills, workspace
  hooks, symlink escapes, and arbitrary shell commands are rejected. Set
  `ce_bundled_setup: false` to require fully pre-provisioned workspaces.
- The launchd/systemd unit already invokes
  `<repo>/.venv/bin/python -m switchbay serve` — **not** `uv run`.
- Settings → Update is a disabled “IT package” control and the endpoint
  returns 403 unless IT bakes `features.in_app_update: true`.

**What the company portal package must contain** (built on a blessed
builder, not on the employee Mac):

1. The Switch Bay tree with `.venv/` already `uv sync`'d (Python 3.13).
2. `frontend/dist/` already built (`pnpm --dir frontend run build` on
   the builder).
3. The curiosity-engine skill already on disk
   (`…/skills/curiosity-engine/scripts/setup.sh` present) — copy from
   the builder, do not `npx skills add` on the endpoint.
4. Optional: a **workspace template** whose `.venv` is pre-created so first
   open never runs `setup.sh`. Otherwise Add Workspace can use only the
   validated vendored setup entry point while `ce_bundled_setup` is enabled.
5. `admin.json` at the MDM path.

The employee machine then starts Python. No `uv`, no `pnpm`, no
`setup.sh`, no `curl | sh`.

## Other portal-review issues (and how this branch treats them)

| Issue | Risk | This branch |
|---|---|---|
| Always-on launchd agent (`KeepAlive`) | Persistence | Keep — required for the PWA. Document it as a per-user agent, not a privileged daemon. Program is `.venv/bin/python`. |
| Unsigned `python3.13` + Keychain / TCC “other apps” | Prompt fatigue, EDR | `scan_other_app_caches: false` skips Containers. Keys still use the OS keychain; Copilot uses device-flow, not a long-lived API key. |
| Hugging Face downloads | Egress, large writes | `hf_model_download: false`. IT can drop GGUF/MLX into the HF cache; the picker only lists what’s already on disk. |
| In-app git pull of Switch Bay + skills | Supply-chain, unexpected network | Default `in_app_update: false` (portal package). IT may bake `--in-app-update` so git checkouts pull `updates.repo` and restore `admin.baked.json` / `admin.json`. Skills stay off unless `updates.include_skills` is true. |
| Hosted LLM API keys (Anthropic, OpenAI, xAI, Gemini, Meta) | Data leaving the tenant | Hidden. Copilot stays inside the existing GitHub Enterprise / EMU subscription. |
| Coding CLIs (Claude Code, Grok, Codex, Muse) | Extra binaries, shell | Hidden. Copilot is HTTP; local models are HTTP to `localhost`. |
| Comms streams (mail, Slack, …) | OAuth, mailbox read | Off. Even when enabled: metadata discovery only; explicit per-workspace approve; Secret / unknown / missing refused before body; Teams/Slack bodies stay blocked. |
| GitHub share (`gh repo create`) | Unapproved egress | Off. |
| FSL-1.1 license | Legal review | Internal use is in-scope. A Competing Use (reselling Switch Bay as a product) is not. Point counsel at `LICENSE`. |
| PWA vs signed `.app` | Portal wants a signed pkg | macOS stub + `build-package.sh` (Safari). Windows `SwitchBay.exe` (Edge `--app`). Company notarize / Authenticode on the bake machine. |
| Agent bash / MCP | Local code execution | Unchanged: permission cards + toolscope. User MCP stays available. Tighten later if required. |
| Localhost-only bind | Good | Unchanged (`127.0.0.1`). |

## Suggested portal install (macOS)

On the **builder**:

```sh
git clone --branch enterprise <url> /opt/switchbay
cd /opt/switchbay
uv python install 3.13
uv sync --locked
pnpm --dir frontend install --frozen-lockfile
pnpm --dir frontend run build
# vendor CE skill into the image, e.g. /opt/switchbay/vendor/curiosity-engine
```

On the **endpoint** (pkg postinstall, as the logged-in user):

```sh
# 1. Copy /opt/switchbay into place (or mount it).
# 2. Drop admin.json (root-owned):
sudo mkdir -p "/Library/Application Support/SwitchBay"
sudo cp admin.enterprise.json "/Library/Application Support/SwitchBay/admin.json"
# 3. Register the user agent WITHOUT running uv/pnpm/npx:
SWITCHBAY_PROFILE=enterprise \
  PYTHONPATH=/opt/switchbay/src \
  /opt/switchbay/.venv/bin/python -m switchbay service install
```

Point `$SWITCHBAY_CE_ROOT` at the vendored skill so the daemon never
calls `npx`.

Open `http://127.0.0.1:8765` in Safari and install the PWA. Copilot sign-in is
Settings → GitHub Copilot (device flow / Enterprise SSO).

## Suggested portal install (Windows, Win11 x64)

Release asset: `switchbay-enterprise-win11-x64.zip` (built on
`windows-latest`, not on the employee PC).

Packaging and Intune or Jamf procedure:
[`enterprise/packaging/README.md`](../enterprise/packaging/README.md).

Extract the GitHub release archive, run
`python scripts/bake_enterprise.py --payload … --copilot-host <host>`,
optionally sign, then import `install.ps1` as a Win32 app (or deploy the
macOS package). Endpoints must not run `uv` or `pnpm`.

Stop uses `taskkill /PID` of the daemon pidfile, never
`taskkill /IM python.exe`.

## In-app update (optional)

Default enterprise: Settings → Update is a disabled **↓ Update (IT package)**
button; `POST /api/update` returns 403. Ship a new portal package for each
version.

To let git-based deployments pull later GitHub releases **without** a new
Intune/Jamf package each time, bake with `--in-app-update`. Overlay cannot
turn this flag back on if it was baked off.

```sh
python3 scripts/bake_enterprise.py \
  --payload ./switchbay-enterprise-darwin-arm64 \
  --copilot-host github.example.com \
  --in-app-update \
  --update-repo benjsmith/switchbay
```

On apply, Switch Bay snapshots `admin.json`, `admin.baked.json`, and
`SWITCHBAY_PROFILE`, checks out the latest tag of `updates.repo`, rebuilds,
then restores those files. Skills stay vendor-pinned unless
`updates.include_skills` is true; when it is, the installed
curiosity-engine, curiosity-merge, and okstratr are moved to their latest
releases too (git checkouts by tag, `npx skills` copies with `npx skills
update`, and an okstratr Python install with `uv tool install` / `pip
install` pinned to the release tag). Non-git payloads (MSI/pkg trees) still skip
in-app update — they have no `frontend/dist` in git and must not run `uv` /
`pnpm` on the endpoint.

## Mounted graphs and external sources

A workspace keeps its own wiki and can name other graphs. Behaviour,
sign-in, and the admin allowlists are in
[Integrations](enterprise/integrations.md) and
[Configuration](enterprise/configuration.md). The enterprise
template's allowlists are empty, so a remote mount or a source call
is refused until an admin adds it. Those keys are applied.

A page keeps the highest classification of anything it cites.
Publishing to GitHub refuses a wiki or vault `.md`, `.txt`, `.yaml`,
or `.yml` file whose effective label is above public. Remote changes
stay proposals unless `graph_mounts.remote_write` says otherwise.
Declassifying a page requires edit access on that page. There is no
admin switch and no required reason.

## Tester install (no machine admin)

On a normal git checkout, without writing `/Library` or ProgramData:

```sh
bash scripts/install.sh --enterprise-user
# or: make install-service ENTERPRISE_USER=1
# or: python -m switchbay service install --enterprise-user
```

That copies `config/admin.enterprise.json` to gitignored `<repo>/admin.json`
and registers the per-user service. Remove the file (or `make open-local`)
to return to the open profile. Testers can set `features.in_app_update` in
that overlay to exercise Settings → Update; there is no baked file, so the
overlay is not tighten-only.
