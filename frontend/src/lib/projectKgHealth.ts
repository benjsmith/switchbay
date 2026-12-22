/** Project-wiki Current State banner and Check now helpers. */

export const PROJECT_KG_HEALTH_STATUS_URL = "/api/wiki/health";
export const PROJECT_KG_CHECK_NOW_URL = "/api/wiki/health/check-now";
export const PROJECT_KG_PAGE_STATE_URL = "/api/wiki/health/page";

export type CurrentStateClaim = {
  claim: string;
  statement: string;
  page: string;
  errata: string;
};

export type PageCurrentState = {
  companion: boolean;
  page: string;
  errata_count: number;
  collapsed_default: boolean;
  claims: CurrentStateClaim[];
};

/** Collapsed by default when the page has no errata blocks. */
export function currentStateBannerCollapsed(errataCount: number, userExpanded?: boolean): boolean {
  if (errataCount <= 0) return userExpanded !== true;
  return userExpanded === false;
}

export function currentStateBannerStartsCollapsed(errataCount: number): boolean {
  return errataCount <= 0;
}

export function pageStateUrl(page: string): string {
  return `${PROJECT_KG_PAGE_STATE_URL}?page=${encodeURIComponent(page)}`;
}

export async function fetchPageCurrentState(
  page: string,
  fetchImpl: typeof fetch = fetch,
): Promise<PageCurrentState> {
  const r = await fetchImpl(pageStateUrl(page));
  if (!r.ok) {
    return { companion: false, page, errata_count: 0, collapsed_default: true, claims: [] };
  }
  const body = await r.json() as Partial<PageCurrentState>;
  const errata = Number(body.errata_count || 0);
  return {
    companion: body.companion === true,
    page: String(body.page || page),
    errata_count: errata,
    collapsed_default: body.collapsed_default ?? errata <= 0,
    claims: Array.isArray(body.claims) ? body.claims : [],
  };
}

export async function postCheckNow(fetchImpl: typeof fetch = fetch): Promise<{ ok: boolean; started?: boolean; error?: string }> {
  try {
    const r = await fetchImpl(PROJECT_KG_CHECK_NOW_URL, { method: "POST" });
    if (!r.ok) return { ok: false, error: `HTTP ${r.status}` };
    const body = await r.json() as { ok?: boolean; started?: boolean };
    return { ok: body.ok === true, started: body.started };
  } catch (err) {
    return { ok: false, error: err instanceof Error ? err.message : "check failed" };
  }
}
