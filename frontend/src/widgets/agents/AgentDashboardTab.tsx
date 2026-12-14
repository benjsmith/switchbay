import { loadProviders } from "../../lib/daemonReads";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { prettyJson, ReasoningRow } from "../../rail/Rail";
import SkillsPanel from "./SkillsPanel";
import DesksPanel from "./DesksPanel";
import AgentSpace, {
  CHIEF_ID,
  isOrchestrationRun,
  type BlackboardRow,
  type OrchHandoff,
  type PlanNodeView,
  type SpaceRun,
} from "./AgentSpace";

/**
 * Agent Dashboard — live monitoring of running agents in the
 * active workspace. An expander at the top lists running counts
 * per workspace; clicking a row switches to that workspace and
 * opens its dashboard. Polls `/api/runs/active` every couple of
 * seconds; the registry is in process memory on the daemon so
 * the read is cheap.
 *
 * Each running row is expandable — click the row, the activity
 * strip, or the caret to inline a live per-step transcript. A
 * solo live run auto-expands. Finished DAGs stay pageable in
 * Agent Space; there is no separate "recently finished" list.
 * Reasoning events render as collapsible 💭 blocks (same
 * pattern as the rail).
 */

const RUNS_POLL_MS = 2000;
/** How long a completed run stays inspectable after leaving /active. */
const RECENT_FINISHED_TTL_S = 60 * 60;
const RECENT_FINISHED_MAX = 80;
const LIVE_RUN_STATUSES = new Set([
  "running", "planning", "merging", "verifying", "expanding", "synthesizing",
  "waiting_limits",
]);

type Tool = {
  name: string;
  description: string;
  input_schema: Record<string, unknown>;
};

type Rule = {
  id: string;
  trigger: string;
  action: string;
};

type PaletteRow = {
  name: string;
  aliases: string[];
  description: string;
  source: string;
  kind: string;
  scope?: string;
  default_tools: string[];
  tools: string[];
  overridden: boolean;
  tokens: number;
  clipped: string[];
  fits: boolean;
};

type PaletteCatalogItem = { name: string; description: string };

type PalettesPayload = {
  rung: { id: string; label: string; prompt_budget: number };
  commands: PaletteRow[];
  catalog: PaletteCatalogItem[];
};

type Provider = {
  id: string;
  label: string;
  category: string;
  default_model: string;
  chosen_model?: string | null;
  has_key?: boolean;
  models_fresh?: boolean;
};

type Run = {
  run_id: string;
  provider: string;
  model: string;
  input_excerpt: string;
  started_at: number;
  last_chunk_at: number;
  tool_count: number;
  status: string;
  /** Human-readable description of what the run is doing right
   *  now — trailing edge of the latest assistant text, or a
   *  "⚙ ToolName(...)" snapshot when a tool's mid-execution.
   *  Stays visible while long-running subprocesses (claude_code's
   *  Bash, viewer.sh build, etc.) are running so the dashboard
   *  doesn't look stalled. */
  activity?: string;
  current_tool?: string;
  /** Absolute path + folder name of the workspace this run belongs
   *  to. The dashboard filters to the focused workspace; other desks
   *  appear only in the running-counts expander. */
  workspace?: string;
  workspace_name?: string;
  /** Thread that owns this run (rail thread id, or the pty thread for
   *  shell runs). Lets the workspace pill jump straight to the run's
   *  thread in its own workspace. */
  thread_id?: string | null;
  /** Set after the user clicks "background" — pure UX hint that
   *  this run is acknowledged-long-running. Asyncio task continues
   *  regardless. */
  is_background?: boolean;
  /** For fan-out workers: id of the parent run that planned + spawned
   *  them. Used by the dashboard to collapse the worker rows under
   *  the parent so 10 concurrent workers don't dominate the list. */
  parent_run_id?: string | null;
  /** Optional 1-based index within the parent's worker set, lifted
   *  out of the worker's `run-XXX-w<N>` id when present. Used to
   *  sort + display "w1 / w2 / …" under the parent. */
  worker_index?: number | null;
  /** Set on a fan-out parent record so the dashboard can render the
   *  "fan-out · N=4 · 3 of 4 running" badge even before child rows
   *  arrive. Absent on regular single-agent runs. */
  fanout_n?: number | null;
  desk_live_cap?: number | null;
  desk_chief_counted?: boolean | null;
  workers_total?: number | null;
  workers_running?: number | null;
  /** Set in fanout.py's finally block — flips workers from "running"
   *  to "done" so the lingered row reads as completed. */
  finished_at?: number | null;
  orchestration_id?: string | null;
  orchestration_strategy?: string | null;
  node_id?: string | null;
  node_kind?: string | null;
  node_role?: string | null;
  independence?: string | null;
  decision_reason?: string | null;
  arm_reason?: string | null;
  org_summary?: string | null;
  expansions?: number | null;
  continuations?: number | null;
  expansion_reason?: string | null;
  verification_conflicts?: number | null;
  verifier_confidence?: number | null;
  unsupported_rejected?: number | null;
  preference?: number | null;
  tokens?: number | null;
  tokens_in?: number | null;
  tokens_out?: number | null;
  io_mode?: "read" | "write" | "idle" | string | null;
  plan_nodes?: PlanNodeView[] | null;
  orchestration_messages?: OrchHandoff[] | null;
  blackboard_n?: number | null;
  candidate_findings_n?: number | null;
  unique_sources?: number | null;
  blackboard_rows?: BlackboardRow[] | null;
  objective?: string | null;
  orchestration_stage?: string | null;
  step?: string | null;
};

function workspaceKey(p?: string | null): string {
  return (p || "").replace(/\/+$/, "");
}

function sameWorkspace(a?: string | null, b?: string | null): boolean {
  const ka = workspaceKey(a);
  const kb = workspaceKey(b);
  return ka.length > 0 && ka === kb;
}

function basename(p: string): string {
  return p.split("/").filter(Boolean).pop() ?? p;
}

function readWorkspaceSnapshot(): { workspace: string; paths: string[] } {
  try {
    const raw = window.localStorage.getItem("sy.workspaces.snapshot");
    if (!raw) return { workspace: "", paths: [] };
    const parsed = JSON.parse(raw) as {
      workspace?: string;
      workspaces?: { paths?: unknown };
    };
    const paths = Array.isArray(parsed.workspaces?.paths)
      ? parsed.workspaces.paths.filter((p): p is string => typeof p === "string")
      : [];
    return {
      workspace: typeof parsed.workspace === "string" ? parsed.workspace : "",
      paths,
    };
  } catch {
    return { workspace: "", paths: [] };
  }
}

function readFocusedWorkspace(): string {
  return readWorkspaceSnapshot().workspace;
}

function runInFocusedWorkspace(r: { workspace?: string }, focused: string): boolean {
  if (!focused) return true;
  if (!r.workspace) return true;
  return sameWorkspace(r.workspace, focused);
}

function isLiveRun(r: Run): boolean {
  // Missing/idle/quiet must NOT count as live — otherwise the Agents
  // list pulses "running" dots while the desk is Idle.
  if (!r.status) return false;
  return LIVE_RUN_STATUSES.has(r.status);
}

function isCancelledRun(r: { status?: string }): boolean {
  const s = (r.status || "").toLowerCase();
  return s === "cancelled" || s === "canceled";
}

/** Solo top-level live agent run → auto-expand for inspectability. */
function soloAutoExpandId(runs: Run[]): string | null {
  const tops = runs.filter(
    (r) => isLiveRun(r) && r.provider !== "pty" && !r.parent_run_id,
  );
  return tops.length === 1 ? tops[0]!.run_id : null;
}

