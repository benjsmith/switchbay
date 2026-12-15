"""Background wiki health: watch the disk, check, decide what to fix.

The daemon runs one `HealthMonitor` for the active workspace. It
watches `wiki/`, `vault/`, the app folders a wikilink can name and
`.curator/tables.db` with filesystem events, waits for a burst of
changes to settle, and hands the changed paths to the
`wiki_health.WikiIndex`, which re-checks only the affected pages.
Events can be missed (a sleeping laptop, a sync client that rewrites
a folder, an inotify limit), so a full scan also runs at start-up and
every few hours.

Everything here is free of aiohttp so it can be tested directly; the
daemon glue (model call, curate launch, rail card) is in
`httpapi/wiki_health.py`.

State files, machine-local under `<workspace>/.workbench/state/`:

* `wiki-health.json` — the latest report;
* `wiki-health-state.json` — model verdicts, the findings a fix was
  already started for, the pending approval and recent run times.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Awaitable, Callable, Iterable

from . import atomicio
from .wiki_health import (
    KIND_LABELS, WATCHED_DIRS, WikiIndex, count_findings, finding_id,
)

log = logging.getLogger("switchbay.wiki_health")

# A burst of saves (an editor, a git checkout, a sync client) settles
# for this long before it is checked, but never waits longer than
# MAX_WAIT_S.
DEBOUNCE_S = 2.0
MAX_WAIT_S = 30.0
# Backstop full scans.
STARTUP_DELAY_S = 20.0
FULL_SCAN_EVERY_S = 6 * 3600.0
FULL_SCAN_EVERY_NO_EVENTS_S = 15 * 60.0   # when filesystem events are unavailable
# A batch this large is cheaper as one full scan.
FULL_SCAN_BATCH = 2000

# Fix policy.
FIX_COOLDOWN_S = 30 * 60.0       # between health fixes in one workspace
RETRY_AFTER_S = 7 * 24 * 3600.0  # before a finding a fix was started for is tried again
SETTLE_AFTER_CURATE_S = 60.0     # the tail of a curate's own writes
MAX_FIX_FINDINGS = 40            # per fix, so one run stays small
# Kinds a curate cannot fix from inside the wiki.
UNFIXABLE = {"vault_missing"}

# Model check bounds: one call, at most this much in it.
VERIFY_MAX_FINDINGS = 20
VERIFY_MAX_PAGES = 3
VERIFY_PAGE_CHARS = 2500
VERIFY_CONTEXT_CHARS = 300
VERIFY_MAX_TOKENS = 700
VERIFY_MIN_INTERVAL_S = 10 * 60.0
# Each call that comes back empty doubles the wait for the next one, up
# to VERIFY_MAX_INTERVAL_S; from VERIFY_UNAVAILABLE_AFTER empty calls in a
# row the status says the model check is unavailable.
VERIFY_MAX_INTERVAL_S = 6 * 3600.0
VERIFY_UNAVAILABLE_AFTER = 2

_IGNORED_SUFFIXES = (".swp", ".swx", ".tmp", ".part", ".crdownload", "~")
_IGNORED_NAMES = {".DS_Store", "4913", "Thumbs.db", "desktop.ini"}


def state_dir(workspace: Path) -> Path:
    return Path(workspace) / ".workbench" / "state"


def report_path(workspace: Path) -> Path:
    return state_dir(workspace) / "wiki-health.json"


def policy_path(workspace: Path) -> Path:
    return state_dir(workspace) / "wiki-health-state.json"


def _read_json(p: Path) -> dict[str, Any]:
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def load_report(workspace: Path) -> dict[str, Any]:
    return _read_json(report_path(workspace))


def save_report(workspace: Path, report: dict[str, Any]) -> None:
    p = report_path(workspace)
    p.parent.mkdir(parents=True, exist_ok=True)
    atomicio.write_json_atomic(p, report)


def load_state(workspace: Path) -> dict[str, Any]:
    st = _read_json(policy_path(workspace))
    if not isinstance(st.get("verdicts"), dict):
        st["verdicts"] = {}      # finding id -> {"verdict", "why", "at"}
    if not isinstance(st.get("attempted"), dict):
        st["attempted"] = {}     # finding id -> when a fix was started for it
    if not isinstance(st.get("model_found"), list):
        st["model_found"] = []   # malformed links the model check pointed out
    st.setdefault("pending", None)
    st.setdefault("last_fix_at", 0.0)
    st.setdefault("last_verify_at", 0.0)
    if not isinstance(st.get("verify_failures"), int):
        st["verify_failures"] = 0   # model checks in a row that returned nothing
    if not isinstance(st.get("fix_not_before"), (int, float)):
        st["fix_not_before"] = 0.0  # no fix starts before this time (a provider cooldown)
    return st


def save_state(workspace: Path, state: dict[str, Any]) -> None:
    p = policy_path(workspace)
    p.parent.mkdir(parents=True, exist_ok=True)
    atomicio.write_json_atomic(p, state)


# change collection ---------------------------------------------------


def relevant(workspace: Path, path: str) -> bool:
    """Whether a changed path can affect a link, an image or a table."""
    try:
        rel = Path(path).relative_to(workspace)
    except ValueError:
        return False
    parts = rel.parts
    if not parts:
        return False
    if parts[0] == ".curator":
        return len(parts) == 2 and parts[1].startswith("tables.db")
    if parts[0] not in WATCHED_DIRS:
        return False
    name = parts[-1]
    if name in _IGNORED_NAMES or name.endswith(_IGNORED_SUFFIXES):
        return False
    return not any(p.startswith(".") for p in parts)


class ChangeCollector:
    """Paths changed since the last drain. Fed from the watcher thread,
    drained on the event loop."""

    def __init__(self, workspace: Path):
        self.workspace = Path(workspace)
        self._lock = threading.Lock()
        self._paths: set[str] = set()
        self.last_event = 0.0
        self.first_event = 0.0
        self._loop: asyncio.AbstractEventLoop | None = None
        self.wake = asyncio.Event()

    def bind(self, loop: asyncio.AbstractEventLoop) -> None:
        self._loop = loop

    def add(self, *paths: str) -> None:
        keep = [p for p in paths if p and relevant(self.workspace, p)]
        if not keep:
            return
        now = time.monotonic()
        with self._lock:
            if not self._paths:
                self.first_event = now
            self._paths.update(keep)
            self.last_event = now
        loop = self._loop
        if loop is not None and not loop.is_closed():
            try:
                loop.call_soon_threadsafe(self.wake.set)
            except RuntimeError:  # the loop closed between the check and the call
                pass

    def pending(self) -> int:
        with self._lock:
            return len(self._paths)

    def drain(self) -> set[str]:
        with self._lock:
            out, self._paths = self._paths, set()
        return out


def start_observer(workspace: Path, collector: ChangeCollector) -> Any | None:
    """Filesystem events for the watched folders, or None when watchdog
    is missing or the platform refuses (the full-scan backstop then runs
    more often)."""
    try:
        from watchdog.events import FileSystemEventHandler
        from watchdog.observers import Observer
    except ImportError:
        log.info("wiki health: watchdog is not installed; using periodic scans only")
        return None

    class _Handler(FileSystemEventHandler):
        def on_any_event(self, event: Any) -> None:
            kind = getattr(event, "event_type", "")
            if kind in ("opened", "closed_no_write"):
                return
            collector.add(_fs(getattr(event, "src_path", "")), _fs(getattr(event, "dest_path", "")))

    ws = Path(workspace)
    obs = Observer()
    handler = _Handler()
    try:
        # The root itself, not recursive: notices a watched folder appearing.
        obs.schedule(handler, str(ws), recursive=False)
        for d in WATCHED_DIRS:
            if (ws / d).is_dir():
                obs.schedule(handler, str(ws / d), recursive=True)
        if (ws / ".curator").is_dir():
            obs.schedule(handler, str(ws / ".curator"), recursive=False)
        obs.daemon = True
        obs.start()
    except Exception as exc:  # noqa: BLE001 — inotify limits, permissions
        log.warning("wiki health: filesystem events unavailable (%s); using periodic scans", exc)
        _stop_observer(obs)
        return None
    return obs


def _fs(p: Any) -> str:
    if isinstance(p, bytes):
        return p.decode("utf-8", "surrogateescape")
    return str(p or "")


def _stop_observer(obs: Any) -> None:
    try:
        obs.stop()
        if obs.is_alive():
            obs.join(timeout=5)
    except Exception:  # noqa: BLE001
        pass


# the monitor ---------------------------------------------------------


OnChecked = Callable[[dict[str, Any], dict[str, Any]], Awaitable[None]]


class HealthMonitor:
    """Keeps one workspace's index current and reports after each check.

    `on_checked(report, info)` is awaited after every check; `info` says
    whether it was a full scan, and which pages were checked again."""

    def __init__(
        self,
        workspace: Path,
        on_checked: OnChecked,
        *,
        debounce_s: float = DEBOUNCE_S,
        max_wait_s: float = MAX_WAIT_S,
        startup_delay_s: float = STARTUP_DELAY_S,
        full_every_s: float = FULL_SCAN_EVERY_S,
        use_events: bool = True,
    ):
        self.workspace = Path(workspace)
        self.on_checked = on_checked
        self.debounce_s = debounce_s
        self.max_wait_s = max_wait_s
        self.startup_delay_s = startup_delay_s
        self.full_every_s = full_every_s
        self.use_events = use_events
        self.index = WikiIndex(self.workspace)
        self.collector = ChangeCollector(self.workspace)
        self._observer: Any | None = None
        self._task: asyncio.Task | None = None
        self._lock = asyncio.Lock()
        self._full_requested = False
        self.ready = False
        self.last_full_at = 0.0
        self.last_timing: dict[str, Any] = {}

    async def start(self) -> None:
        self.collector.bind(asyncio.get_running_loop())
        self._task = asyncio.create_task(self._run(), name=f"wiki-health:{self.workspace.name}")

    async def stop(self) -> None:
        task, self._task = self._task, None
        if task is not None:
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass
        obs, self._observer = self._observer, None
        if obs is not None:
            await asyncio.to_thread(_stop_observer, obs)

    @property
    def events_on(self) -> bool:
        return self._observer is not None

    def request_full_scan(self) -> None:
        self._full_requested = True
        self.collector.wake.set()

    async def full_scan(self) -> dict[str, Any]:
        async with self._lock:
            # Changes made during the scan are picked up by the next batch.
            self.collector.drain()
            timing = await asyncio.to_thread(self.index.full_scan)
            self.ready = True
            self.last_full_at = time.time()
            self.last_timing = {"kind": "full", **timing}
            report = self.index.report()
        report["timing"] = self.last_timing
        await self.on_checked(report, {"full": True, "pages": []})
        return report

    async def check_paths(self, paths: Iterable[str]) -> dict[str, Any]:
        batch = list(paths)
        if not self.ready or len(batch) >= FULL_SCAN_BATCH:
            return await self.full_scan()
        async with self._lock:
            res = await asyncio.to_thread(self.index.apply_changes, batch)
            self.last_timing = {"kind": "incremental", "paths": len(batch),
                                "rechecked": len(res["rechecked"]), "s": res["s"]}
            report = self.index.report()
        report["timing"] = self.last_timing
        await self.on_checked(report, {"full": False, "pages": res["rechecked"], "paths": batch})
        return report

    async def _run(self) -> None:
        try:
            await asyncio.sleep(self.startup_delay_s)
            if self.use_events:
                # Events before the first full scan are covered by it.
                self._observer = await asyncio.to_thread(
                    start_observer, self.workspace, self.collector)
            await self._safe(self.full_scan())
            while True:
                every = self.full_every_s if self.events_on else min(
                    self.full_every_s, FULL_SCAN_EVERY_NO_EVENTS_S)
                due = max(0.001, self.last_full_at + every - time.time())
                try:
                    await asyncio.wait_for(self.collector.wake.wait(), timeout=due)
                except asyncio.TimeoutError:
                    await self._safe(self.full_scan())
                    continue
                self.collector.wake.clear()
                if self._full_requested:
                    self._full_requested = False
                    await self._safe(self.full_scan())
                    continue
                await self._settle()
                batch = self.collector.drain()
                if batch:
                    await self._safe(self.check_paths(batch))
        except asyncio.CancelledError:
            return

    async def _settle(self) -> None:
        """Wait until changes stop for debounce_s, or max_wait_s passed."""
        while self.collector.pending():
            now = time.monotonic()
            quiet = self.debounce_s - (now - self.collector.last_event)
            cap = self.max_wait_s - (now - self.collector.first_event)
            wait = min(quiet, cap)
            if wait <= 0:
                return
            await asyncio.sleep(wait)

    async def _safe(self, coro: Awaitable[Any]) -> None:
        try:
            await coro
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            log.exception("wiki health check failed for %s", self.workspace)


# what to fix ---------------------------------------------------------


def _verdict(state: dict[str, Any], fid: str) -> str:
    v = (state.get("verdicts") or {}).get(fid)
    return str(v.get("verdict") or "") if isinstance(v, dict) else ""


def open_findings(report: dict[str, Any], state: dict[str, Any]) -> list[dict[str, Any]]:
    """The report's findings plus any malformed links the model check
    pointed out, minus the ones it dismissed, each with its status:
    certain, confirmed or unchecked."""
    out: list[dict[str, Any]] = []
    for f in list(report.get("findings") or []) + list(state.get("model_found") or []):
        v = _verdict(state, str(f.get("id")))
        if v == "dismissed":
            continue
        g = dict(f)
        g["verdict"] = v or ("unchecked" if f.get("ambiguous") else "certain")
        out.append(g)
    return out


def fixable(findings: list[dict[str, Any]], state: dict[str, Any], *, now: float) -> list[dict[str, Any]]:
    """Findings a fix should address now: certain or confirmed, of a kind
    a curate can fix, and not started on in the last RETRY_AFTER_S."""
    attempted = state.get("attempted") or {}
    out = []
    for f in findings:
        if f.get("kind") in UNFIXABLE or f.get("verdict") not in ("certain", "confirmed"):
            continue
        at = attempted.get(str(f.get("id")))
        if isinstance(at, (int, float)) and now - at < RETRY_AFTER_S:
            continue
        out.append(f)
    return out


@dataclass
class Plan:
    action: str                    # none | wait | auto | ask | capped
    findings: list[dict[str, Any]] = field(default_factory=list)
    reason: str = ""


def plan_fix(
    report: dict[str, Any],
    state: dict[str, Any],
    *,
    cap: int | None,
    used_today: int,
    curate_active: bool,
    last_curate_end: float,
    now: float,
    auto_fix: bool = False,
) -> Plan:
    """Decide what to do with a fresh report.

    * no cap and automatic fixes on: start a targeted curate in the
      background (auto);
    * no cap and automatic fixes off (the default): ask on a rail card (ask);
    * a cap: ask on a rail card (`ask`), or `capped` once today's curate
      runs, manual ones included (`used_today`), reach it;
    * nothing new, a curate running, or inside a cooldown: `none` or
      `wait`.

    A fix cannot re-trigger itself: the findings it was started for are
    not retried for a week, and nothing starts while any curate runs in
    the workspace or in the minute after one ends."""
    todo = fixable(open_findings(report, state), state, now=now)
    if not todo:
        return Plan("none", reason="nothing new to fix")
    todo = todo[:MAX_FIX_FINDINGS]
    if curate_active:
        return Plan("wait", todo, "a curate is running in this workspace")
    if now - last_curate_end < SETTLE_AFTER_CURATE_S:
        return Plan("wait", todo, "a curate has just finished")
    if now - float(state.get("last_fix_at") or 0.0) < FIX_COOLDOWN_S:
        return Plan("wait", todo, "a health fix started less than 30 minutes ago")
    if now < float(state.get("fix_not_before") or 0.0):
        return Plan("wait", todo, "the last fix failed and its provider is cooling down")
    if cap is None:
        if auto_fix:
            return Plan("auto", todo, "automatic fixes are on and no curate usage cap is set")
        return Plan("ask", todo, "automatic fixes are off")
    if used_today >= cap:
        return Plan("capped", todo, f"today's curate usage cap of {cap} is used up")
    return Plan("ask", todo, f"a curate usage cap of {cap} a day is set")


def verify_interval(state: dict[str, Any]) -> float:
    """Seconds to wait after the last model check before the next one:
    the minimum interval, doubled for each empty reply in a row."""
    fails = max(0, int(state.get("verify_failures") or 0))
    return min(VERIFY_MAX_INTERVAL_S, VERIFY_MIN_INTERVAL_S * (2 ** min(fails, 10)))


def model_check_unavailable(state: dict[str, Any]) -> bool:
    return int(state.get("verify_failures") or 0) >= VERIFY_UNAVAILABLE_AFTER


def summarize(findings: list[dict[str, Any]], *, examples: int = 3) -> dict[str, Any]:
    """Counts and a few examples per kind, for the card and the notice."""
    by_kind: dict[str, list[dict[str, Any]]] = {}
    for f in findings:
        by_kind.setdefault(str(f.get("kind")), []).append(f)
    groups = []
    for kind, items in sorted(by_kind.items(), key=lambda kv: (-len(kv[1]), kv[0])):
        groups.append({
            "kind": kind,
            "label": KIND_LABELS.get(kind, kind.replace("_", " ")),
            "count": len(items),
            "examples": [
                {"page": f.get("page"), "target": f.get("target"),
                 "suggestion": f.get("suggestion") or ""}
                for f in items[:examples]
            ],
        })
    pages = sorted({str(f.get("page")) for f in findings})
    text = "; ".join(f"{g['count']} {g['label']}" for g in groups)
    return {"total": len(findings), "pages": len(pages), "groups": groups, "text": text}


def curate_brief(findings: list[dict[str, Any]]) -> str:
    """The issue list a targeted curate works from."""
    lines = []
    for f in findings:
        sug = f" (likely meant: {f['suggestion']})" if f.get("suggestion") else ""
        lines.append(
            f"- wiki/{f.get('page')} line {f.get('line')}: {f.get('kind')} "
            f"`{f.get('target')}`: {f.get('reason')}{sug}"
        )
    return "\n".join(lines)


# the model check -----------------------------------------------------


def verify_candidates(report: dict[str, Any], state: dict[str, Any]) -> list[dict[str, Any]]:
    """Low-confidence findings with no verdict yet, at most
    VERIFY_MAX_FINDINGS."""
    out = []
    for f in report.get("findings") or []:
        if not f.get("ambiguous") or f.get("kind") in UNFIXABLE:
            continue
        if _verdict(state, str(f.get("id"))):
            continue
        out.append(f)
        if len(out) >= VERIFY_MAX_FINDINGS:
            break
    return out


def _context(workspace: Path, page: str, line: int) -> str:
    try:
        text = (Path(workspace) / "wiki" / page).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    lines = text.split("\n")
    lo, hi = max(0, line - 2), min(len(lines), line + 1)
    return "\n".join(lines[lo:hi])[:VERIFY_CONTEXT_CHARS]


def build_verify_prompt(workspace: Path, findings: list[dict[str, Any]], changed_pages: list[str]) -> str:
    """One bounded prompt: judge each uncertain finding, and point at
    malformed links on recently changed pages that the parser cannot see."""
    parts = [
        "You check a markdown wiki's links. A parser found the items below and could "
        "not settle them. For each, answer confirm (a real broken link or missing "
        "file that a person would want fixed) or dismiss (not a real link: example or "
        "template text, a deliberate placeholder, or a link that works another way).",
        "",
        "Then read the changed pages at the end, if any. List links a person meant to "
        "make that are malformed, so a parser does not see them, such as [[page] or "
        "[text](path with no closing parenthesis. Quote the exact text.",
        "",
        "Answer with JSON only: {\"verdicts\": [{\"id\": \"...\", \"verdict\": "
        "\"confirm\" or \"dismiss\", \"why\": \"a few words\"}], \"missed\": "
        "[{\"page\": \"...\", \"quote\": \"exact text\", \"why\": \"a few words\"}]}",
        "",
        "Findings:",
    ]
    for f in findings:
        parts.append(json.dumps({
            "id": f.get("id"), "kind": f.get("kind"), "page": f.get("page"),
            "target": f.get("target"), "reason": f.get("reason"),
            "context": _context(workspace, str(f.get("page")), int(f.get("line") or 1)),
        }, ensure_ascii=False))
    if not findings:
        parts.append("(none)")
    pages = [p for p in changed_pages if p.lower().endswith(".md")][:VERIFY_MAX_PAGES]
    if pages:
        parts += ["", "Changed pages:"]
        for rel in pages:
            try:
                body = (Path(workspace) / "wiki" / rel).read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            parts += [f"--- wiki/{rel}", body[:VERIFY_PAGE_CHARS]]
    return "\n".join(parts)


def parse_verify_reply(text: str) -> dict[str, Any]:
    """The model's JSON, tolerating a code fence or prose around it."""
    s = (text or "").strip()
    start, end = s.find("{"), s.rfind("}")
    empty: dict[str, Any] = {"verdicts": [], "missed": []}
    if start < 0 or end <= start:
        return empty
    try:
        data = json.loads(s[start:end + 1])
    except json.JSONDecodeError:
        return empty
    if not isinstance(data, dict):
        return empty
    verdicts = data.get("verdicts") if isinstance(data.get("verdicts"), list) else []
    missed = data.get("missed") if isinstance(data.get("missed"), list) else []
    return {"verdicts": [v for v in verdicts if isinstance(v, dict)],
            "missed": [m for m in missed if isinstance(m, dict)]}


