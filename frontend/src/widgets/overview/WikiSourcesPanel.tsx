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
  const [error, setError] = useState<string | null>(null);
  const [busyKey, setBusyKey] = useState<WikiSourceKey | null>(null);

  const reload = useCallback(async () => {
    try {
      const r = await fetch(WIKI_SOURCES_URL);
      const b = await r.json().catch(() => ({}));
      if (!r.ok) {
        setError(String((b as { error?: string }).error || r.status));
        return;
      }
      const parsed = b as WikiSourcesBody;
      setBody(parsed);
      setSources(normalizeWikiSources(parsed.effective_sources || parsed.sources));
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
      const parsed = b as WikiSourcesBody;
      setBody(parsed);
      setSources(normalizeWikiSources(parsed.effective_sources || parsed.sources));
    } catch (e) {
      setError(String(e));
    } finally {
      setBusyKey(null);
    }
  };

  if (!wikiOn) return null;

  const githubLocked = githubPrToggleLocked(body?.policy);
  const note = body?.code_ingestion?.note || CODE_CONTENT_NOTE;

  return (
    <section className="sy-overview-section sy-wiki-sources">
      <h3>Project graph</h3>
      <p className="sy-overview-hint">
        The project graph is this workspace&apos;s wiki. Open the Wiki tab to
        read the pages. On a coding folder, the wiki is stored outside the
        repository, and checkouts of the same project share it.
      </p>
      <p className="sy-overview-hint">
        These switches are saved for this workspace. Curation does not read
        them yet, so turning one off does not change the wiki today. They
        record which kinds of information a later graph update may use.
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
            </li>
          );
        })}
      </ul>
      <p className="sy-wiki-sources-code-note">{note}</p>
      {error ? <p className="sy-overview-error">{error}</p> : null}
    </section>
  );
}