export default function AgentDashboardTab() {
  const [runs, setRuns] = useState<Run[] | null>(null);
  const [recentFinished, setRecentFinished] = useState<Run[]>([]);
  const prevRunsRef = useRef<Map<string, Run>>(new Map());
  const [focusedWs, setFocusedWs] = useState<string>(readFocusedWorkspace);
  const [tools, setTools] = useState<Tool[] | null>(null);
  const [rules, setRules] = useState<Rule[] | null>(null);
  const [palettes, setPalettes] = useState<PalettesPayload | null>(null);
  const [providers, setProviders] = useState<Provider[] | null>(null);
  const [modelTick, setModelTick] = useState(0);
  const [error, setError] = useState<string | null>(null);

  // Running-runs poll loop. We keep this separate from the static
  // panels' reloadAll so it ticks fast (every 2s) without re-fetching
  // the slower-moving panels. Errors are non-fatal — a transient 500
  // shouldn't blank the panel.
  useEffect(() => {
    let cancelled = false;
    const tick = async () => {
      try {
        const r = await fetch("/api/runs/active");
        if (!r.ok) return;
        const body = (await r.json()) as { runs: Run[] };
        if (!cancelled) {
          const list = body.runs ?? [];
          // Detect runs that left the active registry → "Recently finished".
          const nextMap = new Map(list.map((x) => [x.run_id, x]));
          const departed: Run[] = [];
          for (const [id, prev] of prevRunsRef.current) {
            if (!nextMap.has(id) && prev.provider !== "pty") {
              if (isCancelledRun(prev)) continue;
              departed.push({
                ...prev,
                status: "done",
                finished_at: Date.now() / 1000,
              });
            }
          }
          prevRunsRef.current = nextMap;
          if (departed.length > 0) {
            setRecentFinished((cur) => {
              const now = Date.now() / 1000;
              const merged = [
                ...departed,
                ...cur.filter((c) => !departed.some((d) => d.run_id === c.run_id)),
              ];
              return merged
                .filter((c) => now - (c.finished_at ?? c.last_chunk_at) < RECENT_FINISHED_TTL_S)
                .slice(0, RECENT_FINISHED_MAX);
            });
          } else {
            // Age out stale entries even when nothing departed.
            setRecentFinished((cur) => {
              const now = Date.now() / 1000;
              const next = cur.filter(
                (c) => now - (c.finished_at ?? c.last_chunk_at) < RECENT_FINISHED_TTL_S,
              );
              return next.length === cur.length ? cur : next;
            });
          }
          setRuns(list);
          // Cheap to re-read each tick; keeps the "other workspace"
          // flag correct right after a switch without extra wiring.
          setFocusedWs(readFocusedWorkspace());
        }
      } catch { /* swallow — try again next tick */ }
    };
    void tick();
    const id = window.setInterval(() => { void tick(); }, RUNS_POLL_MS);
    let soon: number | undefined;
    const onActivity = () => {
      if (soon !== undefined) return;
      soon = window.setTimeout(() => {
        soon = undefined;
        void tick();
      }, 150);
    };
    window.addEventListener("sy:agent-activity", onActivity);
    window.addEventListener("sy:orch-handoff", onActivity);
    return () => {
      cancelled = true;
      window.clearInterval(id);
      if (soon !== undefined) window.clearTimeout(soon);
      window.removeEventListener("sy:agent-activity", onActivity);
      window.removeEventListener("sy:orch-handoff", onActivity);
    };
  }, []);

  const reloadAll = useCallback(async () => {
    setError(null);
    try {
      const [t, r, pal, p] = await Promise.all([
        fetch("/api/tools").then((r) => r.json()),
        fetch("/api/agent_rules").then((r) => r.json()),
        fetch("/api/command_palettes").then((r) => r.json()),
        loadProviders<{ providers?: Provider[] }>(),
      ]);
      setTools(t.tools as Tool[]);
      setRules(r.rules as Rule[]);
      setPalettes(Array.isArray(pal?.commands) ? pal as PalettesPayload : null);
      setProviders(Array.isArray(p.providers) ? (p.providers as Provider[]) : []);
      setModelTick((n) => n + 1);
    } catch (e) { setError((e as Error).message); }
  }, []);

  useEffect(() => { void reloadAll(); }, [reloadAll]);

  const onCancelRun = useCallback(async (runId: string) => {
    if (!window.confirm(`Cancel run ${runId}?`)) return;
    await fetch(`/api/runs/${encodeURIComponent(runId)}/cancel`, {
      method: "POST",
    });
    // The poll loop will pick up the deregistration on its own.
  }, []);

  const onBackgroundRun = useCallback(async (runId: string) => {
    await fetch(`/api/runs/${encodeURIComponent(runId)}/background`, {
      method: "POST",
    });
    // Poll will pick up the is_background=true flag.
  }, []);

  // Rail's `↗` jump button asks us to auto-expand a specific run.
  // Held in state so RunRow can read it and decide whether to
  // start expanded; cleared after one consumption so a manual
  // collapse afterwards isn't undone on the next poll tick.
  const [pendingExpand, setPendingExpand] = useState<string | null>(null);
  const [spaceSel, setSpaceSel] = useState<string>(CHIEF_ID);
  const [spaceRootId, setSpaceRootId] = useState("");
  const latestLiveSpaceRef = useRef("");
  const [deskOrg, setDeskOrg] = useState<{
    org: {
      orchestration_id?: string;
      strategy?: string;
      objective?: string;
      decision_reason?: string | null;
      nodes?: PlanNodeView[];
      blackboard_n?: number;
      candidate_findings_n?: number;
      unique_sources?: number;
      blackboard_rows?: BlackboardRow[];
      updated_at?: number;
    } | null;
    workspace?: string;
    workspace_name?: string;
  } | null>(null);

  useEffect(() => {
    let cancelled = false;
    const tick = async () => {
      try {
        const q = focusedWs ? `?workspace=${encodeURIComponent(focusedWs)}` : "";
        const r = await fetch(`/api/orchestration/org${q}`);
        if (!r.ok || cancelled) return;
        const body = await r.json() as typeof deskOrg;
        if (!cancelled) setDeskOrg(body);
      } catch { /* older daemon */ }
    };
    void tick();
    const id = window.setInterval(() => { void tick(); }, 8000);
    return () => { cancelled = true; window.clearInterval(id); };
  }, [focusedWs]);

  const focusedRuns = useMemo(
    () => (runs ?? []).filter((r) => runInFocusedWorkspace(r, focusedWs)),
    [runs, focusedWs],
  );
  const focusedRecent = useMemo(
    () => recentFinished.filter((r) => runInFocusedWorkspace(r, focusedWs)),
    [recentFinished, focusedWs],
  );

  const runSpaces = useMemo(() => {
    // Keep each root DAG independent. Active and recently-finished rows share
    // a pool solely so children remain attached while they retire at slightly
    // different poll ticks; groupRuns never mixes children across roots.
    const seen = new Set<string>();
    const pool: Run[] = [];
    for (const r of [...focusedRuns, ...focusedRecent]) {
      if (seen.has(r.run_id)) continue;
      seen.add(r.run_id);
      pool.push(r);
    }
    if (pool.length === 0) return [];
    const groups = groupRuns(pool);
    const orch = groups.filter(
      (g) => isOrchestrationRun(g.parent, g.workers.length)
        && g.parent.provider !== "pty"
        && !isCancelledRun(g.parent),
    );
    return orch
      .map((g) => {
        const live = isLiveRun(g.parent) || g.workers.some(isLiveRun);
        return {
          id: g.parent.run_id,
          chief: g.parent as SpaceRun,
          workers: g.workers as SpaceRun[],
          idle: false,
          recent: !live,
          live,
        };
      })
      .sort((a, b) => Number(b.live) - Number(a.live)
        || (b.chief.started_at ?? 0) - (a.chief.started_at ?? 0));
  }, [focusedRuns, focusedRecent]);

  const standing = useMemo(() => {
    const org = deskOrg?.org;
    if (!org?.nodes?.length) return null;
    const chief: SpaceRun = {
      run_id: org.orchestration_id || "desk",
      provider: "auto",
      status: "idle",
      started_at: org.updated_at,
      last_chunk_at: org.updated_at,
      tool_count: 0,
      input_excerpt: org.objective || "standing desk",
      objective: org.objective,
      orchestration_strategy: org.strategy,
      decision_reason: org.decision_reason || "Last effective desk roster",
      plan_nodes: org.nodes.map((n) => ({ ...n, status: "idle" })),
      blackboard_n: org.blackboard_n,
      candidate_findings_n: org.candidate_findings_n,
      unique_sources: org.unique_sources,
      blackboard_rows: org.blackboard_rows,
      workspace: deskOrg?.workspace,
      workspace_name: deskOrg?.workspace_name,
    };
    return {
      id: chief.run_id,
      chief,
      workers: [] as SpaceRun[],
      idle: true,
      recent: false,
      live: false,
    };
  }, [deskOrg]);

  const spaces = useMemo(() => {
    const out = [...runSpaces];
    if (standing && !out.some((s) => s.id === standing.id)) out.push(standing);
    return out;
  }, [runSpaces, standing]);

  const latestLiveSpace = spaces.find((s) => s.live)?.id ?? "";
  useEffect(() => {
    if (latestLiveSpace && latestLiveSpace !== latestLiveSpaceRef.current) {
      latestLiveSpaceRef.current = latestLiveSpace;
      setSpaceRootId(latestLiveSpace);
      return;
    }
    setSpaceRootId((cur) => (
      cur && spaces.some((s) => s.id === cur) ? cur : (spaces[0]?.id ?? "")
    ));
  }, [latestLiveSpace, spaces]);

  const spaceIndex = Math.max(0, spaces.findIndex((s) => s.id === spaceRootId));
  const space = spaces[spaceIndex] ?? null;
  const selectSpaceAt = useCallback((index: number) => {
    if (spaces.length === 0) return;
    const wrapped = (index + spaces.length) % spaces.length;
    setSpaceRootId(spaces[wrapped]!.id);
    setSpaceSel(CHIEF_ID);
  }, [spaces]);

  useEffect(() => {
    setSpaceSel(CHIEF_ID);
  }, [space?.chief.run_id]);
  useEffect(() => {
    const onExpand = (ev: Event) => {
      const detail = (ev as CustomEvent<{ run_id: string }>).detail;
      if (detail?.run_id) setPendingExpand(detail.run_id);
    };
    window.addEventListener("sy:expand-run", onExpand);
    return () => window.removeEventListener("sy:expand-run", onExpand);
  }, []);

  const onDeleteRule = useCallback(async (id: string) => {
    if (!window.confirm("Delete this rule?")) return;
    // No dedicated DELETE endpoint today — use the existing tool-call
    // path which the rail uses for everything else. POST /api/tool with
    // name=delete_rule wouldn't work (tools are MCP-bridged, not HTTP);
    // instead, hit the agent_rules module via a small POST endpoint.
    // For MVP: re-derive the list from the action since we already
    // have the underlying file API via `register_rule` etc. Until that
    // route lands, surface the path so the user can delete by hand.
    await fetch(`/api/agent_rules?id=${encodeURIComponent(id)}`, {
      method: "DELETE",
    });
    await reloadAll();
  }, [reloadAll]);

  return (
    <div className="sy-agents">
      <WorkspaceRunsNav runs={runs} focusedWs={focusedWs} />
      <div className="sy-agents-header">
        <h2>Agent Dashboard</h2>
        <button
          type="button"
          className="sy-vega-toolbar-btn"
          onClick={() => window.dispatchEvent(new CustomEvent("sy:open-settings"))}
          title="Live worker cap (chief counted) is in Settings → Auto orchestration"
        >
          Live cap
        </button>
        <button
          type="button"
          className="sy-vega-toolbar-btn"
          onClick={() => void reloadAll()}
          title="Refresh all panels"
        >
          Refresh
        </button>
      </div>
      {error && (
        <div className="sy-vega-banner sy-vega-banner--err">{error}</div>
      )}

      {space && (
        <div className="sy-agent-space-root">
          {spaces.length > 1 && (
            <nav className="sy-agent-space-nav" aria-label="Agent DAG roots">
              <button
                type="button"
                className="sy-agents-row-btn"
                onClick={() => selectSpaceAt(spaceIndex - 1)}
                aria-label="Previous agent DAG"
              >←</button>
              <select
                value={space.id}
                onChange={(e) => setSpaceRootId(e.target.value)}
                aria-label="Choose agent DAG"
              >
                {spaces.map((s, i) => (
                  <option key={s.id} value={s.id}>
                    {i + 1}/{spaces.length} · {s.live ? "live" : s.recent ? "recent" : "standing"} · {s.id}
                  </option>
                ))}
              </select>
              <button
                type="button"
                className="sy-agents-row-btn"
                onClick={() => selectSpaceAt(spaceIndex + 1)}
                aria-label="Next agent DAG"
              >→</button>
            </nav>
          )}
          <AgentSpace
            key={space.id}
            chief={space.chief}
            workers={space.workers}
            selectedId={spaceSel}
            idle={space.idle}
            recent={space.recent}
            onSelect={(id, runId) => {
              setSpaceSel(id);
              if (runId && id !== CHIEF_ID) setPendingExpand(runId);
            }}
          />
          <ModelAccessPanel refreshTick={modelTick} />
        </div>
      )}
      {!space && (
        <div className="sy-agent-space-root">
          <ModelAccessPanel refreshTick={modelTick} />
        </div>
      )}

      <Section
        title="Running"
        // Dormant shells (status "idle" — a pty at its prompt / a TUI
        // waiting for input) stay listed but don't count as running.
        count={focusedRuns.filter((r) => isLiveRun(r)).length}
        primary
        subtitle="this workspace · live · refreshes every 2s · click activity or ▸ for transcript"
      >
        {runs === null ? <Loading /> : focusedRuns.filter((r) => !isCancelledRun(r)).length === 0 ? (
          <Empty>
            No active runs in this workspace. Type something in the rail
            to kick one off, or open another desk from the list above.
          </Empty>
        ) : (
          <ul className="sy-agents-list">
            {groupRuns(focusedRuns.filter((r) => !isCancelledRun(r))).map((g) => (
              <RunGroup
                key={g.parent.run_id}
                parent={g.parent}
                workers={g.workers}
                onCancel={onCancelRun}
                onBackground={onBackgroundRun}
                forceOpenId={pendingExpand}
                onForceOpenAck={() => setPendingExpand(null)}
                autoExpandId={soloAutoExpandId(focusedRuns.filter((r) => !isCancelledRun(r)))}
                focusedWs={focusedWs}
                onInspect={(run) => {
                  setSpaceRootId(run.parent_run_id || run.run_id);
                  if (!run.parent_run_id) setSpaceSel(CHIEF_ID);
                  else setSpaceSel(run.node_id || run.run_id);
                }}
              />
            ))}
          </ul>
        )}
      </Section>

      <Section
        title="Desks"
        count={undefined}
        subtitle="standing · quiet or working · start / edit / dismiss / schedule"
      >
        <DesksPanel focusedWs={focusedWs} />
      </Section>

      <Section title="Tools" count={tools?.length}>
        {tools === null ? <Loading /> : tools.length === 0 ? (
          <Empty>No tools registered.</Empty>
        ) : (
          <ul className="sy-agents-list">
            {tools.map((t) => (
              <li key={t.name} className="sy-agents-row">
                <code className="sy-agents-name">{t.name}</code>
                <span className="sy-agents-desc">{t.description}</span>
              </li>
            ))}
          </ul>
        )}
      </Section>

      <Section title="Rules" count={rules?.length}>
        {rules === null ? <Loading /> : rules.length === 0 ? (
          <Empty>
            No rules saved yet. Type <code>when I say X, do Y</code> in the
            rail or use <code>/rule "X" /view Y</code> to add one.
          </Empty>
        ) : (
          <ul className="sy-agents-list">
            {rules.map((r) => (
              <li key={r.id} className="sy-agents-row">
                <span className="sy-agents-rule">
                  <em>“{r.trigger}”</em>
                  <span className="sy-agents-arrow">→</span>
                  <code>{r.action}</code>
                </span>
                <button
                  type="button"
                  className="sy-agents-row-btn"
                  onClick={() => void onDeleteRule(r.id)}
                  title="Delete this rule"
                >
                  ×
                </button>
              </li>
            ))}
          </ul>
        )}
      </Section>

      <Section
        title="Command palettes"
        count={palettes?.commands.length}
        subtitle={
          palettes
            ? `${palettes.rung.label} · ${palettes.rung.prompt_budget} tok budget`
            : "local model desks"
        }
      >
        {palettes === null ? <Loading /> : palettes.commands.length === 0 ? (
          <Empty>
            No command palettes yet. Shipped slashes like <code>/curate</code>{" "}
            and <code>/create-deck</code> get a tight tool desk automatically.
          </Empty>
        ) : (
          <PaletteList
            payload={palettes}
            onChange={(next) => setPalettes(next)}
          />
        )}
      </Section>

      <Section title="Providers" count={providers?.length}>
        {providers === null ? <Loading /> : providers.length === 0 ? (
          <Empty>No providers configured.</Empty>
        ) : (
          <ul className="sy-agents-list">
            {providers.map((p) => (
              <li key={p.id} className="sy-agents-row">
                <span className="sy-agents-provider">
                  <strong>{p.label}</strong>
                  <span className="sy-agents-cat">{p.category}</span>
                </span>
                <span className="sy-agents-meta">
                  model: <code>{p.chosen_model || p.default_model}</code>
                </span>
                <span
                  className={
                    "sy-agents-status " +
                    (p.has_key ? "sy-agents-status--ok" : "sy-agents-status--off")
                  }
                  title={p.has_key ? "Authenticated" : "No key / not authenticated"}
                >
                  {p.has_key ? "ready" : "not configured"}
                </span>
              </li>
            ))}
          </ul>
        )}
      </Section>

      <Section title="Skills" subtitle="author + iterate your own">
        <SkillsPanel />
      </Section>
    </div>
  );
}