_MALFORMED = [
    (re.compile(r"(?<!\[)\[\[([^\[\]|#\n]+)\](?!\])"), False),   # [[page]
    (re.compile(r"(?<!\[)\[([^\[\]|#\n]+)\]\](?!\])"), False),   # [page]]
    (re.compile(r"\]\(([^)\s]+)$"), True),                        # [text](path   (unclosed)
]


def _malformed_target(quote: str) -> str:
    """The page a malformed link meant to reach, or "" when the quote is
    not a malformed link a parser would miss."""
    for rx, is_path in _MALFORMED:
        m = rx.search(quote.strip())
        if m:
            t = m.group(1).strip()
            return t.rsplit("/", 1)[-1].removesuffix(".md") if is_path else t
    return ""


def _find_malformed(text: str, quote: str) -> tuple[int, str]:
    """Where the quote sits on the page as a malformed link, and the page
    it meant, or (-1, ""). A quote that is only part of a well-formed
    link, such as [[page] inside [[page]], does not count."""
    q = quote.strip()
    if not q:
        return -1, ""
    start = 0
    while True:
        pos = text.find(q, start)
        if pos < 0:
            return -1, ""
        window = text[max(0, pos - 1):pos + len(q) + 1]
        target = _malformed_target(window) or ""
        if target and _malformed_target(q) == target:
            return pos, target
        start = pos + 1


