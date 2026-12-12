"""What a request asked to get back, and whether it exists yet.

A long rail goal ("write an overview report and put it in the
Library") used to end whenever the model stopped calling tools, even if
the report was never made. `expected` reads the request for a named
result and where it should land; `found` and `missing` check the
workspace. The progress reviewer (progress_review.py) uses them to keep
the agent going until the result exists or the run is stuck.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any


_MAKE = re.compile(
    r"\b(write|create|make|produce|draft|build|generate|prepare|put|"
    r"publish|save|add)\b", re.I,
)
_LIBRARY = re.compile(r"\b(in|into|to)\s+(the\s+)?library\b", re.I)
_REPORT = re.compile(r"\b(report|write-?up)s?\b", re.I)
_SLIDES = re.compile(r"\b(slides|slideshow|presentation)\b", re.I)


@dataclass(frozen=True)
class Deliverable:
    """One requested result: `kind` is report or slideshow;
    `destination` is library, reviews or slideshows."""

    kind: str
    destination: str

    def describe(self) -> str:
        if self.kind == "slideshow":
            return "a slideshow under slideshows/"
        if self.destination == "library":
            return "a report saved in the Library (reports/<slug>/)"
        return "a report in the Reviews tab"

    def to_dict(self) -> dict[str, str]:
        return {"kind": self.kind, "destination": self.destination}


def expected(text: str) -> Deliverable | None:
    """The result a request names, or None when it names none.

    Conservative on purpose: only an explicit ask to make a report,
    write-up or slideshow, or to put something in the Library, counts.
    Questions and chat answers never get a contract.
    """
    t = str(text or "")
    if not _MAKE.search(t):
        return None
    if _SLIDES.search(t):
        return Deliverable("slideshow", "slideshows")
    if _LIBRARY.search(t):
        return Deliverable("report", "library")
    if _REPORT.search(t):
        return Deliverable("report", "reviews")
    return None


def found(d: Deliverable, workspace: Path, since: float) -> list[dict[str, Any]]:
    """Results of kind `d` made or updated after `since` (epoch s)."""
    from . import html_decks, report_packages, reports

    if d.kind == "slideshow":
        return [
            {"where": "slideshows", "slug": m.get("slug"), "title": m.get("title")}
            for m in html_decks.list_decks(workspace)
            if float(m.get("updated_at") or 0) > since
        ]
    lib = [
        {"where": "library", "slug": m.get("slug"), "title": m.get("title")}
        for m in report_packages.list_packages(workspace)
        if float(m.get("updated_at") or 0) > since
    ]
    if d.destination == "library":
        return lib
    eph = [
        {"where": "reviews", "id": m.get("id"), "title": m.get("title")}
        for m in reports.created_since(workspace, since)
    ]
    return eph + lib


def missing(d: Deliverable, workspace: Path, since: float) -> bool:
    return not found(d, workspace, since)


def not_finished(d: Deliverable, workspace: Path, since: float) -> str:
    """Plain report for the user when the result is still missing."""
    lines = [f"Not finished: {d.describe()} does not exist yet."]
    if d.kind == "report":
        made = found(Deliverable("report", "reviews"), workspace, since)
        if made:
            names = ", ".join(f"\u201c{m.get('title')}\u201d" for m in made[:5])
            lines.append(f"What exists: {names} (in Reviews, not the Library).")
        else:
            lines.append("What exists: no report was made in this run.")
    else:
        lines.append("What exists: no slideshow was made in this run.")
    lines.append(
        f"What's missing: {d.describe()}. Ask again to continue from here."
    )
    return "\n".join(lines)