function toolGroup(name: string): string {
  if (
    name.startsWith("ce_") ||
    name.startsWith("wiki") ||
    name.startsWith("propose_") ||
    name === "search_wiki" ||
    name === "read_wiki_page" ||
    name === "list_wiki_pages" ||
    name === "find_wiki_pages"
  ) {
    return "Wiki / CE";
  }
  if (
    name.includes("slide") ||
    name.includes("analysis") ||
    name.startsWith("sketch")
  ) {
    return "Deck / sketch";
  }
  if (name.startsWith("plot") || name === "save_plot") return "Plot";
  if (
    name.startsWith("sheet") ||
    name.startsWith("table") ||
    name.includes("duckdb")
  ) {
    return "Sheet / table";
  }
  return "Other";
}


function PaletteList({
  payload,
  onChange,
}: {
  payload: PalettesPayload;
  onChange: (next: PalettesPayload) => void;
}) {
  const [open, setOpen] = useState<string | null>(null);

  const apply = useCallback(async (res: Response) => {
    if (!res.ok) return;
    const body = (await res.json()) as PalettesPayload;
    onChange(body);
  }, [onChange]);

  const save = useCallback(async (name: string, tools: string[]) => {
    const res = await fetch("/api/command_palettes", {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ command: name, tools }),
    });
    await apply(res);
  }, [apply]);

  const reset = useCallback(async (name: string) => {
    const res = await fetch(
      `/api/command_palettes?command=${encodeURIComponent(name)}`,
      { method: "DELETE" },
    );
    await apply(res);
  }, [apply]);

  return (
    <ul className="sy-agents-list">
      {payload.commands.map((row) => (
        <PaletteEditor
          key={row.name}
          row={row}
          catalog={payload.catalog}
          open={open === row.name}
          onToggle={() => setOpen((cur) => (cur === row.name ? null : row.name))}
          onSave={save}
          onReset={reset}
        />
      ))}
    </ul>
  );
}