def apply_verify(
    index: WikiIndex,
    state: dict[str, Any],
    asked: list[dict[str, Any]],
    reply: dict[str, Any],
    *,
    now: float,
) -> dict[str, int]:
    """Record verdicts for the findings that were asked about. Keep a
    missed link only when its quoted text is really on the page and is a
    malformed link shape. The model can confirm or dismiss a finding; it
    cannot add one the page does not show."""
    asked_ids = {str(f.get("id")) for f in asked}
    n_conf = n_dis = 0
    for v in reply.get("verdicts") or []:
        fid = str(v.get("id") or "")
        verdict = str(v.get("verdict") or "").strip().lower()
        if fid not in asked_ids or verdict not in ("confirm", "dismiss"):
            continue
        state["verdicts"][fid] = {
            "verdict": "confirmed" if verdict == "confirm" else "dismissed",
            "why": str(v.get("why") or "")[:200], "at": now,
        }
        if verdict == "confirm":
            n_conf += 1
        else:
            n_dis += 1
    found = list(state.get("model_found") or [])
    known = {str(f.get("id")) for f in found}
    added = 0
    for m in (reply.get("missed") or [])[:10]:
        page = str(m.get("page") or "").strip().removeprefix("wiki/")
        quote = str(m.get("quote") or "")
        if not page or not quote or len(quote) > 200 or page not in index.pages:
            continue
        try:
            text = (index.wiki / page).read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        pos, target = _find_malformed(text, quote)
        if pos < 0:
            continue
        fid = finding_id("malformed_link", page, quote, 0)
        if fid in known:
            continue
        hits, _keys = index.resolve_page(target, index.pages[page])
        reason = ("malformed link to an existing page" if hits
                  else "malformed link to a page that does not exist")
        found.append({
            "kind": "malformed_link", "page": page, "target": quote,
            "line": text.count("\n", 0, pos) + 1, "confidence": "low",
            "reason": reason, "suggestion": f"[[{target}]]" if hits else "",
            "id": fid, "ambiguous": True, "source": "model",
        })
        state["verdicts"][fid] = {"verdict": "confirmed", "why": str(m.get("why") or "")[:200], "at": now}
        known.add(fid)
        added += 1
    state["model_found"] = found
    return {"confirmed": n_conf, "dismissed": n_dis, "missed": added}


