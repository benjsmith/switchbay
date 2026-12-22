/** Per-workspace project-KG ingestion source toggles. */

export const WIKI_SOURCES_URL = "/api/workspaces/wiki/sources";

export const WIKI_SOURCE_KEYS = [
  "chat_insights",
  "local_docs",
  "stakeholders",
  "design_decisions",
  "github_pr_evidence",
] as const;

export type WikiSourceKey = (typeof WIKI_SOURCE_KEYS)[number];

export type WikiSourcesMap = Record<WikiSourceKey, boolean>;

export const DEFAULT_WIKI_SOURCES: WikiSourcesMap = {
  chat_insights: true,
  local_docs: true,
  stakeholders: true,
  design_decisions: true,
  github_pr_evidence: false,
};

export const WIKI_SOURCE_LABELS: Record<WikiSourceKey, string> = {
  chat_insights: "Chat insights: decisions, constraints, and preferences stated in threads",
  local_docs: "Local docs, contracts, invoices, and POs",
  stakeholders: "Stakeholder networks",
  design_decisions: "Design decisions, including rejected alternatives and their reasons",
  github_pr_evidence: "GitHub PRs and reviews as linked evidence on graph pages",
};

export const CODE_CONTENT_NOTE =
  "Code files are never ingested as content. Graph pages link to code by path and commit.";

export type WikiSourcesPolicy = {
  profile?: string;
  github_pr_fetch_allowed?: boolean;
  github_pr_fetch_reason?: string;
  residency?: string;
};

export type WikiSourcesBody = {
  sources: WikiSourcesMap;
  effective_sources?: WikiSourcesMap;
  defaults?: WikiSourcesMap;
  labels?: Partial<Record<WikiSourceKey, string>>;
  code_ingestion?: { allowed?: boolean; note?: string };
  policy?: WikiSourcesPolicy;
};

export function normalizeWikiSources(raw: unknown): WikiSourcesMap {
  const out: WikiSourcesMap = { ...DEFAULT_WIKI_SOURCES };
  if (!raw || typeof raw !== "object") return out;
  const obj = raw as Record<string, unknown>;
  for (const key of WIKI_SOURCE_KEYS) {
    if (typeof obj[key] === "boolean") out[key] = obj[key];
  }
  return out;
}

export function wikiSourcesPatch(
  key: WikiSourceKey,
  enabled: boolean,
): { sources: Partial<WikiSourcesMap> } {
  return { sources: { [key]: enabled } };
}

export function githubPrToggleLocked(policy: WikiSourcesPolicy | undefined): boolean {
  return policy?.github_pr_fetch_allowed === false;
}
