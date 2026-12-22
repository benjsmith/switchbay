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

export type HealthPassStatus = {
  running: boolean;
  available?: boolean;
  due?: boolean;
  last_pass_at?: string;
  pages?: number;
  errata_blocks?: number;
};

export type CheckNowRefreshResult = {
  ok: boolean;
  started?: boolean;
  error?: string;
  pageState: PageCurrentState | null;
  reloaded: boolean;
  reloadPrompt: boolean;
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

export async function postCheckNow(fetchImpl: typeof fetch = fetch): Promise<{ ok: boolean; started?: boolean; running?: boolean; error?: string }> {
  try {
    const r = await fetchImpl(PROJECT_KG_CHECK_NOW_URL, { method: "POST" });
    if (!r.ok) return { ok: false, error: `HTTP ${r.status}` };
    const body = await r.json() as { ok?: boolean; started?: boolean; running?: boolean };
    return { ok: body.ok === true, started: body.started, running: body.running };
  } catch (err) {
    return { ok: false, error: err instanceof Error ? err.message : "check failed" };
  }
}

export async function fetchHealthStatus(
  fetchImpl: typeof fetch = fetch,
): Promise<HealthPassStatus> {
  const r = await fetchImpl(PROJECT_KG_HEALTH_STATUS_URL);
  if (!r.ok) return { running: false };
  const body = await r.json() as Partial<HealthPassStatus>;
  return {
    running: body.running === true,
    available: body.available,
    due: body.due,
    last_pass_at: body.last_pass_at,
    pages: body.pages,
    errata_blocks: body.errata_blocks,
  };
}

function defaultSleep(ms: number): Promise<void> {
  return new Promise((resolve) => {
    setTimeout(resolve, ms);
  });
}

/** Poll until the background health pass reports idle, or timeout. */
export async function waitForHealthPassIdle(
  fetchImpl: typeof fetch = fetch,
  opts?: {
    timeoutMs?: number;
    intervalMs?: number;
    sleep?: (ms: number) => Promise<void>;
  },
): Promise<boolean> {
  const timeoutMs = opts?.timeoutMs ?? 60_000;
  const intervalMs = opts?.intervalMs ?? 250;
  const sleep = opts?.sleep ?? defaultSleep;
  const deadline = Date.now() + timeoutMs;
  while (Date.now() <= deadline) {
    const status = await fetchHealthStatus(fetchImpl);
    if (!status.running) return true;
    await sleep(intervalMs);
  }
  const last = await fetchHealthStatus(fetchImpl);
  return !last.running;
}

/**
 * Start Check now, wait for the background pass, then refresh Current
 * State. Reloads the open page when the editor is clean; otherwise asks
 * the caller to show a reload prompt so unsaved edits stay put.
 */
export async function refreshAfterCheckNow(opts: {
  page: string | null;
  dirty: boolean;
  fetchImpl?: typeof fetch;
  reloadPage?: () => Promise<void> | void;
  timeoutMs?: number;
  intervalMs?: number;
  sleep?: (ms: number) => Promise<void>;
}): Promise<CheckNowRefreshResult> {
  const fetchImpl = opts.fetchImpl ?? fetch;
  const posted = await postCheckNow(fetchImpl);
  if (!posted.ok) {
    return {
      ok: false,
      started: posted.started,
      error: posted.error,
      pageState: null,
      reloaded: false,
      reloadPrompt: false,
    };
  }
  await waitForHealthPassIdle(fetchImpl, {
    timeoutMs: opts.timeoutMs,
    intervalMs: opts.intervalMs,
    sleep: opts.sleep,
  });
  const pageState = opts.page
    ? await fetchPageCurrentState(opts.page, fetchImpl)
    : null;
  if (opts.dirty) {
    return {
      ok: true,
      started: posted.started,
      pageState,
      reloaded: false,
      reloadPrompt: true,
    };
  }
  if (opts.reloadPage) await opts.reloadPage();
  return {
    ok: true,
    started: posted.started,
    pageState,
    reloaded: Boolean(opts.reloadPage),
    reloadPrompt: false,
  };
}