function PaletteEditor({
  row,
  catalog,
  open,
  onToggle,
  onSave,
  onReset,
}: {
  row: PaletteRow;
  catalog: PaletteCatalogItem[];
  open: boolean;
  onToggle: () => void;
  onSave: (name: string, tools: string[]) => Promise<void>;
  onReset: (name: string) => Promise<void>;
}) {
  const [draft, setDraft] = useState<string[]>(row.tools);
  const [pick, setPick] = useState("");
  useEffect(() => { setDraft(row.tools); }, [row.tools]);

  const available = catalog.filter((t) => !draft.includes(t.name));
  const groups = new Map<string, PaletteCatalogItem[]>();
  for (const t of available) {
    const g = toolGroup(t.name);
    const list = groups.get(g) ?? [];
    list.push(t);
    groups.set(g, list);
  }
  const dirty =
    draft.length !== row.tools.length ||
    draft.some((n, i) => n !== row.tools[i]);

  return (
    <li className={"sy-agents-palette" + (open ? " sy-agents-palette--open" : "")}>
      <div className="sy-agents-row sy-agents-palette-head">
        <button
          type="button"
          className="sy-agents-palette-toggle"
          onClick={onToggle}
          aria-expanded={open}
        >
          <code className="sy-agents-name">/{row.name}</code>
          {row.aliases.length > 0 && (
            <span className="sy-agents-cat">
              {row.aliases.map((a) => `/${a}`).join(" ")}
            </span>
          )}
          <span className="sy-agents-desc">{row.description}</span>
        </button>
        <span className="sy-agents-meta">
          {row.tools.length} tools · ~{row.tokens} tok
          {row.overridden ? " · override" : ` · ${row.source}`}
          {row.clipped.length > 0 ? ` · clipped ${row.clipped.length}` : ""}
        </span>
      </div>
      {open && (
        <div className="sy-agents-palette-edit">
          <div className="sy-agents-chips">
            {draft.map((name) => (
              <span key={name} className="sy-agents-chip">
                {name}
                <button
                  type="button"
                  className="sy-agents-chip-x"
                  onClick={() => setDraft((cur) => cur.filter((n) => n !== name))}
                  title={`Remove ${name}`}
                >
                  ×
                </button>
              </span>
            ))}
            {draft.length === 0 && (
              <span className="sy-agents-desc">No tools — run will use the default chat desk.</span>
            )}
          </div>
          <div className="sy-agents-palette-add">
            <select
              value={pick}
              onChange={(e) => setPick(e.target.value)}
              aria-label={`Add a tool to /${row.name}`}
            >
              <option value="">Add a tool…</option>
              {[...groups.entries()].map(([group, items]) => (
                <optgroup key={group} label={group}>
                  {items.map((t) => (
                    <option key={t.name} value={t.name} title={t.description}>
                      {t.name}
                    </option>
                  ))}
                </optgroup>
              ))}
            </select>
            <button
              type="button"
              className="sy-vega-toolbar-btn"
              disabled={!pick}
              onClick={() => {
                if (!pick) return;
                setDraft((cur) => (cur.includes(pick) ? cur : [...cur, pick]));
                setPick("");
              }}
            >
              Add
            </button>
            <button
              type="button"
              className="sy-vega-toolbar-btn"
              disabled={!dirty}
              onClick={() => void onSave(row.name, draft)}
            >
              Save
            </button>
            {row.overridden && (
              <button
                type="button"
                className="sy-vega-toolbar-btn"
                onClick={() => void onReset(row.name)}
              >
                Reset
              </button>
            )}
          </div>
        </div>
      )}
    </li>
  );
}


type OrchModelRow = {
  key: string;
  provider: string;
  provider_label: string;
  model: string;
  category: string;
  local: boolean;
  allowed: boolean;
  strength: number;
};

