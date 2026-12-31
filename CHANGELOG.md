# Changelog

Human-curated release notes. Earlier 0.9.x notes also live on the
[GitHub releases](https://github.com/benjsmith/switchbay/releases) page.

## 2026-12-31 — v0.48.0

**Migration:** none.

Works with curiosity-engine v1.11.3
(3c169fd5cc15b923c204564c01958fbe0f3e0dd4), curiosity-merge v0.9.0
(b18ec5ca59d355e4df5975c3262be0b266744cc9), and okstratr 0.5.0.

### Added

- **Product profile Settings.** Settings is a catalog. The left side
  lists the five presets, custom profiles, and New custom profile.
  The right side edits identity, surfaces, defaults, and wiki and
  ontology. Changes save as they are made. There is no Save button.
  Undo reverses the last change. Restore defaults is always visible:
  a preset restores the built-in profile, and a custom profile
  restores the settings stored when it was created. Workspace and
  Global sit in the header. The first switch to Global asks Yes or
  No when Workspace-scoped peers exist, and lists those paths. On a
  phone the catalog opens as a full-screen sheet with a compact
  profile picker. (#117)

## 2026-12-30 — v0.47.0

**Migration:** none.

Works with curiosity-engine v1.11.3
(3c169fd5cc15b923c204564c01958fbe0f3e0dd4), curiosity-merge v0.9.0
(b18ec5ca59d355e4df5975c3262be0b266744cc9), and okstratr 0.5.0.

### Added

- **Product glyph.** The top-left chrome shows the product glyph on
  its own. The glyph is coloured to match the product name in light
  and dark, and it still opens the product dropdown. (#111)
- **Phone layout.** On a phone, Power shows Tabs or Chat at full
  width, with a bottom pane bar. The Browser stays a drawer. Zen
  shows Graph or Surface one at a time, and the chat pill stays.
  Secondary top-bar actions move into a More menu. Settings and
  profile dialogs open as full-screen sheets. The product name stays
  fully readable. (#113)

### Fixed

- The verifier packet stays valid JSON. Findings that do not fit are
  named and classified in a later verify pass, so a clipped packet no
  longer starts extra investigation rounds. After the first pass
  classifies the packed rows, leftover omitted ids still schedule that
  continuation. (#112)
- After a workspace switch, Graph waits for the viewer stylesheet to
  arrive as CSS, then loads it again if the first fetch raced the
  restart. The BROWSER page list keeps its styled layout under every
  profile, including Assistant's Zen Browser. (#112)
- Classic Graph depends on curiosity-engine v1.11.3 for finite node
  transforms and a skipped 0×0 viewBox. (#112)
- Figure pages must embed their image. Wiki health flags a figure
  page that only describes the chart. Evidence and entity pages with
  the same title reuse the existing page. (#112)
- Large-wiki Atlas work stays off the event loop. Filesystem wikilink
  edges are collected in one pass, so the sidebar link count is the
  real edge count. (#112)
- An identical report is written once. (#112)
- Rewriting an open slideshow under the same slug reloads the slide,
  not only the title. (#112)
- The MLX server allows the wiki-health answer length, records the
  served model id, and a failed check cools the provider down. An
  already-running server that still has the old 512-token cap is
  restarted. (#112)
- `/embed/ce/api/wiki-health` answers the same as `/api/wiki-health`.
  (#112)
- Stop checks thread ownership off the event loop. The conversations
  schema is applied once per database file. (#112)
- **Permission card.** A permission card stays up, including its
  deny-reason field, when the pending-permission snapshot returns
  after the card arrived. (#114)
- A late product or mode response no longer restores default
  surfaces, so Browser stays in Assistant's Zen menu after a profile
  change. (#116)

## 2026-12-29 — v0.46.0

**Migration:** none.

Works with curiosity-engine v1.11.2
(33340a56e3545d115f330fa1b463403f6b947500), curiosity-merge v0.9.0
(b18ec5ca59d355e4df5975c3262be0b266744cc9), and okstratr 0.5.0.

### Added

- **RCA desk.** Engineer includes an RCA desk. `/rca` starts an
  investigation that gathers observations, proposes causes, checks a
  cause against the evidence, and writes the findings. `/rca` has its
  own tool palette. When the brief needs a paper, a vendor note, or a
  public incident write-up, the desk can use Research to search and
  fetch those sources. (#109)
- **Science hides.** Scientist hides the Table tab, Live Preview, and
  the Code desk. Overview does not offer Start Preview. A literature
  review on `/research` searches papers. (#109)
- **Assistant stays on Zen.** Assistant locks the Zen layout. The
  Power/Zen toggle stays off, the right pane shows Agents and Chat,
  and the walkthrough stays on Zen. Settings keep Sharing and hide
  packs, MCP servers, the Pi harness, wiki health detail, and comms
  streams. (#109)

## 2026-12-29 — v0.45.1

**Migration:** none.

Works with curiosity-engine v1.11.2
(33340a56e3545d115f330fa1b463403f6b947500), curiosity-merge v0.9.0
(b18ec5ca59d355e4df5975c3262be0b266744cc9), and okstratr 0.5.0.

### Fixed

- **Classic Graph no longer opens blank.** The first open measures the
  graph SVG after the pane has a size, so the view is no longer an
  empty `viewBox="0,0,0,0"` until the window is resized. (#107)
- **Switching to Coder opens its landing tab.** A profile switch moves
  to that profile's landing tab when the tab is visible. For Coder
  that tab is Live Preview. (#107)
- **The editor hint follows the visible tabs.** The empty Editor hint
  mentions the Graph tab only when Graph is shown. (#107)
- **Classic graph and legend use the theme palette.** Custom type
  colours on the classic graph and in the legend follow the light and
  dark palette. (#107)
- **Custom types appear in the sidebar.** Declared custom
  meta-ontology types are listed in the left page list. (#107)
- **Wiki-root pages are classified by frontmatter type.** A page at
  the wiki root whose frontmatter names a declared type is listed
  under that type. (#107)
- **The profile dropdown is opaque.** The list has a solid background,
  and the selected row has a clear outline in dark mode at 320px.
  (#107)
- **Settings modal actions stay visible.** Cancel, Save, and the
  Global Yes/No row stay on screen at 1440×900. (#107)
- **Atlas fits on first render.** Atlas fits its nodes when the canvas
  first has a size, and the grey edge vignette is removed. (#107)

## 2026-12-29 — v0.45.0

**Migration:** existing workspaces stay on Workbench and are not given
a meta-ontology file.

Works with curiosity-engine v1.11.2
(33340a56e3545d115f330fa1b463403f6b947500), curiosity-merge v0.9.0
(b18ec5ca59d355e4df5975c3262be0b266744cc9), and okstratr 0.5.0.

### Added

- **Product profiles.** Switch Bay ships Workbench, Coder, Scientist,
  Engineer and Assistant. Each profile chooses which tabs, desks and
  Settings groups a workspace shows, plus defaults such as the graph,
  wiki and landing tab. Chat, the rail, Settings and the model picker
  stay available on every profile. A custom definition can be added
  beside the shipped presets. (#105)
- **Gemstone chrome and profile list.** The top left shows a gemstone
  glyph and `switchbay |` plus the current profile name. That control
  opens the profile list. (#105)
- **Workspace and Global profile settings.** Settings in the profile
  list opens a modal that can save edits for this workspace or for
  every workspace on the profile. Saving Global asks Yes or No when
  one or more of those workspaces are Workspace-scoped. Yes moves them
  to the Global customization. No leaves them as they are. (#105)
- **Create a profile.** **+** asks for a name and creates a profile
  that starts from Workbench. (#105)
- **Admin lock and allow.** An admin file can pin the profile with
  `lock`, `definition` and `allow`. Admin feature flags still win: a
  profile cannot turn sharing or egress back on when the admin file
  turned them off. (#105)
- **Meta-ontology for new workspaces.** A newly registered workspace
  receives a default meta-ontology file when that file is absent.
  Extra page types get a stable colour in the graph and the file
  browser, with a light value and a dark value. (#105)
- **New workspaces take the last-used profile.** The last profile set
  becomes the default for a newly created workspace. (#105)

## 2026-12-26 — v0.44.1

**Migration:** none. On the next health pass, a living page whose
leftover dated errata from v0.43.0 or v0.43.1 can be folded gets the
latest wording in the page body. A living page whose block cannot be
folded keeps its existing errata. A decision record keeps leftover
errata until a newer decision record states the replacement claim.

Works with curiosity-engine v1.11.2
(33340a56e3545d115f330fa1b463403f6b947500), curiosity-merge v0.9.0
(b18ec5ca59d355e4df5975c3262be0b266744cc9), and okstratr 0.5.0.

### Changed

- **Companion wiki pages stay current.** When the project wiki health
  pass finds a stale claim on a living page, it rewrites that claim in
  place and records the old text, new text, date, commits, pull request,
  branch, and worktree in the companion store journal. Decision records
  keep their original wording. When a newer decision record already
  states the replacement claim, the older record gets a short
  `Superseded by [[...]]` pointer. If that newer page is missing, a
  later pass adds the pointer once it finds one. Living pages that
  already have dated errata blocks from v0.43.0 or v0.43.1 have the
  latest wording folded into the page on the next pass when the block
  can be folded; the earlier blocks move into the journal. A living
  page whose block cannot be folded keeps its existing errata. A
  decision record with leftover errata keeps its original claims. When
  a newer decision record states the replacement claim, the leftover
  blocks come off and the pointer is added. Until that page exists,
  the decision record keeps its errata. The Current State banner still
  refreshes after **Check now**, and unsaved edits are left alone.
  (#97)

## 2026-12-26 — v0.44.0

**Migration:** none. Saved prompts live in a new JSONL file in the
Switch Bay config directory. The first time that file is needed,
Switch Bay writes a starter copy.

Works with curiosity-engine v1.11.2
(33340a56e3545d115f330fa1b463403f6b947500), curiosity-merge v0.9.0
(b18ec5ca59d355e4df5975c3262be0b266744cc9), and okstratr 0.5.0.

### Added

- **Settings more info links.** Models, Voice, Agents and tools,
  Workspace, and Thread sharing each have a **more info** link. The
  link closes Settings, opens a new rail thread, and sends the
  matching `help` prompt with the model currently chosen in the rail.
  Those prompts ask for the documentation that matches the installed
  version. If the help prompt cannot be loaded, the rail shows the
  error. (#98)
- **Saved prompts in one JSONL file.** Prompts live in
  `~/.config/switchbay/prompts.jsonl` on Linux and macOS, and in
  `%LOCALAPPDATA%\switchbay\config\prompts.jsonl` on Windows.
  Settings → Sharing → Thread sharing → **Open saved prompts** opens
  the file in the Editor. Each record is one JSON object with
  `section`, `name`, and `prompt`. `description` is optional and
  appears in autocomplete. A line whose first non-space character is
  `#` is ignored, and so is a blank line. A malformed line is skipped
  and reported; the other records still load. The starter file
  includes the Settings help prompts and a commented example of a
  custom section. (#98)
- **`/prompts` runs a saved prompt.** Use `/prompts <section> <name>`.
  After `/prompts `, autocomplete lists sections. After a section, it
  lists that section's prompts and, when a prompt has variables, the
  names it needs. Pass values as a comma-separated list in square
  brackets, in the order the names first appear, for example
  `/prompts deck latest [alpha,2026-Q3,2026-Q4]`. `{VERSION}`,
  `{DOCS_TAG}`, `{DOCS_BASE}`, and `{DOCS_BLOB}` are filled from the
  installed version. (#98)
- **The rail asks for omitted variables.** If a required variable is
  left out, the rail asks for the values by name and waits on that
  thread. The next reply in the same thread fills them and runs the
  prompt. `/prompts cancel` stops the wait. A reply in another thread
  does not fill the prompt. A wrong value count is reported, and the
  prompt is not run with blanks. (#98)

### Changed

- **Thread sharing help is rewritten.** Settings → Sharing → Thread
  sharing now says what sharing is for, that messages and files are
  encrypted on this machine before they leave, and how to enable it:
  paste a sync server URL on a shared network, or start your own sync
  server and share an invite link. Then choose Share on the thread
  bar. The Switch Bay UI stays on this machine and is not shared.
  (#98)

## 2026-12-26 — v0.43.2

**Migration:** the sync server listens on local port `8443` again.
The documented Docker mapping is `-p 8443:8443`. Tailnet Live Preview
moves from `8444` to `8769`. If a tailnet preview URL still uses
`8444`, open the same path on port `8769`. A leftover UI mapping on
tailnet `8443`, or on a custom `SWITCHBAY_TAILSCALE_UI_PORT`, is
turned off. When sharing is configured, Switch Bay then publishes the
sync server on tailnet `8443`.

Works with curiosity-engine v1.11.2
(33340a56e3545d115f330fa1b463403f6b947500), curiosity-merge v0.9.0
(b18ec5ca59d355e4df5975c3262be0b266744cc9), and okstratr 0.5.0.

### Changed

- **The local Switch Bay UI stays on `8765` and is never published.**
  A request whose Host or Origin is this machine's tailnet name is
  refused. The owner's Live Preview tab keeps using the local
  `<workspace>.localhost` URL. (#99, #102)
- **Switch Bay publishes the sync server on tailnet `8443`.**
  `switchbay sync-server`, `SWITCHBAY_SYNC_PORT`, and the Docker image
  listen on `8443` unless `--port` says otherwise. When sharing is
  configured with this machine's tailnet sync URL, Switch Bay publishes
  tailnet `8443` to local `8443`. It learns this machine's tailnet name
  from Tailscale when the host variable is not set. A sharing URL for
  another machine does not publish this machine's sync server. A
  loopback URL saved in Settings means the sync server is on this
  computer, and Switch Bay publishes it when this machine's tailnet
  name can be learned. A loopback URL copied from an invite does not
  publish. Invites for a thread hosted here carry this machine's
  tailnet sync URL. A leftover UI mapping on tailnet `8443`, or on a
  custom `SWITCHBAY_TAILSCALE_UI_PORT`, is turned off. A mapping that
  points at something else is left in place and reported. Funnel stays
  refused, and leftover UI mappings are still turned off while Funnel
  is on. (#99, #102)
- **Live Preview uses tailnet port `8769`.** Remote preview forwards
  tailnet `8769` to local `8769`. A collaborator opens
  `https://<host>.<tailnet>.ts.net:8769/<workspace>/`. A trusted
  `Tailscale-User-Login` is enough; the first accepted request sets
  the preview session cookie. The owner copies that link from Live
  Preview with **Copy tailnet preview link**. If an older preview
  mapping is still on `8444` and points at the local preview listener,
  Switch Bay moves it to `8769` when it publishes preview, turns off
  `8444` only for that preview mapping, and notifies the owner in the
  rail and the daemon log. A foreign `8444` mapping is left in place.
  (#99, #102)
- **Shared threads keep a spare copy of the encrypted log.** While the
  current relay is online, participants copy the log. One relay assigns
  message order. If that relay goes offline, Switch Bay fails over only
  to a standby that is already reachable and already has the log. If
  no reachable standby exists, a member can ask the others whether
  someone already running Tailscale for Switch Bay can host the path.
  A machine that is not running Tailscale ignores the request, and the
  asker is not told who was skipped. Accepting asks that person to
  share tailnet access. Switch Bay does not change tailnet policy.
  Ownership transfer stays a role change and does not move the relay.
  (#102)
- **Sharing flow wording and join behaviour.** Settings → Sharing
  explains that the UI is not shared and shows the tailnet sync URL
  example. The share panel puts Join near the top, uses clearer
  invite and role wording, and can copy an invite link. After a
  successful join, the daemon focuses the new shared thread and the
  joining user's view updates without a reload. Joining with an
  invite saves the server URL from the invite when none is set yet.
  That saved invite URL does not make the joining machine publish a
  sync server. (#99, #102)

## 2026-12-22 — v0.43.1

**Migration:** none. A plain repo that already has an untracked
`.workbench/` folder from v0.43.0 keeps writing UI state there until
that folder is removed.

Works with curiosity-engine v1.11.2
(33340a56e3545d115f330fa1b463403f6b947500), curiosity-merge v0.9.0
(b18ec5ca59d355e4df5975c3262be0b266744cc9), and okstratr 0.5.0.

### Fixed

- **Plain git repos stay clean.** UI-focus and selection state for a
  plain folder or git repo is now kept in Switchbay's machine-local
  workspace state directory, so opening the repo no longer creates an
  untracked `.workbench/` folder. Workspaces that already have a
  `.workbench/` folder keep using it. A plain repo that already has an
  untracked `.workbench/` from v0.43.0 keeps writing there until that
  folder is removed. (#96)
- **Check now refreshes Current State.** After **Check now**, the
  banner waits for the background health pass to finish, then refreshes
  the Current State banner and reloads the open page. If the page has
  unsaved edits, the editor is left alone and the banner offers a
  **Reload** button instead. If you switch to another page or workspace
  while the pass runs, the result is ignored. A timeout, a status
  error, or a failed Current State refresh is reported instead of being
  shown as a success. (#96)
- **Additional worktrees pick up the shared companion wiki.** A
  worktree with no Wiki setting of its own now turns Wiki on when the
  repository's shared companion store records that Wiki was enabled.
  The record is written only after Enable succeeds and cleared when
  Wiki is disabled, so health passes and failed Enable attempts do not
  turn Wiki on, and disabling Wiki on the main checkout is respected by
  other worktrees. Wikis enabled under v0.43.0 have no such record yet;
  it is added the next time the enabled main checkout is opened, after
  which other worktrees inherit it. (#96)
- **Overview no longer hides Graph in the tab strip.** When Overview is
  the active tab, the tab strip stays at its start, so Graph is no
  longer scrolled off the left edge. (#96)
- **Health passes share the companion store lock.** Health passes now
  take the same `.project-kg.lock` as companion wiki writes, so the
  two cannot change one store at the same time. (#96)

## 2026-12-22 — v0.43.0

**Migration:** none. Enable Wiki on a plain coding workspace now creates
a companion wiki outside the repository. Existing in-repo wiki
workspaces are unchanged.

Works with curiosity-engine v1.11.2
(33340a56e3545d115f330fa1b463403f6b947500), curiosity-merge v0.9.0
(b18ec5ca59d355e4df5975c3262be0b266744cc9), and okstratr 0.5.0.

### Added

- **Companion project wiki stored outside git, shared across
  worktrees.** Enable Wiki on a coding workspace attaches Curiosity
  Engine as a companion project knowledge graph under
  `<state>/project-kg/<repo-key>`; `git status` stays clean. The
  repo key comes from the normalized `origin` URL, then the root commit
  SHA, then the workspace path, so every `git worktree` and branch
  checkout of one repository shares one graph. Each companion write
  records the worktree path, branch, and time. Writes use a file lock
  and recover from a torn journal tail. `"wiki": { "store": "repo",
  "path": "..." }` in the workspace settings points the companion at a
  separate private wiki repository instead; invalid stores and path
  traversal are rejected. Status is available from
  `GET /api/workspaces/project-kg`, the workspace Overview, and
  `/api/mode`. Live Preview origins stay keyed by workspace path, so
  two checkouts can still preview side by side. (#93)
- **Per-workspace source toggles for non-code ingestion.** Overview and
  Settings → Workspace show five toggles stored as `wiki.sources`:
  chat insights, local docs, stakeholders, and design decisions (on by
  default) and GitHub PR evidence (off by default). Routes:
  `GET/POST/PATCH /api/workspaces/wiki/sources`. Code files are never
  ingested as content, even when named explicitly. The check resolves
  symlinks, recognizes extensionless shebang scripts and
  Dockerfile-style names, and handles Windows trailing dots and stream
  suffixes. The graph links to code by path, commit, and line range
  instead. (#95)
- **Enterprise policy for ingestion.** Under the enterprise profile,
  the job check enforces allowed providers and models, residency, and
  whether GitHub PR content may be fetched. A setting that policy
  forbids is locked, other toggles stay editable, and unrelated stored
  keys under `wiki.sources` are preserved. The job check and the
  code-file guard are not yet called by a live ingestion job; they are
  the gate for a later ingestion job. (#95)
- **Wiki health pass for the companion wiki.** A read-only git watch on
  the tracked branch triggers when it moves 20 commits past its
  watermark or a merge lands, then waits for a 10-minute quiet period.
  It checks pages for stale or contradicted claims and appends dated
  errata blocks to the affected pages; original page content is never
  rewritten. A Current State index is rebuilt from the pages and
  errata. (#94)
- **Current State banner and Check now.** Companion wiki pages show a
  collapsible Current State banner with a **Check now** action to run
  the health pass on demand. They are not shown on other wiki pages.
  (#94)

## 2026-12-22 — v0.42.0

**Migration:** none. Remote Live Preview stays off until
`SWITCHBAY_TAILSCALE_SERVE=1`.

Works with curiosity-engine v1.11.2
(33340a56e3545d115f330fa1b463403f6b947500), curiosity-merge v0.9.0
(b18ec5ca59d355e4df5975c3262be0b266744cc9), and okstratr 0.5.0.

### Added

- **Remote Live Previews use a second Tailscale Serve port.** The UI
  stays on `8443` and previews are published on `8444`
  (`SWITCHBAY_TAILSCALE_PREVIEW_PORT`). The preview port forwards only
  to the preview listener on `127.0.0.1:8769`, is tailnet-only, and
  refuses Funnel. Remote requests need a loopback peer, a matching
  tailnet Host, and a `Tailscale-User-Login` identity. Redirects from
  the preview server are rewritten under `/<workspace>/`. Serve ports
  are turned off when the daemon exits. See `docs/remote-preview.md`.
- **Enterprise preview command policies.** Org `denied_commands`,
  `allowed_commands`, and `allow_user_approvals` override workspace
  approvals. An allow rule pins argv, cwd, script hashes, env,
  `env_files`, and `permissions_policy`.
- **Preview audit log.** Declare, approve, deny, start, restart, and
  stop events are appended to `preview/audit.jsonl` before the matching
  action. Enterprise refuses the action if the write fails.
- **Single-use preview-origin token.** `POST /api/preview/origin-token`
  issues a short-lived token bound to one origin, workspace, and actor.
  `/_sb/_auth` exchanges it for a host-only cookie.

### Changed

- **Live Preview UI polish.** The toolbar, status pills, server
  selector, and approval card use the Atlas theme. The approval card
  collapses after Allow once and returns when a Restart needs
  approval; approving it restarts the server. The selector shows the
  detected server name while approval is pending. An expandable
  `Errors (N)` drawer shows local timestamps, Send to thread, and
  Clear.

## 2026-12-21 — v0.41.0

**Migration:** none. Live Preview reads a local `preview.json` in
machine state. Existing workspaces gain a Live Preview tab.

Works with curiosity-engine v1.11.2
(33340a56e3545d115f330fa1b463403f6b947500), curiosity-merge v0.9.0
(b18ec5ca59d355e4df5975c3262be0b266744cc9), and okstratr 0.5.0.

### Added

- **Live Preview runs declared workspace servers in an isolated
  origin.** The daemon starts a preview listener on
  `127.0.0.1:8769` (`SWITCHBAY_PREVIEW_PORT`) beside `:8765`.
  Each workspace is served at `http://<label>.localhost:8769/`.
  Companion servers mount under `/_sb/<id>/`. Requests to the
  daemon that carry a preview Origin are refused.
- **Exact-command approval before a preview server starts.** The
  Live Preview tab shows argv, cwd, env keys, resolved scripts,
  who declared the command, and what changed on re-approval.
  Allow once, Allow always, and Deny are explicit. Unapproved
  starts do not spawn a process. Agents can declare servers and
  custom tabs locally; they cannot start an unapproved command.
- **Overview Start Preview launches or detects a server.** Declared
  servers show live state with Start or Open. Manifest validation
  warnings appear on Overview. Custom tabs bound to a preview
  server render that Live Preview directly.

## 2026-12-21 — v0.40.0

**Migration:** none. Existing wiki workspaces keep Graph (or Intro) as
the landing tab. Plain workspaces open on Overview.

Works with curiosity-engine v1.11.2
(33340a56e3545d115f330fa1b463403f6b947500), curiosity-merge v0.9.0
(b18ec5ca59d355e4df5975c3262be0b266744cc9), and okstratr 0.5.0.

### Added

- **Overview is the default landing tab for a plain workspace.** It
  shows the folder name, resolved path, and current git branch, plus
  preview servers, active runs, and wiki status. Enable Wiki turns
  wiki scaffolding on. Start Preview explains that preview servers
  will appear here once a manifest is configured. Open Editor launches
  the workspace in the IDE chosen in Settings → Workspace. Wiki
  workspaces keep their current landing tab and can still open
  Overview.
- **`editor.external` chooses the IDE Open Editor launches.** Presets
  are Cursor, VS Code, Zed, Windsurf, or a custom command/URL
  template. The daemon validates the workspace is registered and
  starts the editor without a shell.
- **Custom tabs bind to a file or a preview server.** A custom tab
  now names its target, so it no longer opens as an empty pane. A
  bound file tab shows text, images, and HTML, with clear states
  while the file syncs or is unavailable. A tab with no target, or
  whose target is missing, shows a panel that names the tab and the
  missing target, with Bind to a file, Bind to a preview server, and
  Remove tab. File paths outside the workspace are rejected.
- **Pop any tab out into its own window.** Right-click a tab and
  choose Pop out. The window remembers its size and position, falls
  back to the default position when a monitor is gone, and survives a
  reload of either window. The tab stays in the strip marked as popped
  out, with Focus window and Return to window. Removing the tab closes
  its window.
- **A live progress strip sits in the thread while a run is active.**
  It shows the current step, elapsed time, files touched, and tool
  count in both Power and Zen. Stop cancels the run and its tool
  processes. Steer sends a one-line message that shows Queued for next
  step, then Delivered at the next safe point between tool calls. If
  the run ends first, it shows Not delivered with Send as follow-up.
  The strip comes back after a page reload mid-run.

### Fixed

- **Stop reaps the whole tool process tree on Windows.** Cancel now
  walks descendants and `taskkill /T` while the leader is still alive,
  so a grandchild cannot survive Stop. Stop also finishes the run if
  cancel lands after the run is registered and before the provider
  loop starts. The run task is cancelled before the tool tree is
  killed, so a killed command cannot complete the turn as success.

## 2026-12-21 — v0.39.0

**Migration:** plain folders now open as `plain` workspaces with the
wiki off. A folder that already has `wiki/`, or an existing legacy
`<workspace>/.workbench/mode.json`, still resolves to `wiki` so current
wiki workspaces keep their tabs and chrome. New `mode.json` writes go
to the machine-local state dir unless that legacy file is already
present.

Works with curiosity-engine v1.11.2
(33340a56e3545d115f330fa1b463403f6b947500), curiosity-merge v0.9.0
(b18ec5ca59d355e4df5975c3262be0b266744cc9), and okstratr 0.5.0.

### Added

- **Wiki scaffolding is opt-in.** Opening or adding a folder no longer
  runs Curiosity Engine `setup.sh`. Settings → Wiki can turn the wiki
  on or off. Turning it off hides wiki tabs and wiki chrome and leaves
  any wiki files on disk. Graph, Editor, Table, Sheet, Plot, Sketch,
  and Library can be pinned back on a plain workspace.

### Changed

- **Plain workspaces start with Projects and Agents.** Wiki-oriented
  tabs stay unpinned until you pin them or enable the wiki.
- **`mode.json` defaults to the machine-local state dir.** Opening a
  coding folder no longer writes that file into the repository.

## 2026-12-21 — v0.38.3

**Migration:** none. Sharing stays off until you set a sync server
URL, or until an admin file sets one.

Works with curiosity-engine v1.11.2
(33340a56e3545d115f330fa1b463403f6b947500), curiosity-merge v0.9.0
(b18ec5ca59d355e4df5975c3262be0b266744cc9), and okstratr 0.5.0.

### Changed

- **The Auto-mode model allowlist is global by default.** The list
  is stored in global settings and applies to every workspace, so a
  newly opened or registered workspace uses the same models instead
  of starting from its own list. The allowlist box in Settings and
  on the Agents dashboard has a Global / Local toggle at the top.
  Hovering over it explains the two scopes. Local copies the current
  list into an override for that workspace only; switching back to
  Global removes the override and restores the shared list.
  Workspaces that already stored their own list keep it as a local
  override.

### Fixed

- **Concurrent allowlist changes no longer overwrite each other.**
  Allowlist writes, including re-enabling a provider, are serialized
  under one lock, so simultaneous changes all take effect. The
  allowlist controls are disabled while a save is in progress, and a
  failed save shows a short hint. An unknown scope is rejected
  instead of clearing a local override.

## 2026-12-21 — v0.38.2

**Migration:** none. Sharing stays off until you set a sync server
URL, or until an admin file sets one.

Works with curiosity-engine v1.11.2
(33340a56e3545d115f330fa1b463403f6b947500), curiosity-merge v0.9.0
(b18ec5ca59d355e4df5975c3262be0b266744cc9), and okstratr 0.5.0.

### Fixed

- **Switching workspaces is immediate.** The rail and chat switch to
  the new workspace at once and load its threads, wiki, and settings
  in the background, with rollback to the previous workspace if the
  switch fails. Each page load uses its own client id, the daemon
  caps client sequencing, a failed switch restores the earlier
  transcript, and a late thread-list response no longer overwrites
  the thread you already opened.
- **Zen and Power keep their split layout during a wiki rebuild.**
  Toggling between Zen and Power no longer tears down the
  curiosity-engine embed, so a large wiki is not reloaded each time.
  The host layout stays locked while the embed's stylesheet is
  loaded, and the graph canvas is re-measured after the mode
  changes. Zen keeps its 50/50 split and Power its rail.
- **The Settings dialog is readable, and the speech model dropdown
  is never empty.** The dropdown listed no models whenever download
  was locked, before provider policy loaded, or without the voice
  extra. It now always lists the pinned Whisper models with their
  installed or not-installed status. The dialog is wide enough for
  the Engine and Speech model controls, and its sections (Models,
  Voice, Agents, Workspace, Sharing) have jump buttons. Admin and
  enterprise gating is unchanged.
- **Wiki health "Fix in the background" no longer fails with a 404.**
  With the graph open, the embed's fetch shim sent
  `/api/wiki-health/decide` to the embedded wiki, which returned
  Not Found. `/api/wiki-health`, `/api/curate-cap`,
  `/api/curate-usage`, `/api/voice`, `/api/thread-sync`,
  `/api/act`, and `/api/exports` are now reserved for the daemon,
  and a test fails if a daemon `/api/*` route is not reserved.
- **The Atlas is no longer blank on a large wiki.** This ships with
  curiosity-engine v1.11.2.

## 2026-12-20 — v0.38.1

**Migration:** none. Sharing stays off until you set a sync server
URL, or until an admin file sets one.

Works with curiosity-engine v1.11.1
(45feaa082e8bf177ab8dd1b85102a50a4394bfef), curiosity-merge v0.9.0
(b18ec5ca59d355e4df5975c3262be0b266744cc9), and okstratr 0.5.0.

### Fixed

- **`switchbay sync-server` accepts its own flags.** The top-level
  CLI treated `--http`, `--host`, `--port`, `--data`, and the other
  server flags as unknown arguments, so the documented
  `python -m switchbay sync-server --http --host 127.0.0.1 --port 8443 --data ./sync-data`
  command failed. `sync-server --help` also showed a stub usage line
  instead of the server's flags. The nested `sync-server` parser now
  receives those arguments, including `--help`.
- **`/thread-history revive` accepts an all-digit thread id prefix.**
  Hex thread ids can start with seven decimal digits. Revive treated
  any all-digit target as a list number and refused a prefix such as
  `5399459`. A number that is not a current list index is now matched
  as an id prefix.

## 2026-12-20 — v0.38.0

**Migration:** none. Sharing stays off until you set a sync server
URL, or until an admin file sets one. Existing threads stay on this
machine. Voice chat is unchanged.

Works with curiosity-engine v1.11.1
(45feaa082e8bf177ab8dd1b85102a50a4394bfef), curiosity-merge v0.9.0
(b18ec5ca59d355e4df5975c3262be0b266744cc9), and okstratr 0.5.0.

### Added

- **Shared threads.** Share the thread you are looking at from the
  rail. An owner can add a colleague from the server directory, or
  send a signed invite that expires in 24 hours. Roles are owner,
  editor, and viewer. A viewer can read and cannot post. See
  [Thread sharing](docs/thread-sharing.md).
- **Self-hosted sync server.** `switchbay sync-server` stores
  ciphertext and fans it out over HTTPS and WebSocket. SQLite is the
  default. Postgres is selected with a connection URL. A Dockerfile
  is included. The server does not see message text or file bytes.
  The directory lists members who have registered a key. Presence
  shows who is online and when a shared agent is running.
- **Shared agents.** An editor saves a named agent on the thread and
  invokes it with an `@` mention, then confirms. The agent runs on
  the invoker's machine, or on a designated host when that host is
  online. The invoker pays the token cost and uses their own model.
  The reply is posted with the agent name.
- **Personal agent side-thread.** Each member can open a private
  side-thread linked to the group. It can read the group log. Its
  own turns stay on that machine. A draft for the group posts with
  one tap. Auto-post of concise updates is off until you turn it on.
- **Parallel local threads.** Any member, including the owner, can
  attach several local threads to one group thread. They start
  private. Marking one visible shows its title to teammates; its
  messages still stay on that machine.
- **Cross-thread messages.** `@` plus a group thread name sends a
  targeted message to that group. An owner can merge two group
  threads with full history or future messages only. A local thread
  can `@` another local thread of the same member, and cannot
  message another member's local thread.
- **Several owners.** An owner can promote another owner and can
  transfer ownership and hosting. The audit log records the transfer.
- **Archived threads.** Closing a shared thread asks for confirmation.
  The thread stays in `conversations.db`. `/thread-history list` opens
  a History tab; `/thread-history revive` restores a thread by list
  number, id, or name. Reviving a shared thread resumes sync.
- **Offline queue.** Replies typed while the server is unreachable
  wait in `conversations.db` and send on reconnect. The server
  numbers them in arrival order.
- **Encrypted attachments.** Files are encrypted with the thread key
  before upload. The default limit is 25 MB. Retention is optional.
- **Member removal.** Removing someone revokes them on the server,
  closes their live connection, and rotates the thread key. Older
  messages stay readable to the people who remain.
- **Enterprise lock.** `features.thread_sharing` and `thread_sync`
  in the admin file can turn sharing off, limit the backend to the
  self-hosted server (Teams and Slack names are reserved), and lock
  the server URL. Optional OIDC on the sync server checks a bearer
  token before a device key is accepted.

### Changed

- **Shared-thread tools.** Web, Browser use, and Computer use stay
  off in a shared thread, including after a join. Remote lines are
  untrusted context. A local assistant reply is not posted to the
  group unless a shared agent was invoked or you post a draft.
  A private local thread does not publish its title. A designated
  host starts a shared agent only after the invoker confirms.
- **Voice in a shared thread.** Voice chat speaks your own
  linked-agent replies and shared-agent replies you invoked. Remote
  messages are not spoken. Dictation still waits for Send.
- **Shared-thread review fixes.** A private local thread does not
  publish its title. A shared-agent mention stays local until you
  confirm. Viewers cannot invoke a shared agent, and they can open a
  local thread. Posted drafts and merged lines show on the sender's
  rail. Presence keeps `agent running` for the length of the run.
- **Sharing stays off the local path.** The rail hides Share when
  policy turns sharing off. The sync pump and ordinary local chat
  do not open sharing storage until sharing is enabled.

## 2026-12-20 — v0.37.0

**Migration:** none. Voice chat stays off until you start it. Local
voice needs `make sync-voice` and the speech models on disk. Dictation
uses those models when they are present.

Works with curiosity-engine v1.11.1
(45feaa082e8bf177ab8dd1b85102a50a4394bfef), curiosity-merge v0.9.0
(b18ec5ca59d355e4df5975c3262be0b266744cc9), and okstratr 0.5.0.

### Added

- **Local on-device voice.** When the voice extra and the speech
  models are on disk, voice chat listens with Whisper and speaks with
  Kokoro on this machine. Auto still prefers native Grok Voice when
  that path is available, then local, then the browser. The
  microphone stays in the browser. Settings → Local voice picks the
  engine and the speech model, and can download the pinned files.
- **Turn taking.** A finished line is sent after a short pause. A
  line that ends mid-clause waits longer. Tap the listening line, or
  press Space, to send at once. Talking over a reply pauses it.
  Stop cues drop the rest; other speech queues and then resumes,
  with Pivot now and Resume on the status line.
- **Dictation on the local listener.** The microphone streams through
  the same on-device speech model when those files are present, and
  still only types into the box.

## 2026-12-18 — v0.36.0

**Migration:** none. Dictation is unchanged. Voice chat stays off
until you start it. Browser use and Computer use are unchanged.

Works with curiosity-engine v1.11.1
(45feaa082e8bf177ab8dd1b85102a50a4394bfef), curiosity-merge v0.9.0
(b18ec5ca59d355e4df5975c3262be0b266744cc9), and okstratr 0.5.0.

### Added

- **Voice chat.** The waveform on the rail and in Zen chat listens
  and speaks. The microphone beside it is still dictation: it types
  into the box, and you send. The call stays on the thread where it
  started. On the browser path, what you say is a chat message, and
  the microphone audio goes to the browser's speech service. On
  native voice, only a task handed to the model is written into the
  thread, and the whole reply is spoken when that turn finishes.
  If the thread is already streaming, the next thing you say waits.
  The row wraps on a narrow window.
- **Native Grok voice when it is actually selected.** With the xAI
  provider, grok-4.7, and a key saved in Settings, Grok Voice listens
  and speaks and the selected model does the work. The key is not
  sent to the page. Grok Build speaks through the browser: the
  `grok` command has no voice channel, so the call stays on the
  subscription and does not call the Voice API. An API key in the
  environment is not read for voice.
- **The model warning names voice.** If the selected model is
  unlikely to handle voice chat, browser use, or computer use, the
  picker and the composer say so, and they name every one of those
  that is on. grok-4.7 does not warn.

## 2026-12-18 — v0.35.0

**Migration:** none. Browser use still starts off. The Act browser
does not start, and its tools are not offered, until Browser use is
on for the thread you are looking at.

Works with curiosity-engine v1.11.1
(45feaa082e8bf177ab8dd1b85102a50a4394bfef), curiosity-merge v0.9.0
(b18ec5ca59d355e4df5975c3262be0b266744cc9), and okstratr 0.5.0.

### Added

- **Act browser.** With Browser use on for the thread you are looking
  at, the assistant can read a page as controls and run a short batch
  of steps in a separate browser profile for that workspace. The
  profile starts empty. Scrolling and moving run on their own. A
  reversible change on a site you have allowed can be remembered.
  Sending, paying, deleting, posting, or uploading asks every time
  and is never remembered. Reading a password store, solving a
  captcha, or turning the checks off is refused. Screenshots of
  changes and commits are kept for 30 days and removed when you purge
  that conversation. See [Local browser](docs/browser.md#act-browser).

## 2026-12-16 — v0.34.0

**Migration:** none. Approvals you already remembered stay
workspace-wide. Allow all this session still lasts until the daemon
restarts. Web, Browser use, and Computer use that were set for a
workspace stay the starting point for threads that do not have their
own yet. A new thread copies the last thread where you set those
three, unless you turn on **New threads: off** in Settings.

Works with curiosity-engine v1.11.1
(45feaa082e8bf177ab8dd1b85102a50a4394bfef), curiosity-merge v0.9.0
(b18ec5ca59d355e4df5975c3262be0b266744cc9), and okstratr 0.5.0.

### Added

- **Approvals in three scopes.** Settings → Permissions lists Turn,
  Thread, and Workspace separately. Promote widens one step. Demote
  narrows one step, onto the thread you are looking at and then onto
  its current turn. Rescind removes the approval. The list refreshes
  while Settings stays open. Allow all this session is under
  Workspace and lasts until the daemon restarts. Promote on that row
  keeps it after the daemon restarts.
- **Web, Browser use, and Computer use follow the visible thread.**
  Each thread keeps its own three settings when you bring another
  thread forward. A new thread starts from the last thread where you
  set them. Settings → Permissions has **New threads**, which can
  start all three off instead. The Permissions button in the rail
  and in Zen chat is unchanged.

## 2026-12-16 — v0.33.1

**Migration:** none. Browser use and Computer use stay off until you
turn them on for a workspace. Local browser (Settings → Local browser)
is unchanged.

Works with curiosity-engine v1.11.1
(45feaa082e8bf177ab8dd1b85102a50a4394bfef), curiosity-merge v0.9.0
(b18ec5ca59d355e4df5975c3262be0b266744cc9), and okstratr 0.5.0.

### Added

- **Browser use and Computer use, per workspace.** The rail header
  and Zen chat keep one **Permissions** button, beside where Web
  used to sit. It opens Web, Browser use, and Computer use, and links
  to Settings → Permissions, which already lists the approvals
  remembered for the workspace (Approve + remember). `/permissions`
  in the rail opens that list. Settings also shows the switches.
  Each can be on or off on its own. Both new switches start off.
  The header stays one row. While both are off, the assistant's
  tools and instructions are unchanged. Turning one on tells the
  assistant to use that mode only when it is the best way to meet
  the request, and to prefer an API or a command over the screen,
  with screenshots last.
- **A warning when the selected model is unlikely to handle the mode.**
  It appears on the model picker and again if you send a chat turn
  with the mode on. grok-4.7 does not warn, and neither does Claude's
  API, which does receive tools. A local model does. So does Gemini,
  which is not given tools.
- **Session approvals are listed.** Settings → Permissions shows
  grants that last for this session, such as Allow all this session,
  and can revoke them. Remembered approvals are unchanged.
- **Admin `features.computer_use`.** Allowed in the open profile,
  off in enterprise. When it is off, both workspace switches stay
  off. This is separate from `features.browser_use` (the local
  Playwright browser).

## 2026-12-15 — v0.33.0

**Migration:** none. Wiki health fixes now ask first when no curate usage
cap is set; turn on **Fix without asking** in Settings › Wiki health to keep
the old behaviour. Codex needs a CLI with config profiles (0.134 or later).

Works with curiosity-engine v1.11.1
(45feaa082e8bf177ab8dd1b85102a50a4394bfef), curiosity-merge v0.9.0
(b18ec5ca59d355e4df5975c3262be0b266744cc9), and okstratr 0.5.0.

### Changed

- **Codex launches use a per-launch config profile, not `-c` overrides.**
  Codex 0.175.0 deprecated `-c` and limited it to a list of old keys, so the
  MCP servers and the web-search setting no longer go on the command line.
  Each launch writes `$CODEX_HOME/switchbay-<attempt>-<id>.config.toml` (owner-only),
  passes `--profile`, and removes the file when Codex exits. Profiles that a
  killed launch left behind are removed a day later. Native web search stays
  off.
- **Claude Code and Codex log the tools they run themselves.** Claude Code
  gets PostToolUse and PostToolUseFailure hooks and Codex gets PreToolUse and
  PostToolUse hooks; each writes the tool, its arguments and its result to
  the workspace log. A retry's note lists the last 20 of them. It is a log,
  not a guard: such a call still runs if the agent repeats it. Codex's hosted
  web search is not logged (it is off). Switch Bay adds its Codex hooks, and
  passes `--dangerously-bypass-hook-trust` for them, only when you have no Codex
  hooks of your own, because that flag skips Codex's review of every hook in
  the launch. See [What a retry can repeat](docs/providers.md#what-a-retry-can-repeat).
- **Claude Code's permission hook answers in the current format.** It sends
  `hookSpecificOutput.permissionDecision` (allow or deny, with a reason) instead
  of the deprecated `{"decision": "approve"}`, and a denial also exits with code 2
  so a CLI that does not read the JSON still blocks the call. Grok Build's
  hook is unchanged.
- **Signed-in checks ask the CLIs.** Claude Code is checked with
  `claude auth status` and Codex with `codex login status` (exit codes) instead of
  reading `~/.claude.json` and `~/.codex/auth.json`. The answer is kept for 30
  seconds. The check runs without API keys, so a key in Switch Bay's
  environment no longer makes a subscription look signed in. The help text now
  says `claude auth login`.
- **Spawned CLIs no longer inherit `CODEX_API_KEY`,
  `CLAUDE_CODE_USE_BEDROCK`, `CLAUDE_CODE_USE_VERTEX` or
  `CLAUDE_CODE_USE_FOUNDRY`,** alongside the API keys that were already removed.
- **Claude Code's allowlist.** `Bash(sed:* -n*:*)` never matched (a colon inside a
  pattern is a literal), and `Bash(xargs:*)` and `Bash(awk:*)` allowed
  any command. The three are removed; Claude Code's own read-only handling
  and the rules for the commands `xargs` runs still apply. The sub-agent tool is
  denied as `Agent` as well as `Task`.
- **Default models.** Claude Code defaults to the `sonnet` alias instead of
  `claude-sonnet-4-6`. Codex's fallback is `gpt-6.2-sol` (GPT-5.5 left Codex
  for ChatGPT sign-ins on 2026-10-14); the CLI's own model list still wins
  when it exists.
- **Wiki health fixes ask first by default.** With no curate usage cap, a fix
  now waits for approval on the rail. **Fix without asking**
  (`wiki_health_auto_fix`) starts it in the background as before.
- **A curate counts against the usage cap when it is handed to a model**, not
  when it finishes, and a curate that never starts is refunded. The cap
  prompt also appears for a curate that would be the last one the cap
  allows, not only at 80%.

### Fixed

- The wiki health model check was sent with tools, kept using a provider
  that was cooling down, and retried every 10 minutes after empty replies. It
  now has no tools, skips a cooling provider, waits twice as long after each
  empty reply (up to 6 hours), and shows "unavailable" in Settings after two.
- A health fix ran on a model hired separately from the one chosen for
  curating. It now uses the curate model.
- A folder or vault event rechecked every file under it. It now rechecks
  what changed.
- A health fix that failed before changing anything held its findings for 7
  days. They are freed and the next fix waits for the provider to recover.
- A curate's commit staged every change in the wiki, including edits made
  outside it while it ran. It now commits only the pages the curate wrote.
- A Grok Build project config kept an MCP server from another workspace. The
  stale server is dropped.
- A `mode.json` without `tabs` lost its model ladder. It keeps the ladder and gets
  the default tabs.
- A provider cooldown was shown in UTC; it is now in local time with the zone
  name.
- `ce_figures regen` failed over an empty PNG left in the figure assets. The
  empty file is removed first.
- Removed an unreachable `return` in the wiki health decision code.

## 2026-12-15 — v0.32.0

**Migration:** none. Pi stays opt-in and the rail stays the default.

Works with curiosity-engine v1.11.1
(45feaa082e8bf177ab8dd1b85102a50a4394bfef), curiosity-merge v0.9.0
(b18ec5ca59d355e4df5975c3262be0b266744cc9), and okstratr 0.5.0.

### Changed

- **Every subscription CLI launch in a run is logged, and a retry is told
  about it.** For Grok Build, Claude Code, Codex and Muse Code, Switch Bay
  now writes the command line (with the prompt left out) when it starts the
  CLI and how it ended: finished, failed with its exit code, or stopped. A
  launch with no recorded end was cut off while it ran. When the run is
  retried or a node is resumed, the new launch gets a note listing the
  earlier launches and asking it to check the workspace before it redoes a
  step. The CLIs' own tools (shell, file edits, web) are still not
  recorded, so a retry can still repeat that work; see
  [What a retry can repeat](docs/providers.md#what-a-retry-can-repeat).
- **Claude Code gets the run and attempt ids in its MCP config.** Before,
  the ids reached Switch Bay's tool bridge only if Claude Code passed its
  environment on to the MCP server. Each launch in a run now gets its own
  MCP config file with the ids, removed when the launch ends.
- Muse Code has no MCP support, so it has no Switch Bay tools to record.
  It now drops any run ids from Switch Bay's own environment instead of
  passing them on.

### Fixed

- Closing a Codex stream now stops the `codex` process straight away.
  Before, the process was left to Python's garbage collector.
- A CLI that closed its output and was exiting on its own is now left to
  exit, so its own exit code is kept. Before, Switch Bay could terminate
  it first; on Windows a normal finish was then reported as "exited 1".

## 2026-12-15 — v0.31.0

**Migration:** none. Pi stays opt-in and the rail stays the default.

Works with curiosity-engine v1.11.1
(45feaa082e8bf177ab8dd1b85102a50a4394bfef), curiosity-merge v0.9.0
(b18ec5ca59d355e4df5975c3262be0b266744cc9), and okstratr 0.4.0.

### Changed

- **A retry no longer repeats Switch Bay tool calls made by a subscription
  CLI or a Pi node.** Since v0.19.0 a retry or a resumed node skipped a tool
  call that an earlier attempt of the same run had already made, but only
  when Switch Bay ran the agent loop itself. Grok Build, Claude Code and
  Codex call Switch Bay tools through its MCP bridge, and Pi nodes call them
  through Pi's tool server; neither kept the record, so a retry ran those
  calls again. Both now record each call before it runs and, on a retry,
  return the earlier result instead of running it again. A call that
  started but has no result says so and asks the agent to check its effect.
  Outside a Switch Bay run (for example the bridge used by another MCP
  client) nothing is recorded, as before.
- **The rail agent and execute nodes are told to log the other agents they run.**
  A subscription CLI's built-in tools (its own shell, file edits) and any
  agent run headless through a subscription (`grok -p`, `claude -p`,
  `codex exec`) are outside the record, so a retry can repeat that work.
  Their instructions now ask them to write the exact command to the
  workspace log before running another agent, write its outcome after, and
  check the log before running the same command again. If you need every tool call recorded,
  use a hosted API provider or a local model; see
  [What a retry can repeat](docs/providers.md#what-a-retry-can-repeat).

## 2026-12-14 — v0.30.1

**Migration:** none. Pi stays opt-in and the rail stays the default.

Works with curiosity-engine v1.11.1
(45feaa082e8bf177ab8dd1b85102a50a4394bfef), curiosity-merge v0.9.0
(b18ec5ca59d355e4df5975c3262be0b266744cc9), and okstratr 0.3.0.

### Fixed

- **A Pi node that answers a question is offered `find_wiki_pages`.** A node that
  runs in the curator package gets only the tools that are both requested and
  in the package's list, and the property search is not in that list. On a
  live rerun of the BioCure question "Which people have their office in
  Wilmington, Delaware?", the node therefore never saw the tool, and took 76
  calls and $0.33. The same question, with the tool offered, took 12 calls
  and $0.05, and its first call was the property search. A curator node whose
  requested tools include no CURATE wave tool is answering a question, and now
  gets `find_wiki_pages` as well. A CURATE wave, and a curator node with no
  requested list, get exactly the tools they got before. The rail path for
  these nodes already kept the tool.
- **The question-answering nudge no longer misses its thresholds.** It fired
  only when the call count was exactly 40, 50, 60 and so on. Calls made
  together in one turn move the count by more than one, and in the same run
  the counts read 2, 49, 64, 76, so it never fired. It now fires on the first
  footer whose count is at least 40, and again on the first footer that
  reaches each further 10 calls, once per threshold.

## 2026-12-14 — v0.30.0

**Migration:** none required. Pi stays opt-in and the rail stays the default. Wiki health is on by default (`wiki_health_checks`), and with no `curate_usage_cap` set a fix starts by itself and uses a curate run. Set the cap to be asked first, or turn the checks off in Settings › Wiki health.

Works with curiosity-engine v1.11.1
(45feaa082e8bf177ab8dd1b85102a50a4394bfef), curiosity-merge v0.9.0
(b18ec5ca59d355e4df5975c3262be0b266744cc9), and okstratr 0.3.0.

### Added

- **Wiki health: broken links and assets are found and fixed in the
  background.** A check of the active workspace's wiki covers wikilinks and
  embeds, markdown links and anchors, vault citations, figure images and
  extracted tables, and ignores code blocks. Each finding is certain or
  uncertain. On the labelled test corpus it reports 36 of 36 findings with no
  extras and no misses. A full check runs 20 seconds after a workspace opens,
  every 6 hours, or every 15 minutes where file events are not available;
  file changes are re-checked as they happen, 2 seconds after they stop,
  for the affected pages only. On a 26,700-page wiki a full check takes about
  4.4 s and a change 10 to 30 ms. An optional model check settles uncertain
  findings and malformed links on pages changed outside the app, with at most
  one small call every 10 minutes, on a subscription or local model unless a
  paid API key is explicitly allowed. A fix runs as a targeted curate that
  repoints, unlinks or regenerates; it never deletes pages. You can start the
  same fix with `/curate health`. Settings has a Wiki health panel with
  **Check now**, the rail shows a card, and the daemon serves
  `/api/wiki-health*` and reports `wiki_health` in
  `/api/core-skills/status`. See [docs/wiki-health.md](docs/wiki-health.md).
- **A daily curate usage cap.** `curate_usage_cap` in the settings is the
  most curate runs Switch Bay starts in one local day, counted across every
  workspace and every way of starting one: `/curate`, the Desks panel, the
  curate button, a schedule and a wiki health fix. Unset, the default, there is
  no limit and health fixes start on their own. With a number set, a health
  fix asks on the rail first, and a curate you start asks once 80% of the cap
  is used: raise the cap and go on, or keep it and go on only if there is
  room.
- The ml walkthrough sample now ships its vault extractions, so its pages'
  citations resolve.

### Changed

- New dependency: `watchdog` 7.1.1, for file events. It is the newest
  release at least 14 days old, has no dependencies and no published
  advisories, and ships macOS arm64 and Windows wheels.

## 2026-12-14 — v0.29.0

**Migration:** none. Pi stays opt-in and the rail stays the default.

Works with curiosity-engine v1.11.1
(45feaa082e8bf177ab8dd1b85102a50a4394bfef), curiosity-merge v0.9.0
(b18ec5ca59d355e4df5975c3262be0b266744cc9), and okstratr 0.3.0.

### Changed

- **`ce_wave_prime` returns a brief, so a CURATE wave starts reading instead
  of listing.** A wave used to open with a run of discovery calls: one
  `list_wiki_pages` per page type, `ce_epoch_summary` again although the
  prime had just run it, a `ce_sweep` for candidates, and up to four
  `load_skill` sections. On Pi that was 20 to 26 calls before the first
  write, and 23 on a 26,682-page wiki; the rail's logs show the same wave
  starting with dozens of `grep` and `list_dir` calls. The prime result now
  carries a `brief`: the page count and counts by type, the titles of the
  existing analyses and concepts (25 of each at most), the eight most linked
  pages, the five lowest-scoring pages, and in create mode the five vault
  sources that most pages cite with four of their citing pages each, and the
  link targets that have no page. It is about 5,000 characters, under half of
  the 12,000 that Pi allows a result, and adds 0.2 s to the prime on the
  230-page sample wiki and 2.7 s on the 26,682-page one (9.8 s to 12.4 s).
  The rail and Pi both call this tool, so both get it.
- **The Pi wave plan tells the model to use it.** Pick the topic from the
  brief, do not list pages by type or call `ce_epoch_summary` or the
  `ce_sweep` candidate verbs again, load the "Wiki page format" section once
  before writing, and load other sections only when the score gate rejects
  the page. The rail's CURATE prompt gains one sentence pointing at the
  brief.

## 2026-12-14 — v0.28.0

**Migration:** none. Pi stays opt-in and the rail stays the default.

Works with curiosity-engine v1.11.1
(45feaa082e8bf177ab8dd1b85102a50a4394bfef), curiosity-merge v0.9.0
(b18ec5ca59d355e4df5975c3262be0b266744cc9), and okstratr 0.3.0.

### Added

- **`find_wiki_pages`: list every page with a property, in one call.** Questions
  such as "which people have their office in Wilmington, Delaware?" want
  every page whose office says Wilmington, and `search_wiki` ranks pages by
  keyword instead. On a 26,682-page mail and calendar wiki, Pi answered that
  question correctly in 107 tool calls (58 searches and 39 page reads), 1.27
  million input tokens and about $1.00. `find_wiki_pages` takes `where`, a map
  from a field to the value it must contain. A field is a frontmatter key
  (`type`, `entity_class`, `status`, a list such as `tags` matches any item) or a
  label used in the page text, such as the "Office United States, State of
  Delaware, Wilmington." that entity pages built from mail signatures carry.
  `office|location` accepts either label. Matching ignores case and accepts part
  of a value, and every filter must match. `text` adds words that must all
  appear on the page, `path_prefix` limits the search to a folder, and `limit`
  and `offset` page through the result. The result starts with `total` and
  `by_type`, so a count and a list come from one call, and each page lists
  the value that matched. On the 26,682-page wiki a call takes under a
  second. The Pi pack, the rail and read-only agents have the tool, and
  `bench/find_wiki_pages_timing.py` times it on a wiki copy.
- **Pi question-answering runs are nudged toward it.** Outside a CURATE
  wave, a run that has only read pages gets a note at tool call 40, and at
  every tenth call after, to use `find_wiki_pages` when the answer is a list of
  pages that share a property. A node without the tool is told to answer
  from what it has read. CURATE waves are unchanged.

### Changed

- The `cite` field of a slide in `create_slideshow` says to give a wiki-relative
  slug such as `concepts/x`, so a model does not have to guess between a slug and
  a full `wiki/…md` path.

## 2026-12-14 — v0.27.2

**Migration:** none. Pi stays opt-in and the rail stays the default.

Works with curiosity-engine v1.11.1
(45feaa082e8bf177ab8dd1b85102a50a4394bfef), curiosity-merge v0.9.0
(b18ec5ca59d355e4df5975c3262be0b266744cc9), and okstratr 0.3.0.

### Fixed

- **Pi can save plots** — the Pi pack showed `save_plot` a `spec` typed as a
  string and a `title` field. The tool needs `spec` as an object and a
  `name`, so every call from Pi was refused with "spec must be a JSON
  object", and one that got through would have been saved as "Untitled
  plot". Pi now sees the tool's own parameters. The tool also reads a spec
  sent as JSON text, and names the plot from `title` or from the spec's own
  title when `name` is missing.
- **Pi can build slide decks** — `create_slideshow` refuses a deck with no
  cards, table, quote, stats or chart, and the Pi pack's slide schema could
  not express a quote, stats or a chart. Pi now sees the tool's full slide
  schema: every layout, `quote` and `quote_from`, `stats`, `chart`, `table`,
  `columns` and `rows`, `steps`, `left` and `right`. The rule stays as it
  is, since a deck of bullets is what the tool is there to prevent.
- **`list_wiki_pages` keeps its counts when Pi cuts a long result** — the
  result now starts with `total` and `by_type` and ends with the page list.
  Pi cuts every result at 12,000 characters, and on a large wiki one listing
  is about 20,000, so the counts, which came last, were lost. In Pi the tool
  also takes `limit` and `offset`, so a page list can be sampled or paged
  instead of fetched once per page type.
- **A CURATE wave can start on a wiki of about 27,000 pages** — on a copy of a
  26,871-page mail and calendar wiki, `ce_wave_prime` failed after four
  minutes: the scoring in curiosity-engine v1.11.0 compared every page title
  with every page, so `epoch_summary.py` ran past its 180 s limit and
  `planner.py` past its 60 s limit. curiosity-engine v1.11.1 scores in time
  proportional to the page text, with identical scores, and `ce_wave_prime`
  on that wiki takes about 10 s. The time limits are unchanged. This release
  is paired with v1.11.1; with v1.11.0 a wave on a wiki that size still
  cannot start.

### Changed

- The Pi pack takes the description and parameters of `create_slideshow`,
  `list_wiki_pages` and `save_plot` from the tool registry, through
  `shared_schemas.json` beside the pack. Rebuild it with
  `python -m switchbay.pi_schemas --write` after changing one of those
  tools; a unit test fails when the file is out of date.

### Added

- `bench/wave_prime_timing.py` times `ce_wave_prime` and its steps on a copy
  of a large wiki. It is run by hand and is not part of CI.

## 2026-12-13 — v0.27.1

**Migration:** none. Pi stays opt-in and the rail stays the default.

Works with curiosity-engine v1.11.0
(04e61893012dbf35f69b13d1c0f8d7fb4f8a75b5), curiosity-merge v0.9.0
(b18ec5ca59d355e4df5975c3262be0b266744cc9), and okstratr 0.3.0.

### Fixed

- **Pi CURATE waves stop exploring and write** — two measured runs of a
  Pi wave each made 48 tool calls before the first write, and one was
  cut off by its spend cap with three pages written and not committed.
  In a wave, Pi now gets a nudge to write on call 15 and a blunter one on
  call 25 (earlier on a small call budget). After 10 evidence reads
  (`read_wiki_page`, `search_wiki`, `read_source`, `ce_query`,
  `ce_graph_retrieve`, `ce_run`) with no page written, further reads are
  refused with a message to write one page with `ce_score_diff`; they
  open again once a page is written. Wave setup calls and
  `naming.py` do not count.
- **Pi writes one page, commits it, then starts another** — after a
  write, each result tells Pi to run `ce_scrub_check` and
  `ce_wiki_commit` before it writes a second page, and says how many
  pages are waiting for a commit. The wave plan in the Pi prompt says
  the same.
- **`ce_run` keeps multi-word arguments together** — an `args` string
  holding a JSON array, such as `["kv cache", "--limit", "8"]`, is now
  read as that array. It was split on spaces, so `vault_search.py` and
  `naming.py` failed with a usage error, which the Pi pack's own tool
  description had told the model to avoid. Plain strings still split on
  spaces.
- **The Pi wave plan documents the scripts Pi probed** — usage for
  `vault_search.py`, `vault_index.py` and `naming.py`, taken from the scripts,
  and a direction not to pass `--help`. In the measured runs about ten
  calls per wave went on those probes, in a vault with nothing indexed.

## 2026-12-13 — v0.27.0

**Migration:** none. Pi stays opt-in and the rail stays the default.

Works with curiosity-engine v1.11.0
(04e61893012dbf35f69b13d1c0f8d7fb4f8a75b5), curiosity-merge v0.9.0
(b18ec5ca59d355e4df5975c3262be0b266744cc9), and okstratr 0.3.0.

### Added

- **`ce_wave_finish`** — the last call of a CURATE wave. It passes only
  when the wiki has a new commit since `ce_wave_prime` and no
  uncommitted changes, and otherwise says which step is missing.
  `ce_wave_prime` now records the wiki commit it started from. Curator
  nodes on both harnesses get the tool.

### Fixed

- **`ce_wiki_commit` commits on machines with no git identity** — on a
  machine with no `user.name` and `user.email`, the commit failed after
  `git add`, leaving staged pages and no commit, and the curator spent
  its budget trying to set an identity itself. When neither is
  configured, the commit now uses `Switch Bay curator <curator@localhost>`.
  A configured identity and the `GIT_AUTHOR_*` and `GIT_COMMITTER_*`
  variables still take precedence. A successful commit now returns its
  `sha`.
- **A Pi CURATE wave only succeeds when the commit is verified** — a Pi
  run that called `ce_wave_prime` now ends with an error unless
  `ce_wave_finish` passed. The model's own report of a commit no longer
  counts.
- **Pi curator runs spend fewer tool calls** — each Pi tool result ends
  with the tool-call budget used and, in a CURATE wave, a prompt to
  write, commit and finish as the budget runs down. A repeated identical
  read (wiki page, search, listing, skill section) returns a pointer to
  the earlier result until something writes. Results other than page
  and source reads are capped at 12,000 characters. Curator nodes on Pi
  also get a short wave plan: one target page, write it, commit, then
  `ce_wave_finish`.
- **Pi tool calls stay inside the workspace** — inputs that name a file
  outside the workspace or inside a `.git` directory (a page body file
  in `/tmp`, `wiki/.git/config`, a `ce_run` argument) are refused
  before the tool runs, with a message that says not to retry.

## 2026-12-13 — v0.26.0

**Migration:** none. A user who already switched Pi on keeps it on.
Anyone who never touched the toggle moves from Pi to the rail for
hired nodes.

Works with curiosity-engine v1.11.0
(04e61893012dbf35f69b13d1c0f8d7fb4f8a75b5), curiosity-merge v0.9.0
(b18ec5ca59d355e4df5975c3262be0b266744cc9), and okstratr 0.3.0.

### Fixed

- **Pi nodes no longer sit idle until their timeout** — Pi's RPC mode
  ends a run with `agent_end` and then waits for the next command. The
  Pi harness waited for a later event that Pi never sends, so every Pi
  node finished its work and then idled until the node timeout (600 s by
  default) and reported a time-out. The harness now ends the node on
  `agent_end` and turns off Pi's own auto-retry so that event is final.
- **Pi runs stop at a turn and tool-call budget** — Pi has no limit of
  its own, so a model stuck in a loop on a paid API kept calling tools
  until the node timeout. A Pi run now stops after 60 turns or 120 tool
  calls; a node can set `max_turns` and `max_tool_calls` to change them.
- **Grok Build curator nodes stay inside the workspace** — a curator node
  whose tool list left out `load_skill` and the wiki read tools still got
  the CURATE prompt, which sends the model to the curiosity-engine skill
  and the wiki. Grok Build then searched the user's installed skill under
  `~/.agents/skills` with its own grep, outside the workspace, and each
  search raised a permission request. Curator nodes now always keep
  `load_skill`, `search_wiki`, `read_wiki_page` and `list_wiki_pages`, and
  Grok Build package nodes start with deny rules for reads and searches
  of the user skill directories. Ordinary chats still read installed
  skills.
- **Pi nodes report tokens and cost** — Pi has no per-run totals, so the
  harness now adds up the usage on each assistant message, counting
  cached prompt tokens as input.
- **The rail harness refuses tools it cannot run** — `kernel.run_node` on
  the rail with an HTTP provider (xAI, Anthropic, OpenAI, local) and a
  tool list used to return a tool-less answer as if it had worked. HTTP
  providers hand tool calls back to the daemon's agent loop, which this
  harness does not have, so it now returns an error instead. Desk and
  workflow nodes were not affected: they run through the daemon's node
  runner. The harness now also records the tools a CLI provider calls.

### Changed

- **Hired nodes use the rail by default; Pi is opt-in** — the optional
  Pi harness used to switch on by itself whenever a `pi` binary was
  found. It now stays off until you switch it on in Settings → Optional
  harness · Pi. Pi sends Grok models through the xAI HTTP API, so the
  old default could bill an API key when Grok Build on a subscription
  was the intent. The admin flag `pi_harness` still permits the toggle
  in the open profile and denies it in enterprise. Grok Build, Claude
  Code and the other CLI providers keep their own harness, as before.
- **Pi tool calls reuse one Python process** — the Pi pack used to start
  `python -m switchbay.ce_cli` for every tool call. It now starts one
  `python -m switchbay.pi_tool_server` per Pi session and sends calls
  to it over stdin. Results carry only the tool's output instead of an
  echo of the request. Stopping a Pi turn now ends the tool process and
  anything it started; a call cut short says whether it had started.
  A tool server that keeps crashing is given up after three tries.
- **Grok Build defaults to grok-4.7** — the picker seeds `grok-4.7`
  and `grok-4.7-build-fast` ahead of grok-4.6 and grok-4.5, matching
  grok CLI 1.0.78. The live `grok models` list still wins once it loads.
  The xAI API list adds `grok-4.7`.
- **Pi can use the local llama.cpp server** — with `llamacpp` as the
  provider, Pi talks to Switch Bay's managed `llama-server` with the
  installed model's context size.

## 2026-12-13 — v0.25.2

**Migration:** none.

Works with curiosity-engine v1.11.0
(04e61893012dbf35f69b13d1c0f8d7fb4f8a75b5), curiosity-merge v0.9.0
(b18ec5ca59d355e4df5975c3262be0b266744cc9), and okstratr 0.3.0.

### Changed

- **Install docs show the user and enterprise paths side by side** — the
  README's Install section now compares the two paths and gives each its
  own steps. A user install is a checkout built with `make install`; it
  runs the open profile, with Grok Build, Claude Code and the other
  providers available, and updates through Settings → Update or a newer
  tag plus `make install`. An enterprise install is a baked release
  archive. The docs now say that the archive's `admin.baked.json` locks the
  profile, so `SWITCHBAY_PROFILE=open` has no effect on it, and that
  `serve` takes its host and port from the policy's `network`
  section. The enterprise and configuration pages say the same. No code
  changed.

## 2026-12-13 — v0.25.1

**Migration:** none.

Works with curiosity-engine v1.11.0
(04e61893012dbf35f69b13d1c0f8d7fb4f8a75b5), curiosity-merge v0.9.0
(b18ec5ca59d355e4df5975c3262be0b266744cc9), and okstratr 0.3.0.

### Fixed

- **Test only: the long curate-scheduler test no longer fails on slow
  disks** — `test_thousand_productive_waves_unique_ids_resume` made
  about six durable writes per wave, and on a slow disk their `fsync`
  time pushed the run past its 60 s limit. The run was then cancelled and
  reported as a process stop. The test now skips `fsync` for its own
  writes; the writes and their atomic replace stay real. If the limit is
  still reached, the failure now says which wave it reached. No product
  code changed.

## 2026-12-13 — v0.25.0

**Migration:** none.

Works with curiosity-engine v1.11.0
(04e61893012dbf35f69b13d1c0f8d7fb4f8a75b5), curiosity-merge v0.9.0
(b18ec5ca59d355e4df5975c3262be0b266744cc9), and okstratr 0.3.0.

### Added

- **Denials tell the agent why** — when a tool call is denied, the agent
  now gets the reason instead of a bare refusal: the workspace policy
  that blocked it, the reason typed with the denial, or a note that the
  request went unanswered. A denial with no typed reason says it was
  denied in the Switch Bay rail. The approval card in the rail has an
  optional reason field (press Enter or Deny to send it), and the
  approval endpoint accepts `reason` with a deny. Switch Bay's own
  tools (web access, exclusion rules) also pass the reason back.

### Fixed

- **The progress reviewer no longer runs as a full agent on Grok Build** —
  its check is a single judgement, so the Grok Build and Claude Code
  spawns for it now have no Switch Bay tools, no permission hook and no
  shell, edit or write tools. It answers in a few seconds and cannot change the
  workspace.

## 2026-12-13 — v0.24.1

**Migration:** none.

Works with curiosity-engine v1.11.0
(04e61893012dbf35f69b13d1c0f8d7fb4f8a75b5), curiosity-merge v0.9.0
(b18ec5ca59d355e4df5975c3262be0b266744cc9), and okstratr 0.3.0.

### Fixed

- **Zen Browser on narrow windows** — the files, wiki and sources columns
  now stack and scroll down instead of sliding sideways.
- **Zen chat pill** — every Zen surface ends above the chat pill on narrow
  windows, so the end of a page or list can scroll clear of it.
- **Zen graph at phone width** — at 420 px and below the graph pane is a
  little taller, its view chips sit in one row below the search box, and
  the node count is hidden so nothing covers the graph.
- **Power rail at phone width** — at 420 px and below the composer is more
  compact, so the thread above it keeps room to read.
- **Intro deck: Power interface slide** — the screenshot now fits the
  width on narrow screens. Tap it (or press Enter) to zoom in and pan;
  tap again to zoom out.
- **Intro deck controls** — slides leave room at the bottom, so the end
  of every slide scrolls clear of the theme and navigation buttons.

## 2026-12-12 — v0.24.0

**Migration:** none.

Works with curiosity-engine v1.11.0
(04e61893012dbf35f69b13d1c0f8d7fb4f8a75b5), curiosity-merge v0.9.0
(b18ec5ca59d355e4df5975c3262be0b266744cc9), and okstratr 0.3.0.

### Added

- **Browser sidebar button on narrow windows** — below 760 px the Browser
  column was hidden with no way to reach it. A button at the left of the
  top bar now opens it as a drawer over the page. The button has a label
  and `aria-expanded`, works from the keyboard, and the drawer closes with
  Escape, the close button or a click outside it. Focus moves into the
  drawer when it opens and back to the button when it closes, Tab stays
  inside while it is open, and the drawer does not animate when the
  system asks for reduced motion. Wider windows are unchanged and show no
  button.

### Fixed

- **The Intro deck fits phone-width windows** — slides scroll vertically,
  columns, card rows and diagrams stack, small text is larger, wide tables
  scroll inside their own box, and nothing runs off the right edge at 390
  or 320 px. Desktop windows show the same fixed slides as before.
- **Zen mode fits narrow windows** — below 760 px the graph sits above the
  surface instead of sharing a half-width pane, and the pane divider is
  hidden. The theme and mode buttons move beside the surface picker, the
  graph minimap is hidden, and the Browser surface scrolls its Files, Wiki
  and Sources columns sideways. The chat box starts as its pill (a reply
  or typing opens it); when open it spans the width with the reply above
  the composer. Below 420 px the Economy and Maximum labels beside the
  slider are hidden (here and in the Power rail), and the slider row
  wraps instead of overlapping the Web toggle at 320 px.
- **The top bar fits at 320 px** — the Switch Bay name is hidden below
  420 px so the workspace switcher and the buttons keep their room.

## 2026-12-12 — v0.23.1

**Migration:** none.

Works with curiosity-engine v1.11.0
(04e61893012dbf35f69b13d1c0f8d7fb4f8a75b5), curiosity-merge v0.9.0
(b18ec5ca59d355e4df5975c3262be0b266744cc9), and okstratr 0.3.0.

### Changed

- **Empty tabs show what to do next** — the Editor with no page open, the
  Plot tab with no figures and the Sketch tab with no sketches now show a
  centred icon, a title and the hint, instead of a plain paragraph.
- **One type scale for the interface** — interface text uses four sizes
  (11, 12, 13 and 14 px, as `--fs-xs` to `--fs-lg`) instead of the
  half-pixel steps between them, so 10–10.5 px labels are now 11 px and
  11.5 and 12.5 px text moved up to the next step. Uppercase section
  labels share one letter spacing, and stray weights (550, 620, 650) are
  now 600. Wiki pages, the graph and the agent desks are unchanged.

## 2026-12-12 — v0.23.0

**Migration:** none.

Works with curiosity-engine v1.11.0
(04e61893012dbf35f69b13d1c0f8d7fb4f8a75b5), curiosity-merge v0.9.0
(b18ec5ca59d355e4df5975c3262be0b266744cc9), and okstratr 0.3.0.

### Fixed

- **Power mode fits narrow windows** — the rail was a fixed 380 px, so
  below 380 px the page scrolled sideways, and below about 760 px the
  centre pane shrank to a sliver (10 px at 390 px). The rail now never
  exceeds the window, and below 760 px the centre pane takes the full
  width with the rail stacked underneath it.
- **Strong borders are visible again in dark mode** — the dark
  `--line-strong` value had two stray hex digits, which made it about
  20% opaque.
- **Toasts sit above the page** — their background used an undefined
  colour and fell back to the page background. Error toasts now have a
  tinted background as well as a red edge.
- **The Settings footer lines up** — Close no longer stretches to the
  height of the Update, Restart and Quit buttons.
- **Zen chat box controls no longer overlap** — below about 1180 px the
  Economy and Maximum labels are hidden so Balanced and the Web toggle
  have room. The slider keeps its tooltip and accessible name.

### Changed

- **Faint text meets WCAG AA contrast** — hints, placeholders and
  secondary labels are lighter in dark mode and darker in light mode
  (at least 4.5:1 on the sidebar background). In light mode, mint text
  uses a darker shade of the accent for the same reason; accent fills,
  borders and the wiki type colours are unchanged.
- **One focus ring** — buttons, tabs, links and selects show the same
  accent outline when reached from the keyboard.
- **Rail controls share one size** — the rail's buttons and pickers use
  the same height and corner radius, and curate, rebuild viewer and
  rescan are no longer set in uppercase.
- **Dialogs and toasts** — dialogs open with a short fade and rise over a
  lightly blurred backdrop and use a softer outline; toasts slide in.
  Both are off when the system asks for reduced motion.
- **Tab strip** — tabs have a hover background and a tinted active tab.
  The scrollbar is hidden, and the right edge fades while more tabs are
  off-screen.
- **Theme tokens live in one file** — palette.css now holds the light and
  dark tokens that index.css also defined. New tokens: `--bg-raised`,
  `--bg-hover`, `--err`, `--accent-text`, `--focus-ring`, `--shadow-sm`,
  `--shadow-md`, `--shadow-lg`, `--r-sm`, `--r-md`, `--r-lg`, `--dur-fast`,
  `--dur-med` and `--ease`. Existing token names, the accent and the
  wiki type colours are unchanged, so okbay and okstratr theming is
  unaffected.

## 2026-12-12 — v0.22.4

**Migration:** none for the app. A script that calls one of the routes
listed under Changed must use POST.

Works with curiosity-engine v1.11.0
(04e61893012dbf35f69b13d1c0f8d7fb4f8a75b5), curiosity-merge v0.9.0
(b18ec5ca59d355e4df5975c3262be0b266744cc9), and okstratr 0.3.0.

### Security

- **A GET request no longer changes anything** — a page on another site
  can make a browser send a plain GET to the daemon, with no cross-origin
  check on the way in. Several GET routes did work when asked: building
  and rebuilding the graph (which can create a virtual environment and
  start processes), writing figure pages, thumbnails and sketch pictures
  to disk, recording a file as opened and triggering the ingest that
  follows an outside edit, downloading a cloud-sync placeholder,
  refreshing model lists, seeding the model harness file, updating desk
  records, starting an OAuth login, and reaching GitHub or Hugging Face.
  Each of these now happens on a POST, or not at all (see Changed). The
  reads that remain look something up and return it.
- **A link on another site can open only the app shell** — the daemon
  accepted any top-level GET navigation from another site. It now accepts
  one only for the app's own pages, the OAuth redirect back and the public
  discovery documents. The API, the embedded skill panels, the socket and
  the figure files refuse it.
- **A test walks the route table** — every GET route has to be on a
  reviewed list, and each one is called with a before-and-after snapshot
  of the home directory and a record of every process and outbound
  connection it starts.
- **The OAuth callback stays a GET, and is covered by tests** — a
  provider redirects the browser back with a GET. It acts only on a state
  value this daemon issued, once, within ten minutes (the existing single
  use state and PKCE verifier); tests now cover an unknown state, a
  reused state, an expired one, and a missing code.

### Changed

- These routes are POST instead of GET: `/api/update/check`, `/api/versions`,
  `/api/local-models/search`, `/api/local-models/verify`, `/api/share/status` and
  `/api/streams/{id}/login`. They contact other hosts, start processes
  or register a login. The app's own callers are updated.
- `GET /api/graph/data` and `GET /api/curation/history` serve what is cached and
  never build. When no graph has been built the answer is 404 with
  `needs_build`; `POST /api/graph/refresh` builds it, or revalidates a cached
  one in the background. The curation history is built when a workspace
  opens, at startup and by that refresh.
- `GET /api/file` and `GET /api/page` only read. The editor reports an
  opened file with `POST /api/file/opened` (so an outside edit is noticed
  later) and starts a placeholder download with `POST /api/file/hydrate`.
  Outside-edit detection now begins when the Editor opens a file, not
  when any other view reads it.
- `GET /api/plots`, `GET /api/library` and `GET /api/library/search` only list.
  Figure pages for plots that lack one are written at startup and by
  `POST /api/plots/backfill`, which the Library and Plot tabs call first.
- `GET /api/llm/providers` reports each model list and whether it is fresh;
  `POST /api/llm/providers/refresh` refreshes the stale ones, which Settings,
  the rail picker and the Agents tab ask for.
- Sketch pictures at `/figures/<id>.png` and plot thumbnails are rendered
  for the request and kept in memory, not written to the workspace.
- `GET /api/localllm/harness` returns the default harness text without
  creating the file, `GET /api/desks` reports a desk's real state without
  saving it, and the Curiosity Engine and okstratr status routes no
  longer create the state directory.

## 2026-12-12 — v0.22.3

**Migration:** none.

Works with curiosity-engine v1.11.0
(04e61893012dbf35f69b13d1c0f8d7fb4f8a75b5), curiosity-merge v0.9.0
(b18ec5ca59d355e4df5975c3262be0b266744cc9), and okstratr 0.3.0.

### Security

- **Pages written by an agent keep a separate origin when opened
  directly** — slideshows, report packages, exported SVG and HTML files,
  figures and the bundled pages were isolated inside the app's iframes,
  but a slideshow or report package opened by its URL ran with the
  daemon's origin. Every HTML, SVG and XML response under `/api/` and
  `/figures/` now carries a `Content-Security-Policy: sandbox` header
  without `allow-same-origin`, `nosniff`, and a frame-ancestors limit.
  Slideshows still run their own script and show their own media; they
  cannot call the daemon. A slideshow or report folder that is a symlink
  to a directory outside the workspace is no longer served.
- **The OAuth callback page escapes the provider's error text** — the
  text in the query string was written into the page unescaped.
- **Requests that another site causes are refused** — the daemon already
  refused foreign `Origin` and `Host` headers. It now also refuses a
  request the browser labels `Sec-Fetch-Site: cross-site`, apart from a
  plain link navigation (the OAuth return).
- **Remote snapshots no longer follow symlinks** — a pinned copy of a git
  remote or a mounted folder copied what a symlink pointed at, so a link
  to a file outside the tree put that file's content in the snapshot.
  Snapshots now copy regular files and directories only, open each file
  without following links, refuse a `wiki` folder that is a symlink, and
  clone git remotes with `core.symlinks=false`. The same copy is used
  when seeding a merged workspace.
- **Feeds and ingested documents are parsed without entity expansion** —
  an RSS or Atom feed, or an XML file added to the vault, with a DOCTYPE
  or an entity declaration is refused instead of expanded. RSS feed
  addresses must be http or https.

### Fixed

- SHA-1 digests used only as short ids are marked as not for security
  use, TLS connections for research fetches require TLS 1.2 or newer,
  the digest endpoint rejects a non-finite `since`, saving a sheet as
  CSV does not write through a symlink, and the rejected-request log
  line quotes the request path.
- The curate deadline tests wait until the worker has started before the
  window begins, instead of widening it, so they keep the 0.25 s window
  and the 5 s limit they had before v0.22.2 and do not depend on runner
  speed.

## 2026-12-12 — v0.22.2

**Migration:** none.

Works with curiosity-engine v1.11.0
(04e61893012dbf35f69b13d1c0f8d7fb4f8a75b5), curiosity-merge v0.9.0
(b18ec5ca59d355e4df5975c3262be0b266744cc9), and okstratr 0.3.0.

### Changed

- **Unanswered permission requests are pointed out** — while a CLI
  provider waits for an answer on a permission card, the run cannot
  continue and the progress reviewer cannot check it. When a card has
  waited two minutes, the rail now shows a notice naming the tool and
  asking you to approve or deny it. The card itself stays open.

### Fixed

- **Grok Build no longer asks before every Switch Bay tool** — Grok
  Build calls MCP tools through its `search_tool` and `use_tool`
  meta-tools, which were not on the pre-approved list, so each Switch
  Bay call raised an approval card. Calls to the Switch Bay server
  through these meta-tools are now allowed like direct calls.
  `use_tool` on other MCP servers still asks, and web search and fetch
  still need consent.
- **Reports go through `create_report`** — the rail instructions now
  say to write reports with `create_report` and
  `save_report_to_library`, not with a file-write or shell tool or to a
  scratch path such as `/tmp`.

## 2026-12-12 — v0.22.1

**Migration:** none.

Works with curiosity-engine v1.11.0
(04e61893012dbf35f69b13d1c0f8d7fb4f8a75b5), curiosity-merge v0.9.0
(b18ec5ca59d355e4df5975c3262be0b266744cc9), and okstratr 0.3.0.

### Fixed

- **Zen workspace switcher and wiki search no longer overlap** — in Zen
  mode the workspace switcher (the brand button) and Curiosity Engine's
  wiki search were placed independently, so the centred search slid
  under the switcher whenever the graph pane was not very wide, and on
  narrow windows the switcher ran past the right edge or over the right
  pane. The Zen shell now measures the corner buttons, the switcher, the
  graph pane and the floating controls, and places both from those
  measurements. The search stays on the top row, centred when it can,
  while there is room beside the switcher; otherwise it moves to a row
  below. On narrow graph panes the switcher moves below the corner
  buttons, and long workspace names are shortened with an ellipsis. A
  browser test sweeps widths from 320 to 2560 px at several heights and
  pane splits.

## 2026-12-12 — v0.22.0

**Migration:** none.

Works with curiosity-engine v1.11.0
(04e61893012dbf35f69b13d1c0f8d7fb4f8a75b5), curiosity-merge v0.9.0
(b18ec5ca59d355e4df5975c3262be0b266744cc9), and okstratr 0.3.0.

### Added

- **Progress reviewer** — when you ask for a named result, such as a
  report in the Library or a slideshow, and the agent stops before it
  exists, a reviewer reads a short summary of the run (goal, requested
  result, steps and their results) and decides to continue, accept the
  result, or stop. On a stop you get a status with what was done, what
  is missing and why the run looks stuck, and a question about how to
  go on. There is no fixed turn limit; a safety limit for runaway loops
  is reported the same way. Long runs are also reviewed every 12 steps
  or after 5 minutes without new output. Set `every_steps` and
  `every_seconds` in `.workbench/progress-review.json` to change this.
  In Auto runs the reviewer is a node after the final synthesis.
- **Whole-KB survey** — the `kb_survey` tool returns the page total,
  counts by type, sections with the pages to read first, hubs and
  orphans in one call. The agent writes an outline into the work plan
  with `set_outline` and ticks sections off with `tick_outline` while
  it writes.
- **Interface questions** — the agent can read which tabs are open and
  which is active (`ui_state`) and bring a tab to the front when you ask
  (`open_tab`). A built-in `switchbay-interface` skill, generated from
  the slash commands, describes the tabs and where results land.

### Changed

- **Results from long runs no longer pull you away** — when a run has
  made more than six tool calls, new plots, reports and
  slideshows appear as a notice with an Open button instead of
  switching tabs. Short requests still switch. Zen mode never switches.

### Fixed

- **`/reviews` and `open_reviews` in Auto runs** — the Reviews tab now
  opens when an Auto node asks for it.

## 2026-12-12 — v0.21.0

**Migration:** none.

Works with curiosity-engine v1.11.0
(04e61893012dbf35f69b13d1c0f8d7fb4f8a75b5), curiosity-merge v0.9.0
(b18ec5ca59d355e4df5975c3262be0b266744cc9), and okstratr 0.3.0.

### Added

- **Save a report to the Library from the rail** — the new
  `save_report_to_library` tool copies a report made with
  `create_report` into `reports/<slug>/`, so it is listed in the Library
  tab. Before, the agent had no way to put a report there.
- **Reopen the Reviews tab** — type `/reviews`, or ask the agent, which
  now has an `open_reviews` tool. Closing the tab used to leave no way
  back until the next proposal or report arrived.

### Fixed

- **Agent reads no longer move your selection** — each wiki page the
  agent read was announced as a new artifact, which selected it in the
  graph and opened it in the Editor. Reads now stay in the background;
  plots, sheets, sketches, slideshows and reports still announce
  themselves.
- **Whole-wiki surveys see every page** — `list_wiki_pages` stopped at
  400 pages without saying so, and a long list was cut to a text
  preview before it reached the model. It now returns batches with the
  total, page counts by type and the offset of the next batch.
- **The agent knows where reports go** — the rail instructions now say
  that `create_report` shows a report in Reviews only, how to save it to
  the Library, and that the agent cannot see the screen.

## 2026-12-12 — v0.20.1

**Migration:** none.

Works with curiosity-engine v1.11.0
(04e61893012dbf35f69b13d1c0f8d7fb4f8a75b5), curiosity-merge v0.9.0
(b18ec5ca59d355e4df5975c3262be0b266744cc9), and okstratr 0.3.0.

### Changed

- **Node.js pin moved to 24.24.0** — CI, the enterprise payload build
  and `.nvmrc` now use Node.js 24.24.0 instead of 24.22.3. Node.js
  24.24.0 is the 9 December 2026 security release, which fixes the
  advisories published that day. The minimum stays Node.js 24.

## 2026-12-12 — v0.20.0

**Migration:** Switch Bay now needs Node.js 24 or newer. If `node --version`
shows an older release, upgrade Node.js before installing or updating.

Works with curiosity-engine v1.11.0
(04e61893012dbf35f69b13d1c0f8d7fb4f8a75b5), curiosity-merge v0.9.0
(b18ec5ca59d355e4df5975c3262be0b266744cc9), and okstratr 0.3.0.

### Changed

- **Node.js 24 is the minimum** — CI builds on Node.js 24.22.3, and the
  frontend and the VS Code extension declare Node.js 24 or newer. The
  installer stops with a message when Node.js is older than 24. The local
  browser install also requires Node.js 24 or newer, where it previously
  accepted 20.

## 2026-12-12 — v0.19.0

**Migration:** none. Conversations databases get an index on `run_id`
the next time they open. Runs from before this release have no
`tool_called` rows, so a retry or resume of one runs its tools as before.

Works with curiosity-engine v1.11.0
(04e61893012dbf35f69b13d1c0f8d7fb4f8a75b5), curiosity-merge v0.9.0
(b18ec5ca59d355e4df5975c3262be0b266744cc9), and okstratr 0.3.0.

### Changed

- **A retried or resumed run does not run a tool twice** — before a tool
  runs, Switchbay records a `tool_called` row keyed by the run id, the
  tool name and the input. A provider retry now keeps the failed run's
  id, and a resumed orchestration node keeps its own, so when the next
  attempt asks for the same call it gets the recorded result instead of
  a second run. If the result was never recorded (the process stopped
  after the row was written), the call is still not run again and the
  model is told to check its effect. Within one attempt, a repeated
  identical call runs as before.

## 2026-12-12 — v0.18.0

**Migration:** none. A run interrupted before this release keeps the
nodes it marked failed; they are not rerun.

Works with curiosity-engine v1.11.0
(04e61893012dbf35f69b13d1c0f8d7fb4f8a75b5), curiosity-merge v0.9.0
(b18ec5ca59d355e4df5975c3262be0b266744cc9), and okstratr 0.3.0.

### Changed

- **Resume restarts a node cut off by a process stop** — when the daemon
  is stopped mid-run (SIGTERM, restart) without you pressing Stop or
  Dismiss, the nodes that were running stay pending instead of being
  marked failed, and resume runs them again from their start. A tool call
  such a node had already made can run a second time. Dismiss still
  fails in-flight nodes.

## 2026-12-10 — v0.17.0

**Migration:** none. Proposals made before this release have no recorded
evidence and accept as before.

Works with curiosity-engine v1.11.0
(04e61893012dbf35f69b13d1c0f8d7fb4f8a75b5), curiosity-merge v0.9.0
(b18ec5ca59d355e4df5975c3262be0b266744cc9), and okstratr 0.2.0.

### Changed

- **Reviews accept checks cited evidence** — a proposed page records a
  SHA-256 of each vault file it cites as `(vault:...)`. If one of those
  files changes or is removed before you accept, accept is refused with
  HTTP 409 and the files are listed in `stale_evidence`. The page is not
  rewritten and stays in Reviews. Dismiss it, or edit the page; an edit
  records the evidence as it is now. Closing Reviews keeps the other open
  pages as before and leaves these ones open.

## 2026-11-23 — v0.16.1

**Migration:** none. A normal install or service reinstall replaces a
1.64.1 local-browser install with 1.65.1.

Works with curiosity-engine v1.11.0
(04e61893012dbf35f69b13d1c0f8d7fb4f8a75b5), curiosity-merge v0.9.0
(b18ec5ca59d355e4df5975c3262be0b266744cc9), and okstratr 0.2.0. Live
ce-graph/1 mounts, page merge, and ontology alignment work with these
releases.

### Changed

- **Local browser use** — the rail assistant now uses Playwright 1.65.1,
  the same release as the UI tests. The browser builds are Chromium 1255,
  Firefox 1572, and WebKit 2388. A 1.64.1 install is replaced the next
  time you run the installer or `make install-service`.

## 2026-11-21 — v0.16.0

**Migration:** none for the wiki or the vault. An admin file may add
`graph_mounts`, `sources`, `public_writes`, `classification_review`, and
`exports`. A missing section keeps the profile default. `exports` defaults
to clearance `restricted`, max ceiling `restricted`, outside-boundary PDF
saves allowed after confirmation, and no Purview mapping. There is no
`sources.declassify` key. Lowering a page to public is edit access on that
page, and nothing else.

Works with curiosity-engine v1.11.0
(04e61893012dbf35f69b13d1c0f8d7fb4f8a75b5), curiosity-merge v0.9.0
(b18ec5ca59d355e4df5975c3262be0b266744cc9), and okstratr 0.2.0. Live
ce-graph/1 mounts, page merge, and ontology alignment work with these
releases.

### Added

- **Mounted graphs** — a workspace can attach other graphs beside its own
  wiki. A snapshot is a copy pinned at one revision. A live graph is a
  ce-graph/1 server. Sign-in is used; the settings file does not hold a
  token. Search and page reads can cover more than the local wiki, and a
  claim can cite a remote page at the revision it was read. A page keeps the
  highest classification of what it cites. An import that fails the scrub is
  quarantined. A remote write stays a proposal unless the mount, the live
  server, and the workspace all allow a direct write. When both sides and
  the ancestor text are known, a conflict asks curiosity-merge. External
  sources (Work IQ, Databricks Genie, AWS Context, AWS Quick, Unity Catalog)
  are called through one broker and recorded on this machine. Real accounts
  for those services are not wired up yet.
- **Plots in the Library** — generated plots are listed with reports and
  slideshows. The Plot tab is the plot you open.
- **Enterprise controls** — the enterprise profile applies the trust
  boundary for synced folders, mount ceilings, public-write rules, Presidio
  when it is installed, classification review, catalog permissions, and
  exclusion rules. Audit rows, session labels, and captures are owner-only
  files under the state directory. The controls, access rules, and admin
  keys are in [Enterprise](docs/enterprise/index.md).
- **Labelled slideshow PDFs** — Save PDF writes a file at the session label.
  A confidential session produces a confidential PDF in one click. The label
  is the higher of the session floor and the labels of the included slides.
  The export is refused when that label is above the clearance, when a
  source reference cannot be taken out, or when an exclusion rule denies it.
  A label above public is stamped at the top and bottom of every page. Every
  PDF records the label, workspace, OS user, time, and Switchbay version in
  the Info dictionary and in XMP. `exports.purview.labels` can add a
  Microsoft Purview label id to that metadata. That metadata does not
  encrypt the file. `exports.purview.endpoint`, when set, is asked to label
  the PDF, and only the PDF it returns is saved. If that call fails, nothing
  is saved. Without an endpoint, the export dialog can encrypt with AES-256,
  by a password or by a recipient certificate. Encryption stays off unless
  you turn it on. A destination outside the trust boundary asks OK, Always
  allow, or Cancel. `exports.forbid_outside_boundary` refuses those paths.
  Each export is audited with the label, the source refs, the destination
  class, the file's sha256, the user, and the time.

### Changed

- HTTP handlers now live in `src/switchbay/httpapi/`. What a request does is
  unchanged.
- GitHub publish still refuses a session above public, and any `.md`,
  `.txt`, `.yaml`, or `.yml` file under `wiki/` or `vault/` whose label is
  above public. Slideshow PDF export does not use that cap.

### Fixed

- Saving a slideshow PDF no longer fails with "export is capped at that
  label" when the session is above public.

## 2026-11-20 — v0.15.0

**Migration:** none. Local browser use is optional: skip it at install with
`--no-browser`, or turn it off in enterprise settings.

Works with curiosity-engine 1.10.0, curiosity-merge 0.8.4, and okstratr 0.2.0.

### Added

- **Paste images into the rail chat** — pasting a screenshot or a copied image
  into the chat box attaches it to the unsent message, with a thumbnail and a
  remove control. Enter sends it the same way the attach button already does.
  Pasting plain text is unchanged. The same path is used in Zen, so a pasted
  image survives a Power / Zen switch.
- **Optional workspace ontology** — a `.curator/meta-ontology.yaml` file can
  list node types, edge types, and frontmatter keys, each with the instruction
  the curator should follow. Curate prompts include that text. The graph legend
  uses the labels. OKF export keeps the concept type and records the type
  label, description, and ontology file. With no file, prompts, the legend, and
  the export are unchanged. `examples/meta-ontology.yaml` is a starting copy of
  the vocabulary the graph already shows.
- **Typed edges and hypothesis pages** — the ontology can declare edges
  between node types. The defaults add hypothesis pages, with supports and
  contradicts edges from evidence to hypothesis. Analysis pages write or
  update hypothesis pages first, then summarize and link them. Neighbour
  queries walk those edges, and can filter by edge type.
- **Case pages and claim lint** — a case page carries objectives, constraints,
  evaluation methods, success criteria, and system context. `python -m
  switchbay.claim_lint` checks that each claim on fact, evidence, hypothesis,
  and assumption pages has a vault, table, or wikilink citation in the same
  paragraph, that the citation target exists, and that a figure has a sources
  list. Confidence, uncertainty, and role are checked when a page sets them.
  Notes and todos are skipped. The command does not run during curate. A
  meta-ontology file can add keys and claim types.
- **Local browser use** — a normal install sets up Playwright 1.64.1's
  official CLI, skill, and the same stable browser builds as the UI tests, so
  agents can browse a page and work from a snapshot. Skip the install with
  `--no-browser`, or disable it in enterprise settings.

### Changed

- **Graph colours come from Curiosity Engine 1.10.0** — hypothesis pages use
  `#7570b3` by default. A colour in the ontology file replaces the default for
  that node or edge type. A custom type with no colour gets a stable swatch of
  its own, instead of showing as unclassified. Switch Bay no longer rewrites
  page types or re-inserts typed edges itself.

### Fixed

- The Editor opens every wiki markdown page. Those requests had been sent to
  Curiosity Engine, which only opens notes and todos.
- Plots that would draw past the card now fit the plot area, and the plot
  size is published to the rail.
- The agent DAG keeps animating, includes running jobs, and leaves the
  okstratr observer mounted across wiki writes.
- When Grok's CLI needs to read a file in the workspace, including a pasted
  screenshot, that read is pre-approved, so you no longer have to click Allow
  just to let it see the image.
- The graph database package is installed with Switch Bay, so the first graph
  rebuild no longer fails for a missing package.

## 2026-10-09 — v0.14.1 — Switch Bay VS 0.3.18

**Migration:** none.

Works with curiosity-engine 1.9.2, curiosity-merge 0.8.4, and okstratr 0.2.0.

### Changed

- **VS Code graph is Curiosity Engine's viewer** — Open Graph in Switch Bay VS
  now shows Curiosity Engine's own viewer, the same one as the app's Graph
  tab. Clicking a page opens its page window with properties, the page text
  and its neighbourhood; notes and todos can be edited there. Open markdown,
  Open preview and Reveal in Explorer sit in the page window, and right-click
  on a node still offers them along with To plot, To sketch and To slideshow.
  Search still marks hits in the Wiki and Files trees, Escape clears it, and
  the view follows VS Code's light or dark theme.
- **VS Code graph keeps up with the wiki** — adding, editing or deleting a wiki
  page repaints the open graph, and changing the wiki folder setting reloads
  it for the new workspace.
- **Without Curiosity Engine** — the VS Code graph shows a short message
  saying Curiosity Engine is needed, instead of a broken view.

### Fixed

- The replay button on the graph plays the curation history again, in the app
  and in VS Code.
- A "Saved" note no longer sticks on screen when the graph repaints right after
  saving a page.

### Removed

- Switch Bay's own copy of Curiosity Engine's graph viewer, which only the VS
  Code extension still used.

## 2026-10-08 — v0.14.0

**Migration:** none. Your settings carry over. **Breaking:** the Graph tab is
now always Curiosity Engine's own viewer; Switch Bay's separate copy of it is
gone.

Works with curiosity-engine 1.9.2, curiosity-merge 0.8.4, and okstratr 0.2.0.

### Changed

- **Graph is Curiosity Engine's viewer** — the Graph tab, the wiki page list
  in the left column, and the graph in Zen all show Curiosity Engine's own
  viewer. Search, type filters, Atlas and Classic views, keyboard shortcuts,
  the page window, note editing, curation replay and splitting a workspace
  all come from Curiosity Engine, so they match what you see in its own
  viewer and pick up its improvements when you update it.
- **Switch Bay extras inside the CE viewer** — pages still render maths,
  tables still open as a Sheet or Plot, pages can still start a slideshow,
  Procedures and Executions have their own label colours, and the + button
  still opens Switch Bay's upload dialog.
- **Without Curiosity Engine** — the Graph tab is hidden and links that would
  open it go to the Editor instead. Files, uploading to the vault, RAG,
  Agents and Library work as before. A workspace with no wiki yet shows a
  short note in the Graph tab instead of an empty canvas.
- **Settings → "Agents: okstratr observer"** — the old "Proxied skill
  embeds" switch now only chooses between the okstratr observer and the
  built-in Agents dashboard. It no longer changes the Graph tab. Your
  existing choice is kept.

### Fixed

- **Safer page window** — page content shown in the Graph page window is
  cleaned before it is displayed, so scripts embedded in a wiki page can't run.
- **Graph stays current** — adding or deleting a wiki page updates the Graph
  and the page list without a reload, and switching back to a workspace that
  changed in the meantime shows its latest pages.
- **Graph after a restart** — opening or reloading Switch Bay while Curiosity
  Engine is restarting (for example right after switching workspaces) now
  waits for it instead of showing an error.

## 2026-10-08 — v0.13.2

**Migration:** none. **Breaking:** none.

Works with curiosity-engine 1.9.2, curiosity-merge 0.8.4, and okstratr 0.2.0.

### Added

- **Upload to vault from Graph / Files / embedded CE** — the + buttons open one
  Switchbay dialog that takes several files and an optional "Ingest
  automatically" checkbox. Files always land in `vault/raw/`. With the box
  ticked they go through CE's local ingest when CE is installed, or through
  the ingest agent when a model is ready; otherwise they are only saved.
  Works without CE's Graph viewer via `/api/upload-vault`.

### Changed

- **Settings → Update covers okstratr** — besides Switch Bay, Curiosity
  Engine, and Curiosity Merge, Update now also brings an installed okstratr
  up to its latest release. A git checkout moves to the release tag; an
  okstratr installed as a uv tool or with pip is reinstalled from that release.
  Anything that isn't installed is left alone, and a copy Switch Bay can't
  safely update says so instead of guessing.
- **Updated skills restart on the new version** — after Curiosity Engine
  updates, its Graph viewer is rebuilt and restarted, and an updated okstratr
  is restarted too, so the new release is what you see once Switch Bay is back.
  Before, the old viewer and okstratr could keep running until the next full
  restart.
- **Update results per component** — the toast after Update lists each of
  Switch Bay, Curiosity Engine, Curiosity Merge, and okstratr: updated (from →
  to), up to date, not installed, skipped with the reason, or failed with the
  error.

IT-managed installs are unchanged: when the admin policy turns in-app update
off, both the check and the update are refused, and skills are only touched
when the policy allows skill updates.

## 2026-10-08 — v0.13.1

**Migration:** none. **Breaking:** none.

### Fixed

- **Restart / Update / Quit with skill embeds** — when proxied Graph or Agents
  embeds were open, Settings → Restart, Update, and Quit were rewritten onto
  `/embed/{ce|okstratr}/api/*` and came back as a red "not found" toast. Those
  control-plane paths (and the other Switchbay-owned `/api/*` prefixes the shell
  and Settings call) now stay on the Switchbay daemon.
- **CE sidebar remount** — skip `mountSidebar` when the sidebar slot is
  disconnected or missing `#sidebar`, avoiding a console appendChild error
  during sync.

## 2026-09-29 — v0.13.0

**Migration:** none. **Breaking:** none for wiki/vault format. After pull,
run `make refresh BUILD=1` and hard-reload the PWA. No new VSIX.

Switchbay **0.13.0** same-origin reverse-proxies curiosity-engine and
okstratr (no iframes), mounts skill UIs in the same document, dual-mounts
CE sidebar + Graph canvas, auto-starts core skills, and is a thin client
over okstratr’s harness registry. Built-in Graph, Agents, and filebrowser
remain; proxied embeds are opt-in in Settings.

Skill versions:

| Skill | Version | Notes |
|---|---|---|
| curiosity-engine | **1.9.0** | Dual-mount Pages + atlas; IndexedDB cache |
| okstratr | **0.2.0** | Hosted proxy; registry SSOT; observer desk UX |
| curiosity-merge | **0.8.4** | Installer / UI-boundary contract |

See [release notes](docs/releases/v0.13.0.md) and [architecture](docs/architecture.md).

### Added

- **Same-origin embed reverse-proxy** — `/embed/ce/*` → `:8766`,
  `/embed/okstratr/*` → `:8767`; loopback-only upstreams; inject
  `X-CE-Host` / `X-Okstratr-Host: switchbay`. Feature flag
  `proxied_skill_embeds` (Settings) switches Graph → CE / Agents → okstratr;
  daemon proxy is always on. Built-ins **not** deleted.
- **Same-document skill mount** — fetch proxied HTML when core-skills
  healthy; rewrite assets; execute scripts in-panel; wait chrome via
  `GET /api/core-skills/status` (`starting` / `unhealthy` / `building_wiki` /
  `live`). Soft-reload on `sy:files-changed`.
- **Dual-mount CE Graph** — shell-left `CeSidebarSlot` (Pages|Files persists
  across Graph/Agents/Editor) + Graph-pane `CeAtlasEmbed` canvas; shared
  `ceEmbedSession`; prefers `window.CEEmbed.create` when present; keeps
  atlas warm across tab switches; loads `atlas-cache.js` for cold Graph cache.
- **Core-skills auto-start** — always start CE + okstratr with the shell;
  rail `host_notify`; `OKSTRATR_HOSTED=switchbay` on supervised serve.
- **Settings → okstratr harness registry** — thin client (`/api/okstratr/harness*`);
  no second Switchbay allowlist.
- **Pack / ingest queues** — process CE `.workbench/pack-runs/` via rail LLM;
  process ingest-runs via `local_ingest` / prefer CE drop-ingest endpoint.
- **Sandbox roots** — allow `/workspace` (+ env roots) in home-gate.

### Fixed / polish

- Keep CE atlas warm across Graph tab switches; dual-mount sidebar bugs after
  Graph mount; gzip large JSON + guard soft-remount during CE load; retarget
  viewer on workspace switch; serve `data.json` fast / enrich off hot path;
  vault missing-extract UX from `vault.db`.

### Unchanged

- v0.12.19 Curate / desks / Web / Comms / watch-folder / Zen behavior remains
  the product baseline. Graph and Agents chrome stay; proxied mode is opt-in.

## 2026-09-20 — v0.12.19

No wiki/vault format migration. Review Web, Comms, and watch-folder behavior changes below. After updating, run `make refresh BUILD=1` and hard-reload the PWA. No new VSIX.

- **Curate:** repaired settlement, resume, expiry, and continuous package waves. Idle desks wait for new work. Content receipts preserve useful partial results; quota-related research prose no longer creates false provider failures.
- **Desk limits:** chief-counted concurrent live-worker cap in Settings; minimum 4, default/hard maximum 8. Admin `orchestration.max_live_workers` can tighten the ceiling. Excess workers wait; completed workers leave the live DAG while findings remain available.
- **Comms:** metadata-first review queue with explicit per-workspace approval and revocation. Relevance suggestions never auto-approve. Secret/Top Secret, and enterprise unknown/missing classifications, are refused before body retrieval. Tenant classification GUIDs are configurable. Teams/Slack remain discovery/review only; message bodies are blocked.
- **Web/Research:** one default-off Web policy across Rail, Settings, and Zen, with per-call approvals that are never persisted. Codex native search is disabled. Auto can hire Research; workspace model allowlists remain enforced. Installed global curiosity-engine skills can be used read-only when the workspace copy is absent.
- **Chat:** full-height docked Zen Chat with a bottom composer; floating Chat retains two columns and visible Web control. Fixed narrow-rail control overlap.
- **Runtime/export:** launchd discovers user-managed Node/pnpm runtimes without sourcing shell profiles. Slideshow PDF export resolves executables and Playwright before spawning.
- **Document ingestion:** PPTX can use bundled `python-pptx` when the workspace lacks it, while preserving workspace PDF/XLSX extractors. Re-import historical PPTX files whose extracts contain the old unavailable placeholder.
- **Watch folders:** new arrivals produce deterministic vault extracts for later Curate. macOS iCloud placeholders request per-file downloads and retry while unavailable; no permanent pin or whole-tree download. Retry state, source authorization, workspace binding, and existing vault copies are protected. Other cloud providers are unsupported.
- **CI:** added frontend Node tests, webview build, and isolated Playwright checks for Web policy, Comms, desk controls, and browser geometry.
- Includes v0.12.17 Editor HTML extraction preview and v0.12.18 Close on vault-source tabs, previously on `main` but not yet in a published release.

Cloud-state fixtures and the native download API were tested; no live iCloud placeholder was available for end-to-end verification. Comms fixture tests do not certify a real enterprise tenant. See [release notes](docs/releases/v0.12.19.md), [skill-shell parity baseline](docs/handoff/2026-09-20-skill-shell-parity.md), and [enterprise configuration](docs/enterprise.md).

## 2026-09-13 — v0.12.18

**Migration:** none. **Breaking:** none. After pull, run
`make refresh BUILD=1` (Editor vault-source Close). No new VSIX.

### Added

- **Close on vault-source Editor tabs.** The Editor sub-toolbar right
  cluster (Graph / Slideshow / … / Save) gains **Close** for ephemeral
  vault `.extracted.md` user tabs — removes the tab from the strip and
  activates a neighbor. Uses `/api/tabs/vault-doc/remove` +
  `tabstore.remove_vault_doc_tab`. Core Editor unchanged.

## 2026-09-13 — v0.12.17

**Migration:** none. **Breaking:** none. After pull, run
`make refresh BUILD=1` (Editor HTML extraction preview). No new VSIX.

### Fixed

- **Vault HTML extractions in Editor.** Files like
  `….html.extracted.md` (and bodies that are mostly HTML / start with
  `<!DOCTYPE`/`<html`/`<head>`) render in a sandboxed iframe preview
  instead of dumping raw tags in CodeMirror. Preview ↔ View source
  toggle; scripts stripped via DOMPurify; `source_url` becomes a
  controlled `<base href>` for relative assets. Normal markdown
  `.extracted.md` sources are unchanged.

## 2026-09-13 — v0.12.16

**Migration:** none. **Breaking:** none. After pull, run
`make refresh BUILD=1` (frontend layout + vendored atlas + graph facade).
That rebuilds `frontend/dist` and restarts the daemon — required if the
UI still shows a bottom-rail `Web off` chip, a cramped Help → versions
footer, or no `edges:auto` pill (stale PWA bundle). No new VSIX.

### Fixed

- **Help → versions footer.** `.sy-help-footer` no longer gets flex-
  crushed by the scroll body into a one-line `versions…` stub: reserved
  min-height, wrap, and scroll for multiple component rows; clearer
  loading / empty copy.
- **Version sync.** `switchbay.__version__` matches pyproject /
  package.json (0.12.16) so Help → versions and the updater agree.
- **Atlas sticky selection.** Vendored Knowledge Atlas IIFE from CE #13:
  retained full-graph focus no longer leaves `priority=1` edges stuck
  across node clicks / blank clear. Graph facade `clearFocus` now
  clears engine selection + focus and repaints (was a no-op).

### Note (0.12.15 UI still missing?)

Rail Web toggle lives only in `.sy-rail-head` (not composer tools). If
you still see `Web off` beside Economy↔Maximum / Distance, the local
bundle is stale — `make refresh BUILD=1`, then hard-reload the PWA tab.

## 2026-09-13 — v0.12.15

**Migration:** none. **Breaking:** none. After pull, run
`make refresh BUILD=1` (frontend + vendored atlas changed). No new VSIX.
Do not tag/publish until rail Web toggle + atlas edges are verified in UI.

### Fixed

- **Rail Web on/off.** Workspace web-egress toggle sits in the rail head
  again (next to the provider picker), not in the composer tools row
  beside the Economy↔Maximum / Distance slider where it clashed with
  bottom chrome.

### Added

- **Workspace web policy.** Per-workspace Web off/on (default off);
  admin `web_egress` can force off. `/api/web-policy` + hello/WS sync.
- **Atlas edges pill.** `edges: auto|on|off` next to `labels:` in the
  graph/atlas controls; vendored Knowledge Atlas IIFE refreshed for
  `setEdges` (CE `@curiosity/knowledge-atlas` 7d0cafc / 0.2.0).

## 2026-09-07 — v0.12.14 — Switch Bay VS 0.3.17

**Migration:** none. **Breaking:** none. After pull, run
`make refresh BUILD=1` (frontend changed). No new VSIX.

Standing desks, wiki lookup, and HTML slideshow quality (desk kernel
on `main` plus the follow-up).

### Added

- **Standing desks.** `/curate`, `/work`, and `/code` always seat a
  named desk (working / quiet / dismissed). Authoring an HTML slideshow
  reuses one Deck desk. Wiki questions (`what do we know about X`)
  take the fast lookup path and do not seat. Agents → Desks: Start
  (resumes a quiet DAG), Edit, Dismiss, Schedule. `/steer` remains a
  silent alias of `/work`.
- **HTML slideshow layouts** for quotes, stats, charts, compare,
  timeline, and wiki tables. `create_slideshow` refuses curator-speak
  and drops ingest/TODO punch-list slides. `[[slideshow:slug]]` in the
  rail and Zen chat opens the Slideshow tab.

### Changed

- Copilot, MLX, and llama.cpp drive `/curate` and Deck through the
  host tool loop (no shell). Ollama stays chat-only and cannot curate.
  Small local Deck workers keep `create_slideshow` with a compact wiki
  set; ram16 rail palettes still omit it.
- Enterprise `media_generation: false` skips slideshow image generation.
- Stop cancels in-flight sibling workers; Dismiss marks the run
  dismissed and only clears the org this desk owns.
- A schedule `until_at` window disables that row. It only quiets a
  standing desk when the row names one (`desk_id`), and Start can
  still resume.

### Fixed

- `wiki_table` inlines the wiki cells, not an agent-invented `table`
  under a wiki cite.
- Compare slides count as a visual; title + compare + close is a
  valid deck.
- `wiki_table` / `quote_from` refuse paths outside the workspace.
- The SSRF unit test no longer hits real DNS (that broke later
  `git init` forks on macOS).

## 2026-09-04 — v0.12.13 — Switch Bay VS 0.3.17

**Migration:** none. **Breaking:** none. After pull, run
`make restart`. No frontend rebuild. No new VSIX.

### Added

- **Copilot `/responses` for models that refuse chat completions.**
  Newer GPT/Codex rows that only advertise `/responses` now appear
  in the picker. Switch Bay posts `/chat/completions` when the
  catalog lists it, `/responses` otherwise, and retries the other
  path on a 400 `unsupported_api_for_model` so model switching stays
  seamless. Tool-less and non-chat rows stay hidden.

### Changed

- **The rail picker is the primary model** for questions, `/curate`,
  and the chief of staff. Auto may still assign other
  dashboard-allowlisted models to workers for opinion independence
  or token efficiency (local backends count as maximally
  token-efficient).
- Copilot IDE headers match current VS Code Copilot Chat
  (`vscode/1.137.0`, `copilot-chat/0.65.0`). Tool turns send
  `Openai-Intent: conversation-agent` and `X-Initiator: agent`.
- Cold-cache Copilot suggestions drop `gpt-5-mini`. Live
  `GET /models` remains authoritative.

## 2026-09-02 — v0.12.12 — Switch Bay VS 0.3.17

**Migration:** none. **Breaking:** none. Sideload the new VSIX
(`make vsix` then `code --install-extension dist/switchbay-vs-0.3.17.vsix`)
and **Developer: Reload Window**. No daemon restart.

### Added

- **Wiki and Files name the attached wiki.** Both Switch Bay VS
  sidebar views show the wiki folder (`curiosity-test`) as the first
  row and as the view subtitle, so a code-repo window is not mistaken
  for the wiki.
- **Graph search highlights files.** A Files tree (`wiki/` + `vault/`
  on disk) sits under Wiki. Graph search marks matching Wiki pages and
  Files rows, expands to the first page hit, and still badges Explorer.

## 2026-09-02 — v0.12.11 — Switch Bay VS 0.3.16

**Migration:** none. **Breaking:** none. After pull, run
`make restart` — launchd has to reload so it drops the old log fd.
No frontend rebuild.

### Fixed

- **The daemon log grew without bound and hid every real error.**
  launchd pointed stdout and stderr at
  `~/Library/Logs/switchbay-daemon.log` and never rotated it, so a
  300+ MB file of `GET /api/health` / `GET /api/runs/active` (the
  clients poll those every 1–2 s) buried the trail you need when the
  daemon wedges. Python now owns that file with a 100 MB rotating
  handler (one backup); launchd stdio goes to `/dev/null`. Successful
  hits on those two endpoints are no longer access-logged; 4xx/5xx
  still are. `make restart` rewrites the plist so an existing agent
  picks this up.

## 2026-09-01 — v0.12.10 — Switch Bay VS 0.3.16

**Migration:** none. **Breaking:** none. Skill bump only — no app code
changed since v0.12.9.

### Changed

- Bundled skills move to **curiosity-engine v1.5.0** (graph search in the
  CE viewer, one mark per hit, the Classic/Atlas chooser always offered)
  and **curiosity-merge v0.8.2** (unmerge reverses identity `same_as`;
  source-stub wikilink folding).
- Verified before adopting: the subgraph export the workspace-split tool
  shells out to is byte-identical between curiosity-merge v0.8.0 and
  v0.8.2, as is its one import (`preflight.py`). The files the unmerge
  work touched — `identity.py`, `reconcile.py`, `unmerge.py`, `merge.py`
  — are never imported by the exporter, and Switch Bay never invokes
  `unmerge`. A live export of three pages under both versions produced
  byte-identical trees (3 pages, 11 vault files) and identical manifest
  keys.

## 2026-09-01 — v0.12.9 — Switch Bay VS 0.3.16

**Migration:** none. **Breaking:** none. After pull, run
`make refresh BUILD=1`.

### Fixed

- **The Update button could not recover from a rewritten release tag.**
  `git fetch --tags` refuses to move a local tag that points elsewhere
  and fails the *whole* fetch with "would clobber existing tag", so one
  force-pushed tag upstream left Update permanently failing until
  someone deleted tags by hand in a terminal. The updater now fetches
  with `--force --prune-tags` — for a thing whose job is "put me on the
  published release", the published tag is the truth — and says what a
  failed fetch means instead of quoting git at you.
- **Help reported skill versions from a constant.** `related_version`
  was a number compiled into Switch Bay and shown as the installed
  skill's version, so it was right only until the next skill release.
  It is gone. Versions now come from the install itself (git tag, or
  the skill's own CHANGELOG); a skill carrying neither —
  curiosity-engine keeps its changelog outside the installed tree — is
  identified by matching its SKILL.md against recent releases, memoized
  per install. Offline, Help says "installed" rather than printing a
  version nobody verified.
- Graph search no longer binds `⌘F`. Scoped to the graph pane, it only
  fired when focus happened to be there; everywhere else the browser's
  own find bar opened, so the shortcut produced two search boxes.

## 2026-09-01 — v0.12.8 — Switch Bay VS 0.3.15

**Migration:** none. **Breaking:** none. After pull, run
`make refresh BUILD=1` — the version fix is server-side, so the daemon
has to restart before Help shows the right number.

### Fixed

- **Help reported v0.12.1 on every release since v0.12.1.** The release
  checklist bumped `pyproject.toml`, `package.json` and the docs but not
  `switchbay.__version__`, which is what Help → versions and the update
  checker read — so a current install looked five releases stale and was
  offered "updates" it was already past. `tests/unit/test_version_sync.py`
  now fails the build when the version, the frontend package and the
  newest CHANGELOG heading disagree.
- A wikilink that resolves to nothing now says so instead of failing
  silently — a dead link and a broken click handler looked identical.

## 2026-09-01 — v0.12.7 — Switch Bay VS 0.3.14

**Migration:** none. **Breaking:** none. After pull, run
`make refresh BUILD=1`.

### Changed

- **The agent DAG follows the plan's own dependencies.** Lineage was
  inferred from node *kind*, which made the blackboard the parent of
  every verify/synthesize node: a lone synthesizer hung off the board
  with no chief edge at all, and the board looked like it was running
  the orchestration. A node now hangs off its declared dependencies, or
  off the chief when it has none, and the board gets one edge per worker
  pointing the way that worker uses it.
- **Token and tool pulses travel the dispatch edge**, not to the
  blackboard. Board traffic is drawn only when the board actually gains
  a row — each row names the node that posted it. An idle board no
  longer looks busy.
- The daemon no longer announces verify/synthesize nodes as
  `blackboard → node`. The dispatcher is the chief (or the node's
  dependencies); the board gets its own `reads` handoff, and only when
  it has something on it.

### Added

- **Editor: wikilinks are clickable.** `[[links]]` in the preview render
  as `#page=<link text>`, which the hash router could not resolve to a
  page id, so clicking did nothing. They now go through the same fuzzy
  resolver the rail uses (id, path stem, title) and open in the Editor
  rather than bouncing to the Graph tab.
- **Editor: a Back button** (top left) returns to the previously viewed
  page. The trail survives tab switches.

## 2026-08-31 — v0.12.6 — Switch Bay VS 0.3.13

**Migration:** none. **Breaking:** none. After pull, run
`make refresh BUILD=1` so the graph-search and dashboard changes load.

### Changed

- **Graph search marks hits and nothing else.** Both viewers now use the
  same dashed halo; Classic no longer recolours every edge that touches
  a hit (a 40-hit query drew the whole canvas in accent), and no longer
  forces a label onto each hit. Labels stay on the user's `labels`
  setting and type filter; hovering names the node under the cursor.
- **Search no longer auto-zooms** to the hits. The camera stays where
  you put it.
- The wiki page list marks search hits the same way the Files browser
  does, and opens the type groups that contain them for the search.
- **Atlas** drops the accent "current focus" mark. With the wiki
  resident as one scene the engine never rebuilds on focus, so that
  ring sat on an entry node nobody picked for the whole session.

### Fixed

- Graph search reported a page's `sources:` entries as `wiki/<name>`.
  They are vault files, so every source behind a hit silently matched
  nothing in the browsers (10 of 15 paths on one query here). The
  Explorer decoration in Switch Bay VS was wrong the same way, and now
  propagates to enclosing folders.
- Atlas search hits got stuck highlighted: each keystroke pinned them,
  and pinning asks for a scene rebuild, so a rebuild landing after the
  search was cleared repainted stale halos.
- Clicking empty Atlas canvas opened whatever page was last hovered —
  hover only updates on pointer *move*, so the id was routinely stale.
  Empty clicks now hit-test, and clear the selection.
- Mounting the graph with no query now clears the browsers, so a
  workspace switch cannot strand the previous workspace's highlights.
- **Agent Dashboard:** the chief of staff had no edge to the blackboard,
  leaving it floating above its own DAG when the only worker was fed by
  the board.
- **Blackboard counters were structurally zero** on the CE-curate path:
  each worker ran against a throwaway board, so nothing reached the
  parent. Workers now publish what they hand back, and clicking the
  blackboard shows the live rows in a scrollable panel.
- **CE fan-out workers appear in the DAG.** Providers that drive their
  own agent loop (claude-code) call `ce_dispatch_worker` over MCP, where
  the host's spawn interception never fires. Those dispatches are now
  recorded as DAG nodes and board rows, labelled `ce:<role> (cli)`, and
  retire with the node that dispatched them.

## 2026-08-31 — v0.12.5 — Switch Bay VS 0.3.12

**Migration:** none. **Breaking:** none. After pull, run
`make refresh BUILD=1` so the Agents tab and graph-search fix load.

### Changed

- **Agents** is a core tab (last before custom tabs). The collapsible
  bottom panel is gone. ⌘J and rail ↗ open that tab.
- The Agent Dashboard shows the **active workspace** only. A small
  Workspaces expander at the top lists running-agent counts; clicking
  a row **switches workspace** and opens that desk's dashboard.
- Chief-of-staff model checkboxes are **per workspace**. Each provider
  row has **Deselect all** on the right of the name, for catalogs full
  of older customer-compat models.
- The **Schedules** tab is removed from the strip; start/pause/stop
  stays on the Agents dashboard (can return to a tab if that feels
  crowded).

### Fixed

- Graph search highlighted files but not canvas nodes when Atlas (or a
  stuck page selection) had focused a single node. Search now highlights
  matching nodes and closes the dimming doc modal while the query is
  active.

## 2026-08-31 — v0.12.4 — Switch Bay VS 0.3.11

**Migration:** none. **Breaking:** none. After pull, run
`make refresh BUILD=1` — a daemon restart alone does not rebuild
the Agent Dashboard JS.

### Changed

- Auto / chief of staff **prefers signed-in non-local catalogs** (GitHub
  Copilot, subscriptions, BYOK) over a local rail picker. A Copilot +
  MLX desk no longer locks investigators onto MLX or a single local
  worker. Intra-provider Copilot families still fan out. Local models
  remain the fallback when remotes are denied or cooled down.
- Agent Dashboard **Chief of staff models** checkboxes under the DAG
  allowlist which catalog rows Auto may use. The effort slider still
  buys fan-out and how readily flagship models are recruited.
- `/curate` stays one CE curator (not a Switch Bay investigator DAG)
  but that curator uses the same non-local preference unless the CE
  hard rung or a per-run provider override is pinned.
- Provider-backed `/curate` again runs CE Phase 2 **workers**: the
  curator dispatches `ce_dispatch_worker` (page workers, extractors,
  then `batch_reviewer`) as fresh-context child runs on the DAG.
  Local models keep the single-session fallback (the curator *is* the
  worker) so a 7B does not nest another local server. The effort
  slider prices how many CE workers the wave may buy.

## 2026-08-28 — v0.12.3 — Switch Bay VS 0.3.10

**Migration:** none. **Breaking:** none.

### Added

- Graph view **search** (center-top). Matches wiki nodes; highlights
  them on the canvas and their files in the File browser. **×** (or
  Escape) clears. Same overlay in the VS Code graph webview, which
  badges matching Wiki-tree / Explorer files.

### Fixed

- VS Code graph **view / labels / types** controls sit at the
  bottom-left again (search took the top).
- PWA Agent Dashboard no longer lists **Recently finished** (Agent
  Space still pages recent DAGs). Compact Agents strip shows live
  runs only. Run-row extras no longer overlap neighbouring rows.

## 2026-08-27 — v0.12.2 — Switch Bay VS 0.3.9

**Migration:** none. **Breaking:** none. PWA daemon unchanged.

### Added

- **Register this folder with a wiki…** — one click from a code/docs
  window (or link folders from a wiki window). Writes
  `.curiosity/config.toml` and CE `project-dirs.json`. SBH defaults off
  in the code window.
- Status-bar **SBH on/off** pill (click → On / Off). `@switchbay /sbh`,
  `/sbh on`, `/sbh off`.
- **Ingest file… / folder…** (Wiki view, Explorer, Dashboard) via CE
  `local_ingest.py`. Paths outside the wiki use `--source-path-only`.
  Mechanical only: pypdf/text + `vault.db`. Vision stays on CURATE’s
  bounded queues (figure-extract, multimodal-table-extract,
  numeric-review) when `multimodal_recommended` is set.

### Fixed

- Wiki / Projects trees and the graph webview share WikiPage nodes from
  `.curator/graph.kuzu` (same query as CE `wiki_render`). Refresh runs
  `graph.py rebuild wiki`.
- Wiki preview resolves CE / Obsidian figure embeds (`![[figures/_assets/…]]`,
  `_assets/` relative to the page).
- Graph webview waits for a non-zero panel size before `fit`, keeps Atlas /
  label HUD inside the webview, and allows wiki figure paths as webview
  resources.
- Agent Dashboard **Stop** retires the DAG and writes `orchestration-report`
  cancelled (then tries VS Code Chat stop commands).
- Code-repo mode: resolve wiki from `.curiosity/config.toml` or
  `switchbay.wikiRoot`. Dual-cockpit (PWA or VS Code for the Web + this
  window) is documented, not a third pointer.

## 2026-08-27 — v0.12.1 — CE-faithful curate + Switch Bay VS 0.3.5

**Migration:** none. **Breaking:** `/curate` is CE CURATE (score_diff +
wiki git commit, planner pick-mode), not Switch Bay Investigators +
`propose_wiki_page`. Reviews stays for charter / non-curate proposals.

### Added

- CE-faithful **CURATE / QUERY** on PWA and Switch Bay VS: `ce_wave_prime`
  (evolve_guard + pick-mode), `ce_score_diff(new_text)`, `ce_wiki_commit`,
  `ce_evolve_guard`, `ce_dispatch_worker`, sweep verbs for numeric-review
  and multimodal table extract. Plugin `/curate` starts **Curator** with
  CE worker agents (NumericReviewer, TableExtractor, FigureExtractor, …).
- Agent Dashboard **overnight desks** (wiki curator, science monitor,
  startup/market research, AI news) with a duration. Research only.
- **Keep running 24/7** — VS Code for the Web (`code serve-web`) or
  Remote Tunnel so a browser tab can host schedules.
- MCP tool `orchestration_report` so Auto can retire a DAG when the
  wave is done (Chat staying open is not “still running”).

### Fixed

- Agent Dashboard no longer keeps finished Chat waves in **Running**.
- User-facing Switch Bay VS copy no longer mentions `:8765`.
- Install docs no longer tell you to check out `exp/vscode-plugin`
  (that branch was deleted; the plugin lives on `main`).

## 2026-08-26 — v0.12.0 — Switch Bay VS (VS Code, no daemon)

**Migration:** none. **Breaking:** none. The PWA daemon at `:8765` is
unchanged. VS Code is an additional install path.

Switch Bay can run inside VS Code as **Switch Bay VS** (`extensions/switchbay-vs/`,
VSIX 0.2.0): wiki tree, Graph/Atlas, Agent Dashboard, `@switchbay` chat,
and custom agents. Nothing listens on `:8765`. Closing VS Code stops
scheduled runs. Sideload from this repo (`make vsix`); not on the
Marketplace yet. Walkthrough: [`docs/vscode.md`](docs/vscode.md).

### Added

- **Switch Bay VS** — in-tree VSIX. First-run **Configure Python…**
  points at a Switch Bay checkout (`switchbay.repoRoot` /
  `switchbay.pythonPath`).
- **Agent Dashboard** — Economy → Maximum effort slider, named-agent
  schedules (`.workbench/state/schedules.json`), custom agents from
  `.github/agents/*.agent.md`, Models panel.
- **Local models helper** — Ollama / llama.cpp / MLX: list running
  servers and on-disk GGUF/MLX weights, pull tags, register as vendor
  **Switch Bay VS Local**.
- Sideload **update** path: install a newer VSIX over
  `switchbay.switchbay-vs`, then Reload Window.

### Fixed

- Atlas first-paint / HUD / replay wiring used by the Graph webview.

## 2026-08-25 — v0.11.4 — Reviews tab renders a page preview

**Migration:** none. **Breaking:** none.

### Fixed

- Reviews shows proposed wiki pages as a rendered preview (frontmatter
  properties + markdown), not a raw markdown dump.

## 2026-08-25 — v0.11.3 — Graph modal source links actually click

**Migration:** none. **Breaking:** none.

### Fixed

- Graph document-modal ``sources`` bind clicks on the modal root
  (not a global ``#modal-properties`` that can miss the mounted
  tab). Basename refs try ``vault/`` then ``wiki/`` from the
  frontend so Open works even if the running daemon is older.

## 2026-08-25 — v0.11.2 — Frontmatter sources open natively

**Migration:** none. **Breaking:** none.

### Fixed

- Wiki frontmatter ``sources`` (Editor preview and Graph document
  modal) are links. Click opens the file with the OS default app
  (Preview, browser, …), resolving a basename under ``vault/`` or
  ``wiki/`` when needed.

## 2026-08-25 — v0.11.1 — Enterprise Update + tester install

**Migration:** none. **Breaking:** none.

### Fixed

- Settings → Update no longer flashes on for enterprise while policy is
  loading (fail-closed). When `in_app_update` is off, the control is a
  disabled “IT package” button instead of a live GitHub update.
- In-app update, when IT bakes it on, keeps `admin.json` /
  `admin.baked.json` / `SWITCHBAY_PROFILE` across git checkout and
  rebuild. Packaged (non-git) trees skip with a message to use the
  organization package. Skill `npx` updates honour
  `install_skills_npx`; enterprise defaults to Switch Bay only
  (`updates.include_skills: false`).

### Added

- `service install --enterprise-user` (also `make install-service
  ENTERPRISE_USER=1` / `bash scripts/install.sh --enterprise-user`)
  writes `<repo>/admin.json` from the enterprise template with no
  `/Library` or ProgramData access — for testers.
- Bake `--in-app-update` and `--update-repo owner/name` so a fleet can
  self-update from GitHub without a new portal package per version,
  while keeping the bake-time policy.

## 2026-08-25 — v0.11.0 — Slideshows, Reviews, and install hardening

**Migration:** leftover `kind: deck` wiki pages are kept as ordinary
documents; their sketches stay in the Sketch library. Presentations
are HTML slideshows under `slideshows/<slug>/`. **Breaking:** sketch-deck
authoring tools (`make_slides_from_doc`, `compose_analysis`,
`author_slide`) and Sketch-tab deck mode are removed. Use
`create_slideshow` / **→ Slideshow** and `author_sketch` instead.

### Added

- HTML slideshows as the only presentation surface, with a Slideshow
  tab, markdown-from-doc creation, and **Save as PDF** (one 16:9 page
  per slide, fonts and local assets resolved).
- Reviews tab as the only proposal surface: provisional wiki writes,
  reject restores prior content, comments keep the page and feed the
  next curation cycle, close/ignore keeps remaining drafts.
- Clicking a local source or `(vault:…)` citation switches the sidebar
  to Files, expands ancestors, and highlights the row.

### Changed

- Installs consume locked `uv.lock` / `pnpm-lock.yaml`; pnpm 11 build
  scripts are an explicit allowlist.
- Enterprise Add Workspace may run only the bundled Curiosity Engine
  `scripts/setup.sh` through a narrow trusted path.
- `/curate` uses the adaptive orchestrator; Copilot-only runs can
  still spread work across distinct available models.
- Agent Space keeps the last DAG while idle and pages concurrent root
  DAGs. Atlas mounts individual nodes on the first frame.

### Fixed

- Proposal accept/reject cards no longer appear in the rail.
- Sketch tab is a library of ordinary drawings, not a slide carousel.

## 2026-08-24 — v0.10.0 — Auto orchestration

**Migration:** none. **Breaking:** none. Explicit `n≥2` fan-out and
`/route` keep their previous semantics.

Ordinary rail chat now goes through **Auto orchestration**: a
conservative policy chooses one ordinary Run, or a sparse DAG of Runs
(investigate → optional verify → synthesize), from the task and a
cost/performance preference (Economy → Maximum). Auto may still pick a
single agent. Investigators get read-only wiki/graph tools; durable
wiki writes still go through propose → reviewer.

Each workspace is its own desk. Recipe weights (which DAG to buy for
similar tasks) and last-good provider roster are stored per vault;
one workspace does not train another. Roles are computational kinds
(investigate / verify / synthesize / execute), not a user-built
standing org. The parent Run is a long-running **chief of staff**:
it can sit overnight, spawn waves while ΔU stays positive, and stop
on `OBJECTIVE_MET: yes`, idle (no stop token / no new evidence), or
user kill. A stuck *child* still times out at 15 minutes. Runtime is
constrained by provider availability and API credits, not a parent wall
clock.

### Added

- **Auto orchestration** — default for plain chat. Plan IR, DAG
  scheduler, evidence blackboard, evidence-based verifier, targeted
  expansion, hierarchical reduction when N is large.
- **Cost/performance slider** on the rail (and Zen composer). Explicit
  worker count is an advanced override (`n` on `user_input`).
- **Per-workspace learning** — recipe bandit + last-good roster, keyed
  by this vault and a coarse task-type bucket (research, finance,
  code, …). The quality proxy rewards completed, source-diverse,
  verifier-supported work, wiki/report artifacts that *landed*, and desk
  pages *reused* later — not Reviews clicks (Reviews is an undo backlog).
  `GET /api/orchestration/policy` and
  Settings reset apply to the focused workspace only. Hard bounds are
  not learnable. Provider outages (weekly limits) are a separate TTL.
- **N=1 token accounting** — ordinary Auto Runs record prompt/completion
  tokens so the learner does not treat single-agent chat as free.
- **DAG resume** — interrupted orchestrations persist a checkpoint
  (`plan.json`, `results.json`, blackboard). Daemon restart and
  `POST /api/orchestration/{id}/resume` skip finished nodes. Cancel
  does not auto-resume.
- **Overnight chief** — `OBJECTIVE_MET` stop token; after-synth
  continuation waves while ΔU > 0; `waiting_limits` pause that
  auto-resumes when a channel reopens; rail cards to start the local
  model server or spend BYOK API credits after subscriptions are
  exhausted. Credit exhaustion is reported, not tight-retried.
- **Agent space** — live DAG projection on the Agent Dashboard:
  chief-of-staff overview, handoff pulses, click a worker for its
  transcript. Canvas + rAF; no embedding model on the animation path.
- **`.orchestrator/` desk folder** — watchlist, dated briefs, filing
  cache, append-only log, playbook. Shared *input and artifacts*
  across Auto runs, not a worker group-chat.
- **Quant / lab task priors** — filings/earnings-shaped prompts and
  scientific experiment prompts get independent investigators plus
  verification; a single `execute` node may inherit parent
  `run_command` (never granted to investigators).
- **Copilot / enterprise model diversity** — when only one gateway is
  allowed, independent workers pick different models from that
  catalog. Admin policy still blocks disallowed providers.
- **Inspectable Auto trail** — when the synthesizer names concrete
  recommendations it must emit per-item wiki analysis + evidence
  pages and link them from the report.
- **Reproducible benchmark appendices** — the public bench now includes
  the repeated-use compounding pipeline, frozen held-out and supplementary
  questions, CE/raw-vault-RAG/closed-book controls, pooled noise-floor
  analysis, Sonnet archive/rewind, and the Opus curator rerun. The intro
  deck carries the updated chart on page 6 and the full Appendix Q readout.

### Changed

- **No planner LLM on Auto** — workers get deterministic slices
  (sub-questions + method-specific retrieval queries). Explicit `n≥2`
  fan-out still uses the historical planner.
- **Compact blackboard views** — verifiers see unclassified candidates;
  synthesizers see classified rows and keep minority evidence. Worker
  transcripts are never the coordination channel.
- **Utility policy** — candidate topologies scored
  `U = Q − λc(s) C − λl(s) L`; expansion uses the same ΔU test.
  Maximum still stops at diminishing returns.
- **CE model ladder** is no longer a Settings control. Auto allocates
  from the picker + keyed providers; micro-edits keep their own
  fast-model row.
- Child worker timeout is 15 minutes (was 180s, which killed
  grok-build mid-retrieval and left CLI processes running). The
  parent is not wall-clock capped. Lifetime spawn caps (max nodes /
  expansions / continuations) are off — ΔU and `OBJECTIVE_MET` are
  the brake. Parallelism on the machine is still capped.
- **Schedules tab** — recurring Auto prompts per workspace (frequency,
  prompt, started / edited / last run / run count). The daemon ticks
  due items even when that vault is not focused.
- **Readable ingest staging** — `ce_ingest` accepts a file (CE
  `local_ingest` is a directory or `--file`). Large HTML/XML/JSON
  (papers, dumps, filings) is staged as visible text so CE's 200 KiB
  extract cap indexes content, not schema. Originals stay put.
  `read_source` re-reads with the same conversion. A native iXBRL
  extractor is a future CE upgrade, not a Switch Bay parser.

### Fixed

- **Agent space looked idle** on a busy worker: child tool/text now
  persist to the run transcript; the DAG paints tool counts, provider,
  and the current tool; telemetry is *N running / M done*, not `0/5`
  while investigators are mid-retrieval.
- **Weekly-limit workers** abort on the first limit banner, cool that
  channel, and retry the same node on the next available provider.
  If none remain, Auto asks to start the local model server (then
  BYOK, then waits for a reset).
- **Chief-of-staff lead** — Agent Space quotes the *current* roster
  (N investigators → verifier → synthesizer, plus expansion counts),
  not the opening recipe's canned "three diverse investigators then
  verify". The original arm is kept as "Opened as: …" when it differs.
- **Agent space flow** — the blackboard is a DAG node; workers pulse
  amber while emitting tokens and blue while reading tools; token
  packets travel the edges. Failed/pruned nodes drop off. After a run
  the last effective roster stays as a standing desk org (at rest)
  until the next run replaces it.
- **Resume snapshots** — a snapshot worker writes `SNAPSHOT.md` every
  15s (plus per-node `live-*.json` on tools) so a daemon restart can
  restore in-flight investigators. The chief of staff is told the run
  was interrupted and gets the original goal plus that snapshot.
  Auto-resume on boot now scans every registered workspace.
- **Library report-doc ✕** — closing a durable report drops the
  transient tab.
- **Rail workspace isolation** — a background Auto in another vault
  no longer streams into the focused rail.
- **Composer crowding** — Auto slider, reasoning effort, mic, and
  prefix hints no longer overlap.
- **Settings → Restart** on a foreground `serve` re-execs that
  process.
- **Wiki browser after file-browser delete** — `wiki/**/*.md` drops
  from the page list on the next refetch.
- Vacuous verify no longer rubber-stamps empty findings as
  confidence 1.0.

### Version

0.10.0 (pre-1.0 minor). History retained.

## 2026-08-21 — v0.9.18 — plot layout

**Migration:** none. **Breaking:** none.

Long axis titles wrap instead of clipping the Plot tab tiles. Packaging
documentation lists packaging, then trust models, then endpoint
management.

### Fixed

- **Plot cards** — rotated y-axis titles no longer lose their first
  letters at the top of the tile; long x-axis titles wrap rather than
  running off the right edge.

### Version

0.9.18 (micro). History retained.

## 2026-08-21 — v0.9.17 — enterprise bake

**Migration:** none. **Breaking:** none.

`scripts/bake_enterprise.py` builds an Intune or Jamf installer tree
from the GitHub release archive. Endpoint management may deploy that
tree unsigned (path allowlist on the install directory) or after the
organization signs it. Procedure:
[`enterprise/packaging/README.md`](enterprise/packaging/README.md).

### Added

- **Packaging script** — applies Copilot host, Hugging Face, and skills
  policy; writes the Windows layout and `install.ps1`, or a macOS
  package with LaunchAgent. `make enterprise-bake PAYLOAD=…`.
- **Deployment models** — management-deployed unsigned, or
  organization-signed. SentinelOne: allow the install directory, or
  pin `switchbay.exe` after it is signed.

### Version

0.9.17 (micro). History retained.

## 2026-08-21 — v0.9.16 — enterprise SOC candidate

**Migration:** none for the default **open** profile. **Breaking:** none
on open. Enterprise payloads on this tag are the ones to wrap for a
laptop fleet.

Unsigned Win11 x64 + darwin arm64 trees attach as the workflow
finishes. Company bake Authenticode-signs / notarizes. Playbook:
[`enterprise/packaging/README.md`](enterprise/packaging/README.md).

A 4B MLX local model on a 16 GB Mac survives wiki Q&A (search → read
→ clickable `[[wikilink]]`) without Metal OOM.

### Added

- **Fleet kit** — CPython host (`switchbay.exe`), Edge GUI launcher,
  WiX skeleton + Active Setup, macOS Safari stub + pkg script,
  Intune Win32 fields, SentinelOne exclusions (`switchbay.exe`, not
  `python.exe`), `harvest.py`.
- **HTTP egress gate** — enterprise allows loopback + Copilot/GHE
  (+ HF only if baked on).
- **Tighten-only baked policy** — MDM overlay cannot re-enable a
  baked-off feature. Stamp `hf_model_download` / Copilot host at bake.
- **Win11 ConPTY** — rail terminal matches VS Code's default.
- **Wiki cite on local answers** — host appends `[[page]]` if the
  model forgets; `read_wiki_page` keeps path/title under the token cap.

### Fixed

- **4B Metal OOM** — MLX is a local desk even when the harness still
  says `applies_to: llamacpp`. Prompt-cache / concurrency caps on
  `mlx_lm.server`. Tool JSON clipped in place, not smashed to a
  preview string.
- **`what` as a shell command** — `/usr/bin/what` on macOS no longer
  hijacks "what do we know…".

### Version

0.9.16 (micro). History retained.

## 2026-08-20 — v0.9.15 — Windows paths

**Migration:** none. **Breaking:** none.

Wiki proposals, CE script allowlist matching, and local-server stop
work on Windows. 0.9.14's payloads still attached; wrap **this**
tag for Win11.

### Fixed

- **Wiki proposals** — stored paths are posix (`wiki/concepts/…`) so
  `_writable_rel` accepts them on Windows.
- **CE toolscope** — command prefixes use `as_posix()`, so a Windows
  `uv run python3 C:\…\scripts\sweep.py` matches.
- **SIGKILL** — `getattr(signal, "SIGKILL", SIGTERM)` so Stop doesn't
  crash on Win32.
- **MLX cache bytes** — case-insensitive hub dir match (Linux CI).

### Version

0.9.15 (micro). History retained.

## 2026-08-20 — v0.9.14 — enterprise profile

**Migration:** none for the default **open** profile. **Breaking:** none
on open. `SWITCHBAY_PROFILE=enterprise` (or a machine admin file) locks
to Copilot + local and turns EDR-noisy hooks off.

One codebase, two profiles. Open is today's product. Enterprise is a
flag. Admins may set `features.hf_model_download` true. Windows stop
no longer kills every `python.exe`. CI ships frozen Win11 x64 and
macOS darwin arm64 trees for packaging teams.

### Added

- **Profiles** — `open` (default) vs `enterprise`. Machine admin file
  at `%ProgramData%\SwitchBay\admin.json` / `/Library/Application
  Support/SwitchBay/admin.json`. Template: `config/admin.enterprise.json`.
- **HF downloads admin-opt-in** — enterprise default off; set
  `features.hf_model_download` true to restore Settings → Find & install.
  On-disk models still work when off.
- **Enterprise payloads** — release assets
  `switchbay-enterprise-win11-x64.zip` and
  `switchbay-enterprise-darwin-arm64.tar.gz` (relocatable CPython +
  `frontend/dist`). See `enterprise/packaging/README.md`.

### Fixed

- **Windows service stop** — `taskkill /PID` of the daemon pidfile,
  never `/IM python.exe`.
- **In-app restart** — `python -m switchbay service restart`, not Make.
- **Windows import** — `terminals.py` no longer imports `pty` at
  module level. Interactive PTY stays Unix-only.

### Version

0.9.14 (micro). History retained.

## 2026-08-20 — v0.9.13 — rail picker

**Migration:** none. **Breaking:** none.

The rail model picker opens again. 0.9.11's long-id ellipsis set
`overflow: hidden` on the 34px rail header, which clipped the menu
so a click looked like a no-op.

### Fixed

- **Rail model picker** — menu is no longer clipped by the rail head.
  Long labels still ellipsize on the pill.

### Version

0.9.13 (micro). History retained.

## 2026-08-20 — v0.9.12 — help versions

**Migration:** none. **Breaking:** none.

The Help panel (top-right ?) now shows the running Switch Bay version
and the related curiosity-engine / curiosity-merge versions. Copy
caught up with Power vs Zen, Library, custom tabs, and `/rescan`.

### Added

- **Help → versions** — Switch Bay plus installed curiosity-engine /
  curiosity-merge. npx skill installs without a git tag fall back to
  this release's pairing (CE v1.3.0, merge v0.7.0).

### Changed

- Help text: Power vs Zen, Library + custom tabs, rebuild viewer vs
  `/rescan` for stale Browser folders.

### Version

0.9.12 (micro). History retained.

## 2026-08-20 — v0.9.11 — local desks, honest watch

**Migration:** none. **Breaking:** none.

A 4B local curate no longer dumps the full tool rail (~15k prompt
tokens), Metal-OOM, and stream garbage. RAM-scaled desks plus
slash-specific palettes keep the request inside the budget. Watch
and Stop follow the server that is actually serving. Settings can
pull a GitHub release.

### Fixed

- **Local curate OOM / garbled rail** — the 4B path was offered every
  rail tool. Mid-generate Metal OOM still returned SSE 200 with
  `Privacy Privacy` junk. Local models now get a RAM-scaled desk
  (16–128 GB, capped by loaded model size) and a token budget.
  Incomplete / OOM streams surface as errors. The host runs the
  mechanical sweep so a small model is a worker, not the sweeper.
  Small rungs write Reviews scaffolds, not invented prose.
- **Watch / Stop leftover servers** — Watch always tailed
  `llama-server.log` while MLX wrote `llama-server-mlx_*.log`.
  Settings showed SERVING with no Stop when an orphan
  `start_new_session` process held the port. Watch follows the
  active slot; Stop reaps the port; spawn frees leftovers first.
- **Slash palettes** — `/curate` used the curate desk; deck populate
  and a user `/create-deck` still got the default local chat list
  (deck tools banned). Each agent-backed slash now loads only the
  tools it needs, clipped to the budget. Customize on Agent
  Dashboard → Command palettes.
- **MLX model alias** — a request that did not match `default_model`
  404'd. Alias and default now agree.
- **`yes` as chat** — typing "yes" in the rail no longer spawned the
  unix `yes` command in a new shell thread.
- **Graph remount / Atlas click** — a wiki refresh no longer drops
  the highlight or races the page closed then open again.

### Added

- **Settings → Update** — compare running Switch Bay / curiosity-engine
  / curiosity-merge to GitHub latest and apply in place, then restart.
- **Workspace plan tools** — charter / work-plan / log under
  `.workbench/plan/`.
- **Progressive `load_skill`** — frontmatter first, then one section;
  global skill reads do not raise a permission card.
- **macOS TCC notes** — python3.13 "other apps" / Keychain prompts
  documented in the README (expected on first start).

### Version

0.9.11 (micro). History retained.

## 2026-08-18 — v0.9.10 — new-install pin, global skills, honest picker

**Migration:** none. **Breaking:** none.

A new Mac with system Python 3.14 can install CE/kuzu. Skills resolve
from `~/.agents/skills` without Claude Code. Copilot and other
HTTP/CLI providers can run CE scripts as Switch Bay tools. The rail
picker only lists signed-in / present models. Atlas first paint is
the individual-node log-rim.

### Fixed

- **CE install on Python 3.14** — workspace `.venv` is pinned to 3.13
  (kuzu has no newer wheel). `install.sh` / daemon setup install the
  global curiosity-engine skill non-interactively (`skills add -g -y`).
- **Global skills without Claude Code** — discovery and new user
  skills use `~/.agents/skills` (the `npx skills add -g` target).
  `~/.claude/skills` is still scanned when present. CLI spawns set
  `CURIOSITY_ENGINE_SCRIPTS_DIR` so Copilot / Grok / Codex / Muse
  find CE without a Claude skill tree.
- **CE tools on HTTP providers** — every CE script is a Switch Bay
  tool (`ce_run` + first-class wrappers). Copilot no longer has to
  fake the skill from a sandbox without it.
- **Rail model picker** — hide unsigned / unavailable providers
  (Claude Code CLI present but not logged in is hidden). Copilot /
  MLX / llama.cpp / Ollama lists match Settings (live, not a 24h
  stale suggestion set).
- **Wiki browser after authoring** — new pages are injected into the
  viewer bundle, `[[wikilinks]]` are wired deterministically, and
  kuzu is rebuilt so the wiki list and graph update without `/curate`.
- **Plot → figure** — caption, origin, and related pages ride along
  as frontmatter + `[[wikilinks]]`.
- **Proposal review** — View stashes the report so the Reports tab
  is not empty; Accept refreshes the wiki browser and graph.
- **Atlas first paint** — opens as individual nodes with
  log-compressed rim scaling, not clustered type bubbles. Dragging the
  boundary streams the corpus (streaks + nodes/s) instead of panning
  the middle graph.

## 2026-08-17 — v0.9.9 — local MLX, plot legends, sheet SQL

**Migration:** none. **Breaking:** none.

Detect MLX weights already on disk (including other apps' Hugging Face
caches). Plot cards keep a category color legend. Table/Sheet SQL can
read workspace CSVs in DuckDB-WASM. Unsent composer text survives a
Zen ↔ Power switch.

### Fixed

- **Plot color legend** — `legend: null` on one layer no longer hides
  the shared category key (countries vanished; only dash style
  remained). Row-facet headers sit above each panel instead of
  colliding with the y-axis title. The card no longer paints a native
  “Double-click to edit” tooltip over the chart.
- **Table / DuckDB-WASM** — `read_csv_auto('/api/fs/raw/…')` and
  host-absolute paths failed in the browser. Workspace files are
  registered as buffers; SQL paths are rewritten. BigInt cells no
  longer crash `JSON.stringify`.
- **Sheet** — reuse a sheet by name instead of creating `…NG1`
  duplicates. `sheet_set_values` writes a grid in one call.
- **Grok Build spawn** — 1.0.4 rejects `--deny NotebookEdit(*)`;
  unknown deny prefixes are skipped.
- **PWA mid-restart** — a 503 while `frontend/dist` is missing is now
  a self-reloading HTML page instead of a dead “frontend not built”
  text response.
- **Settings selects** — ladder provider/model menus no longer wrap
  one letter per line.
- **Composer drafts** — unsent Zen/Power text is kept when switching
  modes or mid-prompt model picker.

### Added

- **On-disk MLX** — Settings → Local agent model lists MLX snapshots
  already in Hugging Face hub caches (including sandboxed Mac app
  caches). **Use this** starts `mlx_lm.server --model <snapshot>`
  without downloading again.
- **Per-rung effort** — each ladder row has its own effort control.

### Version

0.9.9 (micro). History retained.

## 2026-08-16 — v0.9.8 — Atlas click + preview sources

**Migration:** none. **Breaking:** none.

Clicking an Atlas node in Zen opens the page in the Editor. The Editor
preview now parses YAML source lists (same as the Graph modal) and
collapses long `sources` blocks in both previews.

### Fixed

- **Atlas node click** — a single click writes the page selection
  (hover id on pointer-down, plus `focus-changed`). Zen switches to
  the Editor; Power still opens the Graph modal. Hover no longer
  leaves a sticky focus ring on the previously clicked node.
- **Editor YAML lists** — `sources:` block lists and `[flow]` lists
  were dropped by the one-line frontmatter reader, so the preview
  showed an empty sources cell.

### Added

- **Collapsible sources** — lists with more than one entry start
  collapsed (`▸ N sources`) in the Editor preview and the Graph doc
  modal. Open/closed is remembered across pages.

### Version

0.9.8 (micro). History retained.

## 2026-08-15 — v0.9.7 — Atlas minimap wheel zoom

**Migration:** none. **Breaking:** none.

Wheel-zoom while hovering the overview map now works in Atlas the same
way it already did in Classic. In Zen the map re-parks from the live
chat-box / pill rectangle, so float, tab, and collapse do not cover it
or swallow the gesture.

### Fixed

- **Atlas minimap wheel** — the overview canvas sat on top of the
  plotting area with no wheel handler, so hover-zoom died. The host now
  forwards that wheel to the main Atlas canvas, keeping the current
  view centre (Classic's contract).
- **Zen map lift** — `--sy-minimap-bottom` is measured from the graph
  pane vs the floating box or collapsed pill, not a fixed `boxH + 30`.
  Docked chat (right-pane tab) leaves the map in the default corner.

### Version

0.9.7 (micro). History retained.
