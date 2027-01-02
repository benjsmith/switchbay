/** Per-workspace extra sources for the project graph. */

export const WIKI_SOURCES_URL = "/api/workspaces/wiki/sources";

export const WIKI_SOURCE_KEYS = [
  "chat_history",
  "thread_artifacts",
  "github_pr_evidence",
] as const;

export type WikiSourceKey = (typeof WIKI_SOURCE_KEYS)[number];

export type WikiSourcesMap = Record<WikiSourceKey, boolean>;

export const DEFAULT_WIKI_SOURCES: WikiSourcesMap = {
  chat_history: false,
  thread_artifacts: false,
  github_pr_evidence: false,
};

export const WIKI_SOURCE_LABELS: Record<WikiSourceKey, string> = {
  chat_history: "Chat history",
  thread_artifacts: "Design decisions and documents the model writes in threads",
  github_pr_evidence: "GitHub pull requests and comments",
};

export const WIKI_SOURCE_DETAILS: Record<WikiSourceKey, string> = {
  chat_history: "Conversations in threads you own. Shared threads from other people stay out.",
  thread_artifacts: "Decisions and documents the model wrote in those threads.",
  github_pr_evidence: "Pull request titles, descriptions, and comments, stored as links. Source code is not copied.",
};

export const CODE_CONTENT_NOTE =
  "Source code is never copied into the graph. Pages link to code by file path and commit.";

export type WikiSourcesPolicy = {
  profile?: string;
  github_pr_fetch_allowed?: boolean;
  github_pr_fetch_reason?: string;
  residency?: string;
};

export type WikiGithubConfig = {
  repo?: string;
  pulls?: boolean;
  comments?: boolean;
};

export type WikiSourcesBody = {
  sources: WikiSourcesMap;
  effective_sources?: WikiSourcesMap;
  defaults?: WikiSourcesMap;
  labels?: Partial<Record<WikiSourceKey, string>>;
  code_ingestion?: { allowed?: boolean; note?: string };
  policy?: WikiSourcesPolicy;
  github?: WikiGithubConfig;
  locations?: {
    sources?: string;
    raw?: string;
    registered_folders?: string[];
  };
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