function WorkspaceRunsNav({
  runs, focusedWs,
}: {
  runs: Run[] | null;
  focusedWs: string;
}) {
  const [open, setOpen] = useState(false);
  const snap = readWorkspaceSnapshot();
  const rows = useMemo(() => {
    const map = new Map<string, { path: string; name: string; n: number }>();
    for (const p of snap.paths) {
      const k = workspaceKey(p);
      if (!k) continue;
      map.set(k, { path: p, name: basename(p), n: 0 });
    }
    for (const r of runs ?? []) {
      if (!isLiveRun(r)) continue;
      const path = r.workspace || focusedWs || "";
      const k = workspaceKey(path);
      if (!k) continue;
      const cur = map.get(k) ?? { path, name: r.workspace_name || basename(path), n: 0 };
      cur.n += 1;
      if (r.workspace_name) cur.name = r.workspace_name;
      map.set(k, cur);
    }
    if (focusedWs) {
      const k = workspaceKey(focusedWs);
      if (k && !map.has(k)) {
        map.set(k, { path: focusedWs, name: basename(focusedWs), n: 0 });
      }
    }
    return [...map.values()].sort((a, b) =>
      b.n - a.n || a.name.localeCompare(b.name),
    );
  }, [runs, focusedWs, snap.paths]);
  const total = rows.reduce((n, r) => n + r.n, 0);

  const openWorkspace = (path: string) => {
    window.dispatchEvent(new CustomEvent("sy:jump-workspace-run", {
      detail: { workspace: path, openAgents: true },
    }));
  };

  return (
    <div className="sy-agents-ws">
      <button
        type="button"
        className="sy-agents-ws-toggle"
        aria-expanded={open}
        onClick={() => setOpen((v) => !v)}
      >
        {open ? "▾" : "▸"} Workspaces
        <span className="sy-agents-ws-total">{total} running</span>
      </button>
      {open && (
        <ul className="sy-agents-ws-list">
          {rows.length === 0 && (
            <li className="sy-agents-ws-empty">No registered workspaces.</li>
          )}
          {rows.map((row) => {
            const here = sameWorkspace(row.path, focusedWs);
            return (
              <li key={row.path}>
                <button
                  type="button"
                  className={"sy-agents-ws-row" + (here ? " sy-agents-ws-row--here" : "")}
                  onClick={() => openWorkspace(row.path)}
                  title={here
                    ? "This workspace's dashboard"
                    : `Switch to ${row.name} and open its Agents dashboard`}
                >
                  <span className="sy-agents-ws-name">
                    {row.name}
                    {here ? " · this" : ""}
                  </span>
                  <span className="sy-agents-ws-n">{row.n}</span>
                </button>
              </li>
            );
          })}
        </ul>
      )}
    </div>
  );
}


function groupRank(pid: string, rows: OrchModelRow[]): number {
  if (pid === "github_copilot") return 0;
  const cat = rows[0]?.category || "";
  if (cat === "subscription") return 1;
  if (rows[0]?.local) return 3;
  return 2;
}

function ModelAccessPanel({ refreshTick = 0 }: { refreshTick?: number }) {
  const [rows, setRows] = useState<OrchModelRow[] | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [hint, setHint] = useState<string | null>(null);
  const [open, setOpen] = useState<Record<string, boolean>>({});

  const load = useCallback(async () => {
    try {
      const r = await fetch("/api/orchestration/models");
      if (r.ok) {
        const body = await r.json() as { models?: OrchModelRow[] };
        setRows(Array.isArray(body.models) ? body.models : []);
        setHint(null);
        return;
      }
      if (r.status === 404) {
        setHint(
          "This UI needs a current daemon. Run make refresh BUILD=1 "
          + "(restart alone does not rebuild the dashboard).",
        );
      } else {
        setHint("Could not load chief-of-staff models.");
      }
      setRows([]);
    } catch {
      setRows([]);
      setHint(
        "Could not reach the daemon. Run make refresh BUILD=1.",
      );
    }
  }, []);

  useEffect(() => { void load(); }, [load, refreshTick]);

  const deselectProvider = useCallback(async (pid: string) => {
    setBusy(pid);
    setRows((cur) => {
      const list = cur ?? [];
      const othersOn = list.filter((r) => r.provider !== pid && r.allowed);
      const keep = othersOn.length === 0
        ? list.find((r) => r.provider === pid && r.allowed)
        : undefined;
      return list.map((row) => (
        row.provider !== pid || row.key === keep?.key
          ? row
          : { ...row, allowed: false }
      ));
    });
    try {
      const r = await fetch("/api/orchestration/models", {
        method: "POST",
        headers: { "content-type": "application/json" },
        body: JSON.stringify({ provider: pid, allowed: false }),
      });
      if (!r.ok) {
        await load();
        return;
      }
      const body = await r.json() as { models?: OrchModelRow[] };
      if (Array.isArray(body.models)) setRows(body.models);
    } catch {
      await load();
    } finally { setBusy(null); }
  }, [load]);

  const toggle = useCallback(async (key: string, allowed: boolean) => {
    setBusy(key);
    setRows((cur) =>
      (cur ?? []).map((row) => (row.key === key ? { ...row, allowed } : row)),
    );
    try {
      const r = await fetch("/api/orchestration/models", {
        method: "POST",
        headers: { "content-type": "application/json" },
        body: JSON.stringify({ key, allowed }),
      });
      if (!r.ok) {
        setRows((cur) =>
          (cur ?? []).map((row) => (row.key === key ? { ...row, allowed: !allowed } : row)),
        );
        if (r.status === 404) {
          setHint(
            "Saving the allowlist needs a current daemon. "
            + "Run make refresh BUILD=1.",
          );
        }
        return;
      }
      const body = await r.json() as { models?: OrchModelRow[] };
      if (Array.isArray(body.models)) setRows(body.models);
    } catch {
      setRows((cur) =>
        (cur ?? []).map((row) => (row.key === key ? { ...row, allowed: !allowed } : row)),
      );
    } finally { setBusy(null); }
  }, []);

  const groups = new Map<string, OrchModelRow[]>();
  for (const row of rows ?? []) {
    const list = groups.get(row.provider) ?? [];
    list.push(row);
    groups.set(row.provider, list);
  }

  return (
    <div className="sy-orch-models">
      <h4>Chief of staff models</h4>
      <p className="sy-orch-models-hint">
        Auto may use checked models in this workspace. Non-local
        catalogs are preferred when available; the effort slider buys
        quality — a kernel check on simple wiki answers, fan-out and
        stronger models on hard work. Local stays a fallback.
      </p>
      {hint && <p className="sy-orch-models-hint">{hint}</p>}
      {rows === null && (
        <p className="sy-orch-models-hint">Loading available models…</p>
      )}
      {rows !== null && rows.length === 0 && !hint && (
        <p className="sy-orch-models-hint">
          No keyed models yet. Sign in to Copilot or start a local
          server, then Refresh.
        </p>
      )}
      {groups.size > 0 && (
        <div className="sy-orch-models-groups">
          {[...groups.entries()]
            .sort((a, b) => groupRank(a[0], a[1]) - groupRank(b[0], b[1]))
            .map(([pid, list], i) => {
              const expanded = open[pid] ?? (i < 2 || pid === "github_copilot");
              const nOn = list.filter((r) => r.allowed).length;
              return (
                <fieldset key={pid} className="sy-orch-models-group">
                  <legend>
                    <span className="sy-orch-models-legend">
                      <button
                        type="button"
                        className="sy-orch-models-toggle"
                        aria-expanded={expanded}
                        onClick={() => setOpen((s) => ({ ...s, [pid]: !expanded }))}
                      >
                        {expanded ? "▾" : "▸"} {list[0]?.provider_label || pid}
                        {list[0]?.local ? " · local" : list[0]?.category ? ` · ${list[0].category}` : ""}
                        <span className="sy-orch-models-count">
                          {nOn}/{list.length}
                        </span>
                      </button>
                      {nOn > 0 && (
                        <button
                          type="button"
                          className="sy-orch-models-none"
                          disabled={busy === pid}
                          onClick={() => void deselectProvider(pid)}
                          title={`Uncheck every ${list[0]?.provider_label || pid} model`}
                        >
                          Deselect all
                        </button>
                      )}
                    </span>
                  </legend>
                  {expanded && (
                    <div className="sy-orch-models-list">
                      {list.map((row) => (
                        <label key={row.key} className="sy-orch-models-item">
                          <input
                            type="checkbox"
                            checked={row.allowed}
                            disabled={busy === row.key}
                            onChange={(e) => void toggle(row.key, e.target.checked)}
                          />
                          <code>{row.model}</code>
                          {row.local && <span className="sy-orch-models-local">local</span>}
                        </label>
                      ))}
                    </div>
                  )}
                </fieldset>
              );
            })}
        </div>
      )}
    </div>
  );
}


