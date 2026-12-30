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

**Settings** in the profile list opens the profile catalog. The left
side lists the five presets, any custom profiles, and **New custom
profile**. The right side edits the selected profile: identity,
surfaces, defaults, and wiki and ontology.

Changes save as you make them. Text fields wait briefly after you
stop typing. There is no Save button. **Close** dismisses the catalog.
**Undo** reverses the last change.

- **Workspace** saves the edits for this workspace only.
- **Global** saves them for every workspace on this profile, except
  workspaces already set to Workspace.

The first switch to Global in a Settings visit asks Yes or No when
one or more of those workspaces are Workspace-scoped, and lists
those workspace paths. Yes lets later edits apply globally. No
returns to Workspace. Global is not written until Yes.

**Restore defaults** is always visible in the edit pane. For a preset
it restores the built-in preset. For a custom profile it restores the
settings stored when that profile was created. Restore uses the
current Workspace or Global scope, and the same Global confirm
applies. Restore is unavailable when the profile already matches
those defaults, or when an admin lock is on.

**Delete** removes a custom profile after a confirmation. Presets
cannot be deleted.

**+** and **New custom profile** ask for a name in the catalog, then
an optional glyph. A blank glyph uses the Workbench mark.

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
