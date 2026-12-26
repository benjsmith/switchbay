# Saved prompts

`/prompts` runs a saved prompt from one JSONL file. It is a lighter
option than writing a skill.

## The file

The file is `prompts.jsonl` in the Switch Bay config directory:

- Linux and macOS: `~/.config/switchbay/prompts.jsonl`
- Windows: `%LOCALAPPDATA%\switchbay\config\prompts.jsonl`

Open it from Settings → Sharing → Thread sharing → **Open saved prompts**, or
open `switchbay-config/prompts.jsonl` in the Editor. Saving in the
Editor writes the config file.

The first time the file is needed, Switch Bay writes a starter copy.
That copy includes the Settings **more info** prompts in a `help`
section, then comment lines that show how to add your own.

## Format

One JSON object per line:

```json
{"section":"deck","name":"latest","description":"Project update deck","prompt":"Create update html deck for project {PROJECT} for the period from {PERIOD_START} to {PERIOD_END}."}
```

`section` and `name` are lowercase letters, digits, `_`, or `-`.
`description` is optional and appears in autocomplete.

JSONL has no comments. A line whose first non-space character is `#`
is ignored, and so is a blank line. Use those lines for notes. A
malformed line is skipped and reported; other records still load.

## Invoke

```
/prompts help sharing
/prompts deck latest [alpha,2026-Q3,2026-Q4]
```

The first argument is the section. The second is the prompt name.

Typing `/prompts` in the rail lists sections. After a section, the
list shows that section's prompts. If a prompt has variables, the
popup names them.

## Variables

Write a variable in the prompt as `{PROJECT}`. Pass values as a
comma-separated list in square brackets, in the same order the names
first appear in the prompt.

If a required variable is omitted, the rail asks for the values by
name and waits. The next reply in that thread fills them and runs
the prompt. Send `/prompts cancel` to stop waiting. A reply in
another thread does not fill the prompt. A wrong value count is
reported and the prompt is not run with blanks.

`{VERSION}`, `{DOCS_TAG}`, `{DOCS_BASE}`, and `{DOCS_BLOB}` are filled
from the installed Switch Bay version. Settings more-info prompts use
them to point at the matching docs tag on GitHub
(`benjsmith/switchbay`, tag `v` plus the installed version).

## Settings more info

Each Settings group has a **more info** link. It opens a new thread
and sends the matching `help` prompt, using the model currently
chosen in the rail.