function Section(props: {
  title: string;
  count?: number;
  children: React.ReactNode;
  primary?: boolean;
  subtitle?: string;
}) {
  return (
    <section
      className={"sy-agents-section" + (props.primary ? " sy-agents-section--primary" : "")}
    >
      <h3>
        {props.title}
        {typeof props.count === "number" && (
          <span className="sy-agents-count">{props.count}</span>
        )}
        {props.subtitle && (
          <span className="sy-agents-subtitle">{props.subtitle}</span>
        )}
      </h3>
      {props.children}
    </section>
  );
}


type RunEvent = {
  event_id: number;
  created_at: number;
  kind: string;
  source: string;
  actor: string | null;
  summary: string;
  payload: unknown;
  ref_id: string | null;
};

const TRANSCRIPT_POLL_MS = 2000;
const TRANSCRIPT_LIMIT = 800;


type RunGroup = { parent: Run; workers: Run[] };


/**
 * Re-shape the flat runs list into parent + worker groups so the
 * dashboard collapses fan-out children under their planner. Runs
 * without a `parent_run_id` are their own one-row groups. Workers
 * whose parent isn't in the active list get promoted to standalone
 * (rare — the parent finished but the worker didn't).
 */
function groupRuns(runs: Run[]): RunGroup[] {
  const byId = new Map(runs.map((r) => [r.run_id, r]));
  const workersByParent = new Map<string, Run[]>();
  const tops: Run[] = [];
  for (const r of runs) {
    const parentId = r.parent_run_id;
    if (parentId && byId.has(parentId)) {
      const arr = workersByParent.get(parentId) ?? [];
      arr.push(r);
      workersByParent.set(parentId, arr);
    } else {
      tops.push(r);
    }
  }
  return tops.map((parent) => ({
    parent,
    workers: (workersByParent.get(parent.run_id) ?? []).slice().sort(
      (a, b) => (a.worker_index ?? 0) - (b.worker_index ?? 0),
    ),
  }));
}


function RunGroup(props: {
  parent: Run;
  workers: Run[];
  onCancel: (id: string) => void;
  onBackground: (id: string) => void;
  forceOpenId?: string | null;
  onForceOpenAck?: () => void;
  /** When this matches parent (or a worker), auto-expand that row
   *  unless the user has manually collapsed it this session. */
  autoExpandId?: string | null;
  /** Currently-focused workspace path — rows in another workspace get
   *  a "↗ <name>" chip so the cross-workspace nature is visible. */
  focusedWs?: string;
  onInspect?: (run: Run) => void;
}) {
  const {
    parent, workers, onCancel, onBackground,
    forceOpenId, onForceOpenAck, autoExpandId, focusedWs, onInspect,
  } = props;
  const strategy = parent.orchestration_strategy
  const isFanout = (
    (typeof parent.fanout_n === "number" && parent.fanout_n > 1)
    || (typeof strategy === "string"
      && strategy !== "single"
      && strategy !== "fast_lookup")
  );
  const hasWorkers = workers.length > 0;
  // Default expanded for fan-out parents so the user can see what
  // each worker is doing — that's the whole point of dialling N up.
  // Single-agent runs that somehow grew a child row stay collapsed.
  const [showWorkers, setShowWorkers] = useState(isFanout);

  return (
    <li className="sy-agents-rungroup">
      <RunRow
        run={parent}
        onCancel={onCancel}
        onBackground={onBackground}
        forceOpen={forceOpenId === parent.run_id}
        onForceOpenAck={onForceOpenAck}
        autoExpand={autoExpandId === parent.run_id}
        focusedWs={focusedWs}
        workerCount={
          // For fan-out parents, surface the *declared* worker count
          // (workers_total) so the chip is informative even before
          // children register or after they retire — not just the
          // live `workers.length`.
          isFanout
            ? (parent.workers_total ?? workers.length)
            : (hasWorkers ? workers.length : undefined)
        }
        workersRunning={isFanout ? (parent.workers_running ?? 0) : undefined}
        workersExpanded={isFanout || hasWorkers ? showWorkers : undefined}
        onToggleWorkers={
          isFanout || hasWorkers ? () => setShowWorkers((v) => !v) : undefined
        }
        onInspect={onInspect}
      />
      {hasWorkers && showWorkers && (
        <ul className="sy-agents-list sy-agents-list--workers">
          {workers.map((w) => (
            <RunRow
              key={w.run_id}
              run={w}
              onCancel={onCancel}
              onBackground={onBackground}
              forceOpen={forceOpenId === w.run_id}
              onForceOpenAck={onForceOpenAck}
              autoExpand={autoExpandId === w.run_id}
              focusedWs={focusedWs}
              indented
              onInspect={onInspect}
            />
          ))}
        </ul>
      )}
    </li>
  );
}


