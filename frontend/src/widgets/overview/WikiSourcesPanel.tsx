import { useCallback, useEffect, useState } from "react";
import {
  CODE_CONTENT_NOTE,
  DEFAULT_WIKI_SOURCES,
  githubPrToggleLocked,
  normalizeWikiSources,
  WIKI_SOURCE_DETAILS,
  WIKI_SOURCE_KEYS,
  WIKI_SOURCE_LABELS,
  WIKI_SOURCES_URL,
  wikiSourcesPatch,
  type WikiGithubConfig,
  type WikiSourceKey,
  type WikiSourcesBody,
  type WikiSourcesMap,
} from "../../lib/wikiSources";

type Props = {
  wikiOn: boolean;
};

export default function WikiSourcesPanel({ wikiOn }: Props) {
  const [sources, setSources] = useState<WikiSourcesMap>(DEFAULT_WIKI_SOURCES);
  const [body, setBody] = useState<WikiSourcesBody | null>(null);
  const [github, setGithub] = useState<WikiGithubConfig>({ repo: "", pulls: true, comments: true });
  const [error, setError] = useState<string | null>(null);
  const [busyKey, setBusyKey] = useState<WikiSourceKey | null>(null);

  const apply = (parsed: WikiSourcesBody) => {
    setBody(parsed);
    setSources(normalizeWikiSources(parsed.effective_sources || parsed.sources));
    setGithub({
      repo: parsed.github?.repo || "",
      pulls: parsed.github?.pulls !== false,
      comments: parsed.github?.comments !== false,
    });
  };

  const reload = useCallback(async () => {
    try {
      const r = await fetch(WIKI_SOURCES_URL);
      const b = await r.json().catch(() => ({}));
      if (!r.ok) {
        setError(String((b as { error?: string }).error || r.status));
        return;
      }
      apply(b as WikiSourcesBody);
      setError(null);
    } catch (e) {
      setError(String(e));
    }
  }, []);

  useEffect(() => {
    if (!wikiOn) return;
    void reload();
  }, [wikiOn, reload]);

  const setSource = async (key: WikiSourceKey, enabled: boolean) => {
    setBusyKey(key);
    setError(null);
    try {
      const r = await fetch(WIKI_SOURCES_URL, {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(wikiSourcesPatch(key, enabled)),
      });
      const b = await r.json().catch(() => ({}));
      if (!r.ok) {
        setError(String((b as { error?: string }).error || r.status));
        return;
      }
      apply(b as WikiSourcesBody);
    } catch (e) {
      setError(String(e));
    } finally {
      setBusyKey(null);
    }
  };

  const saveGithub = async (next: WikiGithubConfig) => {
    setGithub(next);
    setError(null);
    try {
      const r = await fetch(WIKI_SOURCES_URL, {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ sources: {}, github: next }),
      });
      const b = await r.json().catch(() => ({}));
      if (!r.ok) {
        setError(String((b as { error?: string }).error || r.status));
        return;
      }
      apply(b as WikiSourcesBody);
    } catch (e) {
      setError(String(e));
    }
  };

  if (!wikiOn) return null;

  const githubLocked = githubPrToggleLocked(body?.policy);
  const note = body?.code_ingestion?.note || CODE_CONTENT_NOTE;
  const locations = body?.locations;
  const folders = locations?.registered_folders || [];

  return (
    <section className="sy-overview-section sy-wiki-sources">
      <h3>Project graph</h3>
      <p className="sy-overview-hint">
        The project graph is built from the wiki&apos;s source files and from
        folders registered for this workspace outside that folder. Open the
        Wiki tab to read the graph.
      </p>
      <ul className="sy-wiki-sources-list">
        <li>
          Wiki sources: <code>{locations?.sources || "wiki/sources"}</code>
        </li>
        <li>
          Raw files, when they still need processing: <code>{locations?.raw || "vault/raw"}</code>
        </li>
        <li>
          Registered folders: {folders.length ? folders.join(", ") : "none"}
        </li>
      </ul>
      <h3>Extra sources</h3>
      <p className="sy-overview-hint">
        These switches add more material when you curate. They are off unless
        this workspace uses the Coder profile.
      </p>
      <ul className="sy-wiki-sources-list">
        {WIKI_SOURCE_KEYS.map((key) => {
          const locked = key === "github_pr_evidence" && githubLocked;
          return (
            <li key={key}>
              <label className="sy-wiki-sources-row">
                <input
                  type="checkbox"
                  checked={Boolean(sources[key]) && !locked}
                  disabled={busyKey !== null || locked}
                  onChange={(e) => void setSource(key, e.target.checked)}
                />
                <span>
                  <span className="sy-wiki-sources-title">{WIKI_SOURCE_LABELS[key]}</span>
                  <span className="sy-wiki-sources-detail">{WIKI_SOURCE_DETAILS[key]}</span>
                </span>
              </label>
              {locked && body?.policy?.github_pr_fetch_reason ? (
                <p className="sy-overview-hint">{body.policy.github_pr_fetch_reason}</p>
              ) : null}
              {key === "github_pr_evidence" && sources.github_pr_evidence && !locked ? (
                <div className="sy-wiki-sources-github">
                  <label>
                    Repository
                    <input
                      type="text"
                      value={github.repo || ""}
                      placeholder="owner/name, or leave blank for this folder's origin"
                      onChange={(e) => setGithub({ ...github, repo: e.target.value })}
                      onBlur={() => void saveGithub(github)}
                    />
                  </label>
                  <label>
                    <input
                      type="checkbox"
                      checked={github.pulls !== false}
                      onChange={(e) => void saveGithub({ ...github, pulls: e.target.checked })}
                    />
                    Pull requests
                  </label>
                  <label>
                    <input
                      type="checkbox"
                      checked={github.comments !== false}
                      onChange={(e) => void saveGithub({ ...github, comments: e.target.checked })}
                    />
                    Comments
                  </label>
                </div>
              ) : null}
            </li>
          );
        })}
      </ul>
      <p className="sy-wiki-sources-code-note">{note}</p>
      {error ? <p className="sy-overview-error">{error}</p> : null}
    </section>
  );
}
