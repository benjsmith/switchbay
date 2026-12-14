# Wiki health

Switch Bay checks the active workspace's wiki in the background, so links
and extracted assets that break outside the app are found and fixed: a file
deleted in Finder, a folder renamed in a terminal, a sync service that drops
an image.

## What it checks

- **Wikilinks and embeds** (`[[page]]`, `[[page|label]]`, `[[page#Heading]]`,
  `![[chart.png]]`) reach a page by path, file name or title, the same way
  curiosity-engine and the app's link opener resolve them. `slideshow:`,
  `report:` and `worksheet:` links reach their folders.
- **Markdown links and images** reach a file relative to the page, the wiki
  root or the workspace. A `#heading` or `^block` anchor has to exist on the
  target page.
- **Vault citations** (`(vault:paper.pdf)`) name a file in `vault/`.
- **Figure pages** (`type: figure`) have their image in
  `wiki/figures/_assets/`, and it is a PNG that is not empty.
- **Extracted-table pages** (`type: extracted-table`) have their table, and a
  snapshot page has its rows in `.curator/tables.db`.

Links in code blocks, inline code and HTML comments are ignored, as are
`.git`, `_archive` and `_suspect` folders.

## When it runs

The first full check runs 20 seconds after a workspace opens. After that,
file changes are checked as they happen, 2 seconds after they stop (at most
30 seconds into a burst), and only the pages a change can affect are checked
again. A full check also runs every 6 hours, or every 15 minutes where file
events are not available. **Settings › Wiki health › Check now** runs one at
once.

On a 26,700-page wiki a full check takes about 4.5 seconds and a change takes
10 to 30 milliseconds.

## Certain and uncertain findings

Most findings are certain. Some are marked uncertain: a missing anchor, a
target that looks like placeholder text, a link on a template page such as
`schema.md`, a link that leaves the workspace, a link to a wiki folder rather
than a page.

With the model check on, one small call settles them: it confirms or
dismisses up to 20 uncertain findings, and reads up to 3 pages that changed
outside Switch Bay for malformed links such as `[[page]`. A malformed link is
kept only if its text is really on the page. There is at most one call every
10 minutes, with a 700-token answer. It uses the workspace's cheapest model
rung, or else the model curate uses, and only a subscription or local
provider unless you allow a paid API key (see below). Uncertain findings with
no verdict are listed but never fixed.

## Fixing

Fixes run as a targeted curate that works only on the listed findings: it
repoints a link to the page it meant, unlinks text whose target is gone
without creating empty pages, regenerates a missing figure image, and
restores a missing table. It never deletes pages. You can run the same fix
by hand with `/curate health`.

Whether a fix starts on its own depends on the **curate usage cap**
(see below):

- **No cap** (the default): the fix starts in the background and the rail
  says what it is fixing.
- **A cap**: a card on the rail lists the issues by kind with examples and
  says how many curates have run today, for example "2 of 5 curates used
  today". It asks before starting. Once today's cap is used up, no card is
  offered.

Each fix covers at most 40 findings. Nothing starts while any curate is
running in the workspace or in the minute after one ends, fixes are at least
30 minutes apart, and a finding that a fix was started for, or that you
dismissed, is not tried again for 7 days. A workspace with no `vault/`
folder is reported once and never fixed automatically.

## Curate usage cap

`curate_usage_cap` is the most curate runs Switch Bay starts in one day
(local time), across every workspace. It counts every curate: `/curate`,
the Desks panel, the curate button, scheduled curates and wiki health
fixes. When it is not set, there is no limit.

**Health fixes.** With a cap set, each fix waits for approval on the rail,
as described above.

**Curates you start.** When a cap is set and today's usage has reached 80%
of it, a curate you start waits before it runs. A card on the rail shows
the usage, for example "4 of 5 curates used today", and asks whether to
raise the cap or keep it:

- **Raise cap** shows a box for the new value. The cap is changed and the
  curate starts. The new value must be higher than today's usage.
- **Keep cap** starts the curate if there is room left today. If the cap is
  used up, the curate does not start, and the card says so.

Below 80%, a curate you start runs without a prompt. With no cap, there is
never a prompt.

**Scheduled curates** cannot ask, so a scheduled curate is skipped with a
notice when today's cap is used up.

From the API, `POST /api/ce-action/run` and `POST /api/desks/curate/start`
answer 409 when a curate waits for this choice. The body has `started:
false`, an `error` message, and `curate_cap_prompt` with `id`, `usage`,
`used_today`, `cap`, `remaining`, `over_cap` and `keep_proceeds`. Answer
with `POST /api/curate-cap/decide` and `{"id": ..., "decision": "raise",
"cap": 8}` or `{"id": ..., "decision": "keep"}`. `GET
/api/curate-cap/pending` lists waiting curates, and `GET /api/curate-usage`
returns today's usage and the cap.

## Settings

In **Settings › Wiki health**, or in `~/.config/switchbay/settings.json`:

| Key | Default | Meaning |
| --- | --- | --- |
| `wiki_health_checks` | `true` | Run the background checks. |
| `wiki_health_model_check` | `true` | Send uncertain findings to the model check. |
| `wiki_health_model_check_allow_api` | `false` | Let the model check use a paid API key when no subscription or local model is set up. Only in the settings file. |
| `curate_usage_cap` | none | Curate runs a day, counting every curate. Unset: no limit, and health fixes start on their own. A number: health fixes ask first, and curates you start ask once 80% of it is used. |

## Where results are

- **Settings › Wiki health** shows the latest check and the first findings.
- `GET /api/wiki-health` returns the report, and `/api/core-skills/status`
  has a `wiki_health` summary.
- The report is stored in `.workbench/state/wiki-health.json` in the
  workspace.
- `python -m switchbay.wiki_health <workspace> [--json]` runs a check from
  the command line without the daemon.