function RunRow(props: {
  run: Run;
  onCancel: (id: string) => void;
  onBackground: (id: string) => void;
  forceOpen?: boolean;
  onForceOpenAck?: () => void;
  /** Solo live run — expand unless user collapsed this id. */
  autoExpand?: boolean;
  /** When set, paint a chevron on the row that toggles a child
   *  list of fan-out workers in the parent RunGroup. */
  workerCount?: number;
  /** Number of workers currently mid-run (vs lingered as done). When
   *  defined and < workerCount, the chip reads "3 of 4 running". */
  workersRunning?: number;
  workersExpanded?: boolean;
  onToggleWorkers?: () => void;
  /** Visually indent + de-emphasise — used by RunGroup to render
   *  workers nested beneath their parent row. */
  indented?: boolean;
  /** Currently-focused workspace — used to flag a run that lives in a
   *  different workspace (the cross-workspace case). */
  focusedWs?: string;
  /** Row from "Recently finished" — no kill/bg, transcript not live. */
  finished?: boolean;
  onInspect?: (run: Run) => void;
}) {
  const {
    run, onCancel, onBackground, forceOpen, onForceOpenAck, autoExpand,
    workerCount, workersRunning, workersExpanded, onToggleWorkers, indented,
    focusedWs, finished, onInspect,
  } = props;
  // Cross-workspace flag: this run belongs to a workspace other than the
  // one currently focused. We never hide it (the dashboard is global) —
  // we just label it so the user knows where its work is landing.
  const otherWs = !!run.workspace && !!focusedWs && run.workspace !== focusedWs;
  const [expanded, setExpanded] = useState(false);
  // Once the user manually collapses, don't re-auto-expand on poll.
  const userCollapsedRef = useRef(false);

  const setExpandedUser = useCallback((next: boolean | ((v: boolean) => boolean)) => {
    setExpanded((cur) => {
      const v = typeof next === "function" ? next(cur) : next;
      if (!v) userCollapsedRef.current = true;
      if (v) userCollapsedRef.current = false;
      return v;
    });
  }, []);

  // Honour the rail's `↗` jump request: if the parent says to
  // open this row, set expanded=true once and then clear the
  // signal so a subsequent manual collapse stays collapsed.
  useEffect(() => {
    if (forceOpen) {
      userCollapsedRef.current = false;
      setExpanded(true);
      onForceOpenAck?.();
    }
  }, [forceOpen, onForceOpenAck]);

  // C1: solo live run auto-expands for inspection.
  useEffect(() => {
    if (autoExpand && !userCollapsedRef.current) {
      setExpanded(true);
    }
  }, [autoExpand, run.run_id]);

  const elapsed = humanElapsed(Date.now() / 1000 - run.started_at);
  const stale = !finished && Date.now() / 1000 - run.last_chunk_at > 8;
  const activity = run.activity?.trim() || "";
  const activityLong = activity.length > 160 || activity.includes("\n");

  return (
    <li
      className={
        "sy-agents-run-wrap"
        + (run.is_background ? " sy-agents-run-wrap--bg" : "")
        + (indented ? " sy-agents-run-wrap--worker" : "")
        + (finished ? " sy-agents-run-wrap--finished" : "")
      }
    >
      <div
        className="sy-agents-row sy-agents-run"
        role="button"
        tabIndex={0}
        onClick={() => {
          onInspect?.(run);
          setExpandedUser((v) => !v);
        }}
        onKeyDown={(e) => {
          if (e.key === "Enter" || e.key === " ") {
            e.preventDefault();
            setExpandedUser((v) => !v);
          }
        }}
        title={expanded ? "Collapse transcript" : "Expand transcript"}
        aria-expanded={expanded}
      >
        <span
          className="sy-agents-run-caret"
          data-expanded={expanded}
          aria-hidden="true"
        >▸</span>
        <span
          className="sy-agents-run-dot"
          data-stale={stale}
          data-finished={finished ? "true" : undefined}
          title={finished ? "finished" : stale ? "no recent activity" : "active"}
        />
        <div className="sy-agents-run-main">
        <div className="sy-agents-run-idline">
        <code className="sy-agents-name">{run.run_id}</code>
        <span className="sy-agents-run-meta">
          <code>{run.provider}</code>
          <span className="sy-agents-arrow">·</span>
          <code>{run.model}</code>
          <span className="sy-agents-arrow">·</span>
          <span title="elapsed">{elapsed}</span>
          <span className="sy-agents-arrow">·</span>
          <span title="tools called this run">{run.tool_count} tool{run.tool_count === 1 ? "" : "s"}</span>
          {finished && (
            <>
              <span className="sy-agents-arrow">·</span>
              <span className="sy-agents-run-done-tag">done</span>
            </>
          )}
          {run.workspace_name && (
            <>
              <span className="sy-agents-arrow">·</span>
              <button
                type="button"
                className={"sy-agents-run-ws" + (otherWs ? " sy-agents-run-ws--other" : "")}
                title={
                  otherWs
                    ? `Jump to this run in workspace ${run.workspace}`
                    : run.thread_id
                    ? `Open this run's thread (workspace ${run.workspace})`
                    : `workspace ${run.workspace}`
                }
                onClick={(e) => {
                  e.stopPropagation();
                  // Jump to the run's own workspace + thread. App owns
                  // the workspace-switch machinery (`/api/workspaces/
                  // switch` + thread focus); the dashboard is a bare
                  // tab with no props, so it asks via a window event.
                  window.dispatchEvent(new CustomEvent("sy:jump-workspace-run", {
                    detail: {
                      workspace: run.workspace,
                      thread_id: run.thread_id ?? null,
                      provider: run.provider,
                    },
                  }));
                }}
              >
                {otherWs ? "↗ " : ""}{run.workspace_name}
              </button>
            </>
          )}
        </span>
        </div>
        <span className="sy-agents-run-input" title={run.input_excerpt}>
          “{run.input_excerpt}”
        </span>
        <div className="sy-agents-run-extras">
        {run.decision_reason && (
          <span className="sy-agents-run-reason" title={run.decision_reason}>
            {run.decision_reason}
          </span>
        )}
        {typeof run.verification_conflicts === "number" && run.verification_conflicts > 0 && (
          <span className="sy-agents-run-reason" title="Verification found disagreement">
            {run.verification_conflicts} conflict{run.verification_conflicts === 1 ? "" : "s"}
          </span>
        )}
        {typeof run.expansions === "number" && run.expansions > 0 && (
          <span className="sy-agents-run-reason" title={run.expansion_reason || "targeted expansion"}>
            expanded ×{run.expansions}
          </span>
        )}
        {run.node_kind && run.parent_run_id && (
          <span className="sy-agents-run-reason">{run.node_kind}</span>
        )}
        {typeof run.tokens === "number" && run.tokens > 0 && !run.parent_run_id && (
          <span className="sy-agents-run-reason" title="Prompt + completion tokens">
            {run.tokens} tok
          </span>
        )}
        {typeof workerCount === "number" && workerCount > 0 && (
          <button
            type="button"
            className={
              "sy-agents-run-workerchip"
              + (typeof workersRunning === "number" && workersRunning > 0
                ? " sy-agents-run-workerchip--live"
                : "")
            }
            onClick={(e) => { e.stopPropagation(); onToggleWorkers?.(); }}
            title={
              workersExpanded
                ? "Hide child runs"
                : `Show ${workerCount} child run${workerCount === 1 ? "" : "s"}`
            }
            aria-expanded={workersExpanded}
          >
            {workersExpanded ? "▾" : "▸"}{" "}
            {run.orchestration_strategy && run.orchestration_strategy !== "fixed_fanout"
              ? run.orchestration_strategy.replace(/_/g, " ")
              : "fan-out"}{" "}
            {typeof run.desk_live_cap === "number" && (
              <span title="Live seats per desk, chief counted. Change in Settings → Auto orchestration.">
                · cap {run.desk_live_cap}
              </span>
            )}{" "}
            {typeof workersRunning === "number"
              ? `· ${workersRunning} of ${workerCount} running`
              : `· ${workerCount}`}
          </button>
        )}
        </div>
        </div>
        <span className="sy-agents-run-actions">
          {!finished && !run.is_background && (
            <button
              type="button"
              className="sy-agents-row-btn sy-agents-bg"
              onClick={(e) => { e.stopPropagation(); onBackground(run.run_id); }}
              title="Push to background — keeps running if you close the tab; we'll surface results when ready."
            >
              bg
            </button>
          )}
          {!finished && run.is_background && (
            <span className="sy-agents-bg-tag" title="Backgrounded — will keep running across tab closes">
              bg
            </span>
          )}
          {!finished && (
            <button
              type="button"
              className="sy-agents-row-btn sy-agents-cancel"
              onClick={(e) => { e.stopPropagation(); onCancel(run.run_id); }}
              title="Cancel this run"
            >
              kill
            </button>
          )}
        </span>
      </div>
      {activity && (
        <button
          type="button"
          className={
            "sy-agents-run-activity"
            + (expanded ? " sy-agents-run-activity--open" : "")
            + (activityLong && !expanded ? " sy-agents-run-activity--clamped" : "")
          }
          onClick={(e) => {
            e.stopPropagation();
            setExpandedUser((v) => !v);
          }}
          title={
            expanded
              ? "Collapse transcript"
              : "Click to inspect full activity + transcript"
          }
        >
          <span className="sy-agents-run-activity-body">{activity}</span>
          {activityLong && !expanded && (
            <span className="sy-agents-run-activity-more">Show full activity ▾</span>
          )}
          {expanded && (
            <span className="sy-agents-run-activity-more">Hide transcript ▴</span>
          )}
        </button>
      )}
      {expanded && (
        <RunTranscript
          runId={run.run_id}
          live={!finished && isLiveRun(run)}
          isPty={run.provider === "pty"}
          liveSnapshot={{
            toolCount: run.tool_count,
            activity: run.activity,
            currentTool: run.current_tool,
            provider: run.provider,
            model: run.model,
          }}
        />
      )}
    </li>
  );
}


/** Per-step transcript for one run. Polls /api/rail/events?run_id=
 *  while `live` is true (i.e. the run is still in the active list).
 *  When the run completes the parent unmounts this whole row, so we
 *  don't need to detect transition-to-done ourselves. */
export type TranscriptSnapshot = {
  toolCount?: number;
  activity?: string;
  currentTool?: string;
  provider?: string;
  model?: string;
};

