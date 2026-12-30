# Product profiles

A product profile chooses which tabs, desks, Settings groups and
defaults a workspace shows. One install serves every profile. Full
(shown as Workbench) is the default until a profile is chosen.

## Choose a profile

The product glyph and the name in the top left open the profile list.
The brand line reads `switchbay | Workbench`, or the current profile
name. Pick a row to apply that profile to the focused workspace.
The last profile set becomes the default for a newly created
workspace. An existing workspace with no recorded profile stays on
Workbench.

Shipped profiles:

| Profile | Name | Emphasis |
|---|---|---|
| Full | Workbench | Today's workbench |
| Coding | Coder | Shared session, Live Preview, Code desk. Graph starts off and can be turned back on |
| Science | Scientist | Graph, curation, literature review. Table, Live Preview, and the Code desk start hidden. `/research` searches papers |
| Engineering | Engineer | Graph, tables, sharing findings. `/rca` seats the RCA desk |
| Helper | Assistant | Zen, graph, chat and agents. The shipped Assistant profile locks Zen until that profile's config turns the lock off. Packs, MCP, Pi, wiki health detail and comms streams start hidden |

Chat, the rail, Settings and the model picker stay available on
every profile.

## Customize

**Settings** in the profile list opens the profile defaults: tabs,
desks, cockpit, graph, landing tab, colours and curator guidance.

- **Workspace** saves the edits for this workspace only.
- **Global** saves them for every workspace on this profile, except
  workspaces already set to Workspace.

Saving Global asks Yes or No when one or more of those workspaces
are Workspace-scoped. Yes moves them to the Global customization.
No leaves them as they are.

**+** asks for a name and creates a profile that starts from
Workbench.

## Where the files live

| File | Role |
|---|---|
| `~/.config/switchbay/product.json` | Last profile set. Missing means Workbench |
| `~/.config/switchbay/products/<id>.json` | Global overlay or a custom profile |
| `~/.config/switchbay/products/<id>.svg` | Glyph for a custom profile |
| machine-local workspace `config/product.json` | This workspace's profile, scope, and Workspace overrides |

On Windows the config directory is `%LOCALAPPDATA%\switchbay\config\`.

An admin file can pin the profile:

```json
{
  "product": {
    "lock": true,
    "definition": "coding",
    "allow": ["coding"]
  }
}
```

Admin feature flags still win. A profile cannot turn sharing or
egress back on when the admin file turned them off.

## Wiki vocabulary

A newly registered workspace receives a meta-ontology file when that
file is absent. An in-repo wiki workspace keeps
`.curator/meta-ontology.yaml`. A plain coding tree keeps the file in
the companion store so the git checkout stays clean. An existing file
is never overwritten. An existing workspace with no file stays
unchanged until you choose a profile or turn the wiki on. Extra page
types get a stable colour in the graph and the file browser, with a
light value and a dark value.
