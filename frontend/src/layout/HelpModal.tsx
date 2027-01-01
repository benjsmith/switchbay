import { useEffect, useState } from "react";

/** "How Switch Bay works" help modal, opened from the top-bar ?-button.
 *  Reuses the .sy-confirm / .sy-settings modal chrome (backdrop, dialog,
 *  close button) so it matches Settings. Content is hand-written and
 *  must stay factually in sync with the data/query model — in
 *  particular the DuckDB-vs-Kuzu distinction, which is easy to get
 *  wrong: they do NOT interact. */

type VersionRow = {
  id: string;
  label: string;
  installed: boolean;
  current: string | null;
};

type Props = {
  open: boolean;
  onClose: () => void;
  topic?: string | null;
};

function versionLine(row: VersionRow): string {
  if (!row.installed) return `${row.label} not installed`;
  if (row.current) return `${row.label} ${row.current}`;
  return `${row.label} installed`;
}

export default function HelpModal({ open, onClose, topic = null }: Props) {
  const [versions, setVersions] = useState<VersionRow[] | null>(null);

  useEffect(() => {
    if (!open) return;
    const onKey = (e: KeyboardEvent) => { if (e.key === "Escape") onClose(); };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [open, onClose]);

  useEffect(() => {
    if (!open) return;
    let cancelled = false;
    fetch("/api/versions", { method: "POST" })
      .then((r) => r.json())
      .then((body: { components?: VersionRow[] }) => {
        if (cancelled) return;
        const rows = Array.isArray(body.components) ? body.components : [];
        setVersions(rows);
      })
      .catch(() => {
        if (!cancelled) setVersions([]);
      });
    return () => { cancelled = true; };
  }, [open]);

  useEffect(() => {
    if (!open || !topic) return;
    const node = document.getElementById(`sy-help-${topic}`);
    node?.scrollIntoView({ block: "start" });
  }, [open, topic]);

  if (!open) return null;

  return (
    <div className="sy-confirm-backdrop" onClick={onClose}>
      <div
        className="sy-confirm sy-settings sy-help"
        role="dialog"
        aria-labelledby="sy-help-title"
        onClick={(e) => e.stopPropagation()}
      >
        <div id="sy-help-title" className="sy-confirm-title">How Switch Bay works</div>
        <div className="sy-confirm-body sy-settings-body sy-help-body">

          <p>
            Switch Bay is a workbench over a <strong>curiosity-engine</strong> (CE)
            knowledge base. <strong>Power</strong> mode is three columns: the
            <strong> Browser</strong> (left, your files), the <strong>Tabs</strong>
            {" "}(centre — Graph, Editor, Table, Sheet, Plot, Sketch, Library,
            Projects, Agents, plus any custom tabs you pin), and the
            <strong> Rail</strong> (right, chat and commands). <strong>Zen</strong> mode
            is graph-first with one surface and floating chat — toggle the face
            icon at the bottom of the Browser. One workspace = one folder with a
            <code> vault/</code> of raw sources and a <code>wiki/</code> of
            markdown pages.
          </p>
          <p>
            On a narrow window (under 760 px wide) the Browser is hidden: open
            it with the sidebar button at the left of the top bar, and close it
            with Escape or the close button. Zen then stacks the graph above
            the surface, and the chat box starts as a pill.
          </p>

          <h4>The Rail — what you can type</h4>
          <p>The prefix on the first character decides where your input goes:</p>
          <dl className="sy-help-dl">
            <dt>(no prefix)</dt>
            <dd>Chat with the agent (the model picked in the Rail header). Paste a screenshot or copied image into the box to attach it; a thumbnail appears on the unsent message, and you can remove it before sending. The microphone types into the box (dictation). The waveform next to it is voice chat: you talk, and the reply is spoken. The call stays on the thread where you started it. Dictation keeps working when voice chat is off. Voice chat uses native Grok voice when xAI is the selected provider and a key is saved in Settings. Otherwise it speaks through the browser, which sends the microphone audio to the browser's speech service, and does not read an API key from the environment. On that path, what you say is a chat message. On native voice, only a task handed to the model is written into the thread. If the selected model is unlikely to handle voice chat, browser use, or computer use, the box says so.</dd>
            <dt><code>!</code> <span className="sy-help-dim">command</span></dt>
            <dd>Run a shell command in the workspace — opens a new shell <em>thread</em> (the rail becomes an interactive terminal; switch back via the thread bar).</dd>
            <dt><code>!py</code></dt>
            <dd>Open a Python REPL (<code>python3 -i</code>) in the workspace.</dd>
            <dt><code>!sql </code><span className="sy-help-dim">query</span></dt>
            <dd>Run SQL in the <strong>Table</strong> tab (DuckDB — see below) and switch to it.</dd>
            <dt><code>!fn </code><span className="sy-help-dim">formula</span></dt>
            <dd>Drop a spreadsheet formula into the active cell of the <strong>Sheet</strong> tab (<code>!exc</code> is a legacy alias). The rail agent can also write formulas via <code>sheet_set_formula</code> (same path) when you ask in natural language.</dd>
            <dt><code>/micro-edits</code></dt>
            <dd>
              Small Sheet / Sketch / Table / Plot edits can use a cheaper
              fast model. Status: <code>/micro-edits</code>. Set it under
              Settings → Task models.
            </dd>
            <dt><code>/name </code><span className="sy-help-dim">args</span></dt>
            <dd>A slash command (e.g. <code>/plot</code>, <code>/work</code>, <code>/code</code>, <code>/curate</code>, <code>/walkthrough</code>). Type <code>/</code> to autocomplete the list. <code>/curate</code>, <code>/work</code>, and <code>/code</code> seat a standing desk (Agents → Desks). Asking what the wiki already knows does not. <code>/steer</code> is a silent alias of <code>/work</code>.</dd>
          </dl>

          <h4>The Table tab — DuckDB</h4>
          <p>
            The Table tab is <strong>DuckDB-WASM running in your browser</strong> — full
            DuckDB SQL (CTEs, joins, aggregates). It can query:
          </p>
          <ul className="sy-help-ul">
            <li>
              <strong>Workspace files</strong> — CSV / Parquet / JSON read straight off
              disk through the daemon, e.g.<br />
              <code>SELECT * FROM read_csv_auto('/api/fs/raw?path=vault/data.csv') LIMIT 50;</code><br />
              (find a file in the Browser, right-click → <em>Copy path</em>, paste it after <code>path=</code>).
            </li>
            <li>
              <strong>SQLite / DuckDB databases</strong> — click one and it attaches.
              DuckDB files attach natively; a SQLite file whose extensions DuckDB can't
              load (vec0, FTS5, …) transparently falls back to the daemon's own
              <code> sqlite3</code> (the <code>/api/db/*</code> endpoints) — same UI either way.
            </li>
            <li>
              <strong>Two ready-made tables</strong> seeded for every workspace:
              <code> files</code> (every visible file — path, size, mtime, ext) and
              <code> pages</code> (one row per knowledge-graph node — <code>id, path, type,
              title, degree</code>). Example:<br />
              <code>SELECT type, count(*) FROM pages GROUP BY type ORDER BY 2 DESC;</code>
            </li>
          </ul>

          <h4>The Graph, and where Kuzu fits in</h4>
          <p>
            The Graph tab is CE's knowledge-graph viewer. CE builds the graph with an
            embedded <strong>Kuzu graph database</strong> (stored under the workspace's
            <code> .curator/</code>), then exports it to a <code>data.json</code> of nodes +
            edges that the viewer renders. You explore it <strong>visually</strong> —
            pan, click a node to open its page. After editing the wiki, press
            <strong> rebuild viewer</strong> (or run <code>/viewer</code>) to re-run the
            Kuzu build and refresh the graph. If the Browser still shows deleted
            pages or stale folders, run <code>/rescan</code> for a cold rebuild.
          </p>
          <p className="sy-help-note">
            <strong>Kuzu and the Table tab are separate systems.</strong> Kuzu is CE's
            internal graph engine — it is <em>not</em> exposed as a query surface in
            switchbay. The Table tab's <code>pages</code> table reflects the graph's
            <em> nodes</em> (metadata only — including each node's <code>degree</code>, its
            edge count), but it has no edges and no graph traversal: you can't write
            Kuzu/Cypher queries or follow relationships in SQL. DuckDB = tabular SQL over
            your files; Kuzu = the graph behind the picture.
          </p>
          <p>
            <strong>Asking a question searches the graph.</strong> The graph isn't
            only something you look at. The bundled <strong>curiosity-engine</strong>
            skill gives the Rail agent a <em>query mode</em>: when you chat a question
            (no prefix), it searches the wiki + knowledge graph — following links and
            pulling in related pages — to ground its answer, alongside the
            conversation-history recall. So you query the graph in plain language by
            just asking; the agent does the traversal (you don't write Cypher).
          </p>

          <h4 id="sy-help-models">Settings: Models</h4>
          <p>
            Open Settings and choose Models to connect a chat model.
            Subscription apps such as Claude Code or GitHub Copilot need
            their own sign-in. API providers need a key saved on this
            machine. Local models run on this computer. After a provider
            is ready, choose Make default on its card if chat should use it.
            The model picker in the chat header can still switch models later.
          </p>

          <h4 id="sy-help-voice">Settings: Voice</h4>
          <p>
            Settings → Voice chooses how voice chat listens and speaks:
            Auto, local models on this computer, the browser speech service,
            or Grok Voice when an xAI key is saved. Download the local voice
            models before choosing Local. Dictation only types into the box.
          </p>

          <h4 id="sy-help-agents">Settings: Agents and tools</h4>
          <p>
            Settings → Agents and tools controls what the assistant may do.
            Permissions cover web search, browser use, and computer use.
            Local browser lets the assistant use a browser on this computer.
            Extension packs add tabs and skills. Advanced holds optional
            extras such as extra tool servers and which models Auto may use.
          </p>

          <h4 id="sy-help-workspace">Settings: Workspace</h4>
          <p>
            Settings → Workspace covers this folder: the wiki, where new
            workspaces are created, notes for the curator, an external
            editor, and folders Switch Bay watches for new files. Storage
            and wiki health sit under Advanced.
          </p>

          <h4 id="sy-help-sharing">Settings: Sharing and history</h4>
          <p>
            Settings → Sharing and history is where you set a sync server
            before sharing a thread, and where you can permanently delete
            old threads. See the thread sharing notes for what stays on
            this machine.
          </p>

          <h4>Glossary</h4>
          <dl className="sy-help-dl">
            <dt>workspace</dt>
            <dd>One folder = one knowledge base. Everything below lives inside it; switch or add workspaces from the top-bar name.</dd>
            <dt>vault</dt>
            <dd>The workspace's <code>vault/</code> of raw originals — files you uploaded, dropped, or that arrived via streams. Raw material in, nothing edited here.</dd>
            <dt>wiki</dt>
            <dd>The <code>wiki/</code> of markdown pages the curator distills OUT of the vault and your conversations — the part that's organized, linked, and searchable.</dd>
            <dt>page / node</dt>
            <dd>One markdown file in the wiki = one node in the Graph. Types: source, note, concept, entity, fact, analysis…</dd>
            <dt>curator</dt>
            <dd>The background agent pass that files new material into the wiki — classifying, linking, deduping. Steer it per-workspace in Settings → Curator profile.</dd>
            <dt>thread</dt>
            <dd>One conversation (or one terminal) in the Rail. Switch threads from the bar under the Rail header; each keeps its own context.</dd>
            <dt>run</dt>
            <dd>One dispatch of an agent inside a thread — what the Agents panel at the bottom tracks live.</dd>
            <dt>desk</dt>
            <dd>A reused chief for a kind of work (Curate, Work, Code, Deck, Auto). Working while a wave is live, quiet after Stop, dismissed when you drop it. Start / Edit / Dismiss / Schedule live on Agents → Desks.</dd>
            <dt>sources / provenance</dt>
            <dd>Where a wiki page came from (<code>extracted_from</code>). The Browser's bottom pane has a Sources view of external origins; extracted pages show a "from …" chip.</dd>
            <dt>watch folder</dt>
            <dd>An outside directory Switch Bay polls; new files are staged and extracted into the vault (CE local ingest, including PPTX). Wiki pages come from a later Curate pass — watch ingest does not write wiki pages. iCloud placeholders in an authorized folder download on demand on macOS. Settings → Watch folders.</dd>
            <dt>skill / pack</dt>
            <dd>A skill is an instruction bundle agents load for a task; a pack bundles skills + tabs + file actions as an installable extension.</dd>
          </dl>

        </div>
        <div className="sy-confirm-actions sy-help-footer">
          <div className="sy-help-versions" aria-label="Installed versions">
            {versions === null
              ? <div className="sy-help-dim">Loading versions…</div>
              : versions.length === 0
                ? <div className="sy-help-dim">No version info</div>
                : versions.map((row) => (
                    <div key={row.id}>{versionLine(row)}</div>
                  ))}
          </div>
          <button type="button" className="sy-confirm-btn" onClick={onClose}>Close</button>
        </div>
      </div>
    </div>
  );
}