def refresh_model_found(index: WikiIndex, state: dict[str, Any]) -> None:
    """Drop model-found links whose quote is no longer on the page."""
    keep = []
    for f in state.get("model_found") or []:
        page = str(f.get("page") or "")
        if page not in index.pages:
            continue
        try:
            text = (index.wiki / page).read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        if _find_malformed(text, str(f.get("target") or ""))[0] >= 0:
            keep.append(f)
    state["model_found"] = keep


def prune_state(state: dict[str, Any], report: dict[str, Any], *, now: float) -> None:
    """Forget verdicts and attempts for findings that are gone, so the
    state file stays the size of the open problems."""
    live = {str(f.get("id")) for f in report.get("findings") or []}
    live |= {str(f.get("id")) for f in state.get("model_found") or []}
    state["verdicts"] = {k: v for k, v in (state.get("verdicts") or {}).items() if k in live}
    state["attempted"] = {
        k: v for k, v in (state.get("attempted") or {}).items()
        if k in live and isinstance(v, (int, float)) and now - v < RETRY_AFTER_S
    }


def status_slice(report: dict[str, Any], state: dict[str, Any]) -> dict[str, Any]:
    """Compact status for /api/core-skills/status and the Settings panel."""
    if not report:
        return {"state": "unchecked", "findings": 0}
    findings = open_findings(report, state)
    counts = count_findings(findings)
    return {
        "state": "issues" if findings else "healthy",
        "checked_at": report.get("checked_at"),
        "pages": report.get("pages"),
        "findings": counts["total"],
        "certain": sum(1 for f in findings if f.get("verdict") == "certain"),
        "confirmed": sum(1 for f in findings if f.get("verdict") == "confirmed"),
        "to_confirm": sum(1 for f in findings if f.get("verdict") == "unchecked"),
        "by_kind": counts["by_kind"],
        "pending_approval": bool(state.get("pending")),
        "last_fix_at": state.get("last_fix_at") or None,
        "model_check": "unavailable" if model_check_unavailable(state) else "ok",
    }
