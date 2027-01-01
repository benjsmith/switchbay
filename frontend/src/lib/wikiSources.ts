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
  chat_insights: "Chat threads",
  local_docs: "Documents in this workspace",
  stakeholders: "People and organisations",
  design_decisions: "Design choices",
  github_pr_evidence: "GitHub pull requests",
};

export const WIKI_SOURCE_DETAILS: Record<WikiSourceKey, string> = {
  chat_insights: "Decisions, constraints, and preferences written in this workspace's conversations.",
  local_docs: "Documents kept with this workspace, including files in the vault. Source code is left out.",
  stakeholders: "Names and relationships taken from those conversations and documents. There is no separate contacts list.",
  design_decisions: "Choices, including rejected alternatives and why, taken from conversations, documents, and wiki pages.",
  github_pr_evidence: "Pull request titles, descriptions, and reviews, stored as links on graph pages. Off until you turn this on.",
};

export const CODE_CONTENT_NOTE =
  "Source code is never copied into the graph. Pages link to code by file path and commit.";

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
