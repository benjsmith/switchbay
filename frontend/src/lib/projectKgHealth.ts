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
  change_count: number;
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

export type HealthWaitResult = {
  idle: boolean;
  timedOut: boolean;
  error?: string;
};

export type CheckNowRefreshResult = {
  ok: boolean;
  started?: boolean;
  error?: string;
  pageState: PageCurrentState | null;
  reloaded: boolean;
  reloadPrompt: boolean;
  discarded: boolean;
};

/** Collapsed by default when the page has no recorded changes. */
export function currentStateBannerCollapsed(changeCount: number, userExpanded?: boolean): boolean {
  if (changeCount <= 0) return userExpanded !== true;
  return userExpanded === false;
}

export function currentStateBannerStartsCollapsed(changeCount: number): boolean {
  return changeCount <= 0;
}

export function pageChangeCount(state: Pick<PageCurrentState, "change_count" | "errata_count">): number {
  const changes = Number(state.change_count || 0);
  if (changes > 0) return changes;
  return Number(state.errata_count || 0);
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
    throw new Error(`HTTP ${r.status}`);
  }
  const body = await r.json() as Partial<PageCurrentState>;
  const errata = Number(body.errata_count || 0);
  const changes = Number(body.change_count || 0);
  const history = changes > 0 ? changes : errata;
  return {
    companion: body.companion === true,
    page: String(body.page || page),
    errata_count: errata,
    change_count: changes,
    collapsed_default: body.collapsed_default ?? history <= 0,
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
  if (!r.ok) {
    throw new Error(`HTTP ${r.status}`);
  }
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
): Promise<HealthWaitResult> {
  const timeoutMs = opts?.timeoutMs ?? 60_000;
  const intervalMs = opts?.intervalMs ?? 250;
  const sleep = opts?.sleep ?? defaultSleep;
  const deadline = Date.now() + timeoutMs;
  try {
    while (Date.now() <= deadline) {
      const status = await fetchHealthStatus(fetchImpl);
      if (!status.running) return { idle: true, timedOut: false };
      await sleep(intervalMs);
    }
    const last = await fetchHealthStatus(fetchImpl);
    if (!last.running) return { idle: true, timedOut: false };
    return { idle: false, timedOut: true, error: "Health pass still running" };
  } catch (err) {
    return {
      idle: false,
      timedOut: false,
      error: err instanceof Error ? err.message : "Health status failed",
    };
  }
}

function readDirty(opts: { dirty?: boolean; getDirty?: () => boolean }): boolean {
  if (opts.getDirty) return Boolean(opts.getDirty());
  return Boolean(opts.dirty);
}

function readPage(opts: { page: string | null; getPage?: () => string | null }): string | null {
  if (opts.getPage) return opts.getPage();
  return opts.page;
}

/**
 * Start Check now, wait for the background pass, then refresh Current
 * State. Reloads the open page when the editor is still clean and still
 * showing the page that started the check.
 */
export async function refreshAfterCheckNow(opts: {
  page: string | null;
  dirty?: boolean;
  getDirty?: () => boolean;
  getPage?: () => string | null;
  workspace?: string | null;
  getWorkspace?: () => string | null;
  isActive?: () => boolean;
  fetchImpl?: typeof fetch;
  reloadPage?: () => Promise<void> | void;
  timeoutMs?: number;
  intervalMs?: number;
  sleep?: (ms: number) => Promise<void>;
}): Promise<CheckNowRefreshResult> {
  const fetchImpl = opts.fetchImpl ?? fetch;
  const startedPage = opts.page;
  const startedWorkspace = opts.workspace ?? null;
  const posted = await postCheckNow(fetchImpl);
  if (!posted.ok) {
    return {
      ok: false,
      started: posted.started,
      error: posted.error,
      pageState: null,
      reloaded: false,
      reloadPrompt: false,
      discarded: false,
    };
  }
  const waited = await waitForHealthPassIdle(fetchImpl, {
    timeoutMs: opts.timeoutMs,
    intervalMs: opts.intervalMs,
    sleep: opts.sleep,
  });
  if (!waited.idle) {
    return {
      ok: false,
      started: posted.started,
      error: waited.error || (waited.timedOut ? "Health pass still running" : "Check failed"),
      pageState: null,
      reloaded: false,
      reloadPrompt: false,
      discarded: false,
    };
  }
  if (opts.isActive && !opts.isActive()) {
    return {
      ok: true,
      started: posted.started,
      pageState: null,
      reloaded: false,
      reloadPrompt: false,
      discarded: true,
    };
  }
  const livePage = readPage(opts);
  const liveWorkspace = opts.getWorkspace ? opts.getWorkspace() : startedWorkspace;
  if (livePage !== startedPage || (startedWorkspace && liveWorkspace !== startedWorkspace)) {
    return {
      ok: true,
      started: posted.started,
      pageState: null,
      reloaded: false,
      reloadPrompt: false,
      discarded: true,
    };
  }
  let pageState: PageCurrentState | null = null;
  if (startedPage) {
    try {
      pageState = await fetchPageCurrentState(startedPage, fetchImpl);
    } catch (err) {
      return {
        ok: false,
        started: posted.started,
        error: err instanceof Error ? err.message : "Could not refresh Current State",
        pageState: null,
        reloaded: false,
        reloadPrompt: false,
        discarded: false,
      };
    }
  }
  if (opts.isActive && !opts.isActive()) {
    return {
      ok: true,
      started: posted.started,
      pageState: null,
      reloaded: false,
      reloadPrompt: false,
      discarded: true,
    };
  }
  if (readPage(opts) !== startedPage) {
    return {
      ok: true,
      started: posted.started,
      pageState: null,
      reloaded: false,
      reloadPrompt: false,
      discarded: true,
    };
  }
  if (readDirty(opts)) {
    return {
      ok: true,
      started: posted.started,
      pageState,
      reloaded: false,
      reloadPrompt: true,
      discarded: false,
    };
  }
  if (opts.reloadPage) await opts.reloadPage();
  return {
    ok: true,
    started: posted.started,
    pageState,
    reloaded: Boolean(opts.reloadPage),
    reloadPrompt: false,
    discarded: false,
  };
}
