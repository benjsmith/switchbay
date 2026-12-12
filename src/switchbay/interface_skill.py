"""The switchbay-interface skill, generated on demand.

The rail agent cannot see the screen. This skill tells it which tabs
exist, what lands where, and every slash command, built from the verb
registry and the default tab list each time it is loaded, so it cannot
drift from the running code.
"""

from __future__ import annotations

NAME = "switchbay-interface"
DESCRIPTION = (
    "Switch Bay's own interface: tabs, where results land (Reviews, "
    "Library, Slideshow, Plot), and every slash command. Use when you "
    "need to tell the user how to reach something, or before saying a "
    "part of the interface cannot do something."
)

# Tabs that come and go (not in the default strip).
_EXTRA_TABS = (
    ("Reviews", "report", "Proposed wiki pages and create_report output. "
     "Closing it accepts what is left. /reviews or open_reviews brings it back."),
    ("Slideshow", "html-deck", "HTML slideshows from create_slideshow (slideshows/<slug>/)."),
    ("Report", "report-doc", "A durable report from the Library (reports/<slug>/)."),
    ("Intro", "intro", "The intro deck. /intro brings it back."),
)

_WHERE = (
    "- create_report: shows in Reviews only (machine-local state).",
    "- save_report_to_library: keeps a create_report report in the Library "
    "as reports/<slug>/.",
    "- create_slideshow: slideshows/<slug>/, listed in the Library.",
    "- save_plot: the Plot tab, and listed in the Library.",
    "- propose_wiki_page / propose_page_edit: written provisionally, listed in Reviews.",
    "- Reading tools never change the user's tab or selection.",
)


def body() -> str:
    from . import modestore, verbs

    lines = ["# Switch Bay interface", "",
             "You cannot see the screen. ui_state lists the open tabs and "
             "the one in front; open_tab brings one forward when the user "
             "asks.", "", "## Tabs", ""]
    for t in modestore.DEFAULT_MODE.get("tabs", []):
        lines.append(f"- {t['title']} (kind {t['kind']})")
    for title, kind, what in _EXTRA_TABS:
        lines.append(f"- {title} (kind {kind}): {what}")
    lines += ["", "## Where results land", "", *_WHERE, "",
              "## Slash commands", "",
              "The user types these in the rail. You cannot run them; tell "
              "the user which one to type.", ""]
    seen: set[str] = set()
    for verb in sorted({v.name: v for v in verbs.REGISTRY.values()}.values(),
                       key=lambda v: v.name):
        if verb.name in seen:
            continue
        seen.add(verb.name)
        alias = f" (also /{', /'.join(verb.aliases)})" if verb.aliases else ""
        desc = " ".join(str(verb.description or "").split())
        lines.append(f"- /{verb.name}{alias}: {desc}")
    return "\n".join(lines) + "\n"


def skill():
    from .skillkit import Skill

    return Skill(
        name=NAME,
        description=DESCRIPTION,
        source="builtin",
        path=f"builtin:{NAME}/SKILL.md",
        body=body(),
        when_to_use=DESCRIPTION.split(". ")[1] if ". " in DESCRIPTION else DESCRIPTION,
    )