export function RunTranscript(
  { runId, live, isPty = false, liveSnapshot }:
  { runId: string; live: boolean; isPty?: boolean; liveSnapshot?: TranscriptSnapshot },
) {
  const [events, setEvents] = useState<RunEvent[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const boxRef = useRef<HTMLDivElement>(null);
  const stickRef = useRef(true);

  useEffect(() => {
    let cancelled = false;
    const tick = async () => {
      try {
        const r = await fetch(
          `/api/rail/events?run_id=${encodeURIComponent(runId)}&limit=${TRANSCRIPT_LIMIT}`,
        );
        if (!r.ok) {
          if (!cancelled) setError(`HTTP ${r.status}`);
          return;
        }
        const body = (await r.json()) as { events: RunEvent[] };
        if (!cancelled) {
          setEvents(body.events);
          setError(null);
        }
      } catch (e) {
        if (!cancelled) setError((e as Error).message);
      }
    };
    void tick();
    if (!live) return () => { cancelled = true; };
    const id = window.setInterval(() => { void tick(); }, TRANSCRIPT_POLL_MS);
    return () => { cancelled = true; window.clearInterval(id); };
  }, [runId, live]);

  useEffect(() => {
    const el = boxRef.current;
    if (!el || !stickRef.current) return;
    el.scrollTop = el.scrollHeight;
  }, [events, liveSnapshot?.activity]);

  const onScroll = () => {
    const el = boxRef.current;
    if (!el) return;
    stickRef.current = el.scrollHeight - el.scrollTop - el.clientHeight < 48;
  };

  if (events === null) {
    return <div className="sy-agents-transcript sy-agents-transcript--loading">Loading transcript…</div>;
  }
  if (error && events.length === 0) {
    return <div className="sy-agents-transcript sy-agents-transcript--err">{error}</div>;
  }
  const liveAct = (liveSnapshot?.currentTool
    ? `⚙ ${liveSnapshot.currentTool}`
    : liveSnapshot?.activity || "").trim();
  if (events.length === 0) {
    // Shell (interactive-pty) runs stream their output to the rail's
    // xterm surface, not the rail event log — so this transcript is
    // always empty for them. Say where the output actually is instead
    // of "Waiting for the first chunk…" (which never arrives).
    const tools = liveSnapshot?.toolCount ?? 0;
    if (!isPty && live && (tools > 0 || liveAct)) {
      return (
        <div className="sy-agents-transcript sy-agents-transcript--live">
          {tools > 0 && (
            <div>
              {tools} tool{tools === 1 ? "" : "s"} this run
              {liveSnapshot?.provider ? ` · ${liveSnapshot.provider}` : ""}
              {liveSnapshot?.model ? `/${liveSnapshot.model}` : ""}
            </div>
          )}
          {liveAct && <div className="sy-agents-tx-body">{liveAct}</div>}
          <div className="sy-agents-subtitle">
            Live snapshot — persisted steps appear here as they land.
          </div>
        </div>
      );
    }
    return (
      <div className="sy-agents-transcript sy-agents-transcript--empty">
        {isPty
          ? "Shell output appears in the rail terminal, not here."
          : "Waiting for the first chunk…"}
      </div>
    );
  }
  const rows = pairTranscript(events);
  return (
    <div
      ref={boxRef}
      className="sy-agents-transcript"
      onScroll={onScroll}
    >
      {rows.map((row) =>
        row.kind === "tool" ? (
          <TranscriptTool key={row.use.event_id} use={row.use} result={row.result} />
        ) : (
          <TranscriptEvent key={row.ev.event_id} ev={row.ev} />
        ),
      )}
      {live && liveAct && (
        <div className="sy-agents-tx sy-agents-tx--live">
          <span className="sy-agents-tx-tag">live</span>
          <div className="sy-agents-tx-body">{liveAct}</div>
        </div>
      )}
    </div>
  );
}

type TranscriptRow =
  | { kind: "tool"; use: RunEvent; result?: RunEvent }
  | { kind: "event"; ev: RunEvent };

function pairTranscript(events: RunEvent[]): TranscriptRow[] {
  const byRef = new Map<string, RunEvent>();
  for (const ev of events) {
    if (ev.kind === "tool_result" && ev.ref_id) byRef.set(ev.ref_id, ev);
  }
  const out: TranscriptRow[] = [];
  for (const ev of events) {
    if (ev.kind === "tool_result") continue;
    if (ev.kind === "tool_use") {
      out.push({
        kind: "tool",
        use: ev,
        result: ev.ref_id ? byRef.get(ev.ref_id) : undefined,
      });
      continue;
    }
    out.push({ kind: "event", ev });
  }
  return out;
}

function payloadRecord(payload: unknown): Record<string, unknown> | null {
  return payload && typeof payload === "object" && !Array.isArray(payload)
    ? payload as Record<string, unknown>
    : null;
}

function eventText(ev: RunEvent): string {
  const p = payloadRecord(ev.payload);
  const t = p && typeof p.text === "string" ? p.text : "";
  return (t.trim() ? t : ev.summary) || "";
}

function toolInput(ev: RunEvent): Record<string, unknown> {
  const p = payloadRecord(ev.payload);
  const inp = p?.input;
  return inp && typeof inp === "object" && !Array.isArray(inp)
    ? inp as Record<string, unknown>
    : {};
}

function toolResultBody(ev: RunEvent | undefined): string {
  if (!ev) return "";
  const p = payloadRecord(ev.payload);
  if (p && typeof p.content === "string" && p.content.trim()) return p.content;
  return ev.summary || "";
}

function displayToolName(name: string, input: Record<string, unknown>): string {
  const nested = input.tool_name;
  if ((name === "use_tool" || name === "mcp_tool") && typeof nested === "string") {
    const stripped = nested
      .replace(/^mcp__[^_]+__/, "")
      .replace(/^switchbay_[a-f0-9]+__/i, "");
    return stripped || nested;
  }
  return name || "tool";
}

function TranscriptTool({ use, result }: { use: RunEvent; result?: RunEvent }) {
  const input = toolInput(use);
  const name = displayToolName((use.actor || "").trim(), input);
  const summary = (use.summary || "").trim();
  if (!name && (!summary || summary === "()")) return null;
  const ok = result ? isOkResult(result.payload) : true;
  const resultText = toolResultBody(result);
  const running = !result;
  return (
    <details className="sy-agents-tx sy-agents-tx--tool" data-ok={ok ? "true" : "false"}>
      <summary className="sy-agents-tx-tool-sum">
        <span className="sy-agents-tx-tag sy-agents-tx-tag--tool">tool</span>
        <code>{name}</code>
        {running && <span className="sy-agents-tx-live">running</span>}
        {!running && (
          <span className="sy-agents-tx-tag sy-agents-tx-tag--result">{ok ? "✓" : "✗"}</span>
        )}
        {summary && summary !== "()" && (
          <span className="sy-agents-tx-summary">{summary}</span>
        )}
      </summary>
      <div className="sy-agents-tx-detail">
        <div className="sy-rail-tool-section">input</div>
        <pre className="sy-rail-tool-json">{prettyJson(input)}</pre>
        {resultText ? (
          <>
            <div className="sy-rail-tool-section">result</div>
            <pre className="sy-rail-tool-json">{resultText}</pre>
          </>
        ) : (
          <p className="sy-rail-tool-help">
            {running
              ? "Still running — result lands here when the tool returns."
              : "The CLI handled this inline; there is no structured result."}
          </p>
        )}
      </div>
    </details>
  );
}

function TranscriptEvent({ ev }: { ev: RunEvent }) {
  const cls = `sy-agents-tx sy-agents-tx--${ev.kind.replace(/_/g, "-")}`;
  if (ev.kind === "user") {
    return (
      <div className={cls}>
        <span className="sy-agents-tx-tag">user</span>
        <div className="sy-agents-tx-body">{eventText(ev)}</div>
      </div>
    );
  }
  if (ev.kind === "assistant") {
    return (
      <div className={cls}>
        <span className="sy-agents-tx-tag">assistant</span>
        <div className="sy-agents-tx-body">{eventText(ev)}</div>
      </div>
    );
  }
  if (ev.kind === "reasoning") {
    const text = eventText(ev);
    if (!text.trim()) return null;
    return (
      <div className={cls + " sy-agents-tx--reasoning-wrap"}>
        <ReasoningRow text={text} />
      </div>
    );
  }
  return (
    <div className={cls}>
      <span className="sy-agents-tx-tag">{ev.kind}</span>
      <div className="sy-agents-tx-body">{eventText(ev)}</div>
    </div>
  );
}


function isOkResult(payload: unknown): boolean {
  if (payload && typeof payload === "object" && "ok" in payload) {
    return Boolean((payload as { ok: unknown }).ok);
  }
  return true;  // assume ok if shape doesn't carry an explicit flag
}


function humanElapsed(secs: number): string {
  if (secs < 1) return "<1s";
  if (secs < 60) return `${Math.round(secs)}s`;
  if (secs < 3600) return `${Math.floor(secs / 60)}m ${Math.round(secs % 60)}s`;
  return `${Math.floor(secs / 3600)}h ${Math.floor((secs % 3600) / 60)}m`;
}

function Loading() {
  return <div className="sy-agents-loading">Loading…</div>;
}

function Empty({ children }: { children: React.ReactNode }) {
  return <div className="sy-agents-empty">{children}</div>;
}
