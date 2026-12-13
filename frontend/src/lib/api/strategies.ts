import { ApiError, api, tooManyRequestsMessage } from "./client";
import type { AutopilotOptIn } from "../autopilot";
import type { AnalyticsOut, StrategyOut } from "./types";
import type { BusinessType, ServiceAreaIn } from "@/lib/localBusiness";

/** Mirrors INVALID_PASSWORD in app/api/strategies.py. */
export const INVALID_PASSWORD = "INVALID_PASSWORD";

/** Permanently delete a strategy. The account password is re-checked by the
 *  server; nothing is deleted unless it matches. */
export function deleteStrategy(
  id: string,
  password: string,
): Promise<{ deleted: boolean; id: string; deleted_at: string }> {
  return api(`/strategies/${id}`, { method: "DELETE", body: { password } });
}

/** The sentence the confirmation dialog shows for a failed delete. */
export function deleteStrategyErrorMessage(err: unknown): string {
  if (!(err instanceof ApiError)) {
    return "Could not delete the strategy. Check your connection and try again.";
  }
  if (err.status === 403 && err.detail === INVALID_PASSWORD) {
    return "That password is incorrect. Nothing was deleted.";
  }
  if (err.status === 429) return "Too many attempts. Wait a few minutes and try again.";
  if (err.status === 404) return "This strategy no longer exists.";
  return err.detail || "Could not delete the strategy.";
}

export interface PastClientIn {
  details: string;
  acquisition_story: string;
}

export async function createProduct(input: {
  name: string;
  description: string;
  type: "product" | "skill";
  /** Local business mode; omit (or null) for a non-local business. */
  business_type?: BusinessType | null;
}): Promise<{ id: string }> {
  return api("/products", { body: input });
}

export async function addPastClients(
  productId: string,
  clients: PastClientIn[],
): Promise<unknown> {
  return api(`/products/${productId}/past-clients`, { body: { clients } });
}

export async function createStrategy(
  productId: string,
  hasPastClients: boolean,
  autopilot?: AutopilotOptIn,
  local: { service_area?: ServiceAreaIn; local_offer?: string } = {},
): Promise<{ id: string }> {
  return api(`/products/${productId}/strategies`, {
    body: {
      flow_type: hasPastClients ? "with_clients" : "no_clients",
      // Autopilot launch: sent only when turned on WITH the confirmation.
      ...(autopilot?.enabled ? { autopilot } : {}),
      // Local business mode: service area / offer (only for a local business).
      ...local,
    },
  });
}

/** Re-enqueue a strategy's pipeline. The engine continues from the first step
 *  with no saved output, so nothing already done is repeated or re-billed.
 *  Pass `maxBudgetUsd` to raise the cap of a run that stopped on its budget. */
export function resumeStrategy(
  id: string,
  maxBudgetUsd?: number,
): Promise<StrategyOut> {
  return api(`/strategies/${id}/resume`, {
    body: maxBudgetUsd === undefined ? {} : { max_budget_usd: maxBudgetUsd },
  });
}

/** Run the 10 verification passes again on a strategy waiting for human review.
 *  Reuses the finished research; only verification is paid for again. */
export function reverifyStrategy(
  id: string,
  opts: { maxBudgetUsd?: number; maxAttempts?: number } = {},
): Promise<StrategyOut> {
  const body: Record<string, number> = {};
  if (opts.maxBudgetUsd !== undefined) body.max_budget_usd = opts.maxBudgetUsd;
  if (opts.maxAttempts !== undefined) body.max_attempts = opts.maxAttempts;
  return api(`/strategies/${id}/reverify`, { body });
}

/** Human sign-off on 1-3 failed verification passes (needs_human_review). */
export function overrideFailedPasses(
  id: string,
  passNos: number[],
  reason: string,
): Promise<StrategyOut> {
  return api(`/strategies/${id}/override-passes`, {
    body: { pass_nos: passNos, reason, acknowledge: true },
  });
}

/** The sentence shown when a resume request is refused. */
export function resumeStrategyErrorMessage(err: unknown): string {
  if (!(err instanceof ApiError)) {
    return "Could not resume. Check your connection and try again.";
  }
  if (err.status === 409) return err.detail || "This strategy cannot be resumed right now.";
  if (err.status === 422) return err.detail || "That budget is not valid.";
  if (err.status === 429) {
    return tooManyRequestsMessage(err, "Too many requests. Wait a few minutes and try again.");
  }
  if (err.status === 404) return "This strategy no longer exists.";
  return err.detail || "Could not resume the strategy.";
}

export function getStrategy(id: string): Promise<StrategyOut> {
  return api(`/strategies/${id}`);
}

export function listStrategies(): Promise<StrategyOut[]> {
  return api("/strategies");
}

/** How many strategies one page of `listAllStrategies` asks for. Named, not
 *  inlined, so a test can build "a full page" without guessing the number. */
export const STRATEGY_PAGE_SIZE = 100;

/** How many pages `listAllStrategies` will ever ask for. A server that
 *  answers a full page for every offset (see below) is stopped by the
 *  already-seen check after two; this is the backstop. */
const STRATEGY_PAGE_LIMIT = 50;

/** One page of GET /strategies, whatever shape the server answers in.
 *  `total` is null when the server sent no total, which is what the route
 *  does today: app/api/ui_support.py `list_strategies` returns only the
 *  `items` of app/services/strategy_read.py `list_owned`, dropping its
 *  `total`. */
export interface StrategyPage {
  items: StrategyOut[];
  total: number | null;
}

export async function listStrategiesPage(
  limit: number,
  offset: number,
): Promise<StrategyPage> {
  const body = await api<StrategyOut[] | { items?: StrategyOut[]; total?: number }>(
    `/strategies?limit=${limit}&offset=${offset}`,
  );
  if (Array.isArray(body)) return { items: body, total: null };
  return {
    items: Array.isArray(body?.items) ? body.items : [],
    total: typeof body?.total === "number" ? body.total : null,
  };
}

/** EVERY strategy of the account, following the pages to the end.
 *
 *  M-97: a list call with an unstated limit is not safe to count or to treat
 *  as complete — the Pipeline page's own lead counts were wrong on three
 *  screens for exactly that reason. So the limit is stated and the pages are
 *  followed until the server runs out.
 *
 *  GET /strategies accepts no limit/offset today (measured: the route takes
 *  no query parameters, so FastAPI ignores both and returns every row). That
 *  server answers the same full page at every offset, so a naive loop would
 *  never end: a page that carries no id we have not already seen stops the
 *  loop, and every strategy is listed once. When the route does gain paging,
 *  or answers an `{items, total}` envelope, the same loop reads it correctly.
 */
export async function listAllStrategies(
  pageSize: number = STRATEGY_PAGE_SIZE,
): Promise<StrategyOut[]> {
  const byId = new Map<string, StrategyOut>();
  for (let page = 0; page < STRATEGY_PAGE_LIMIT; page += 1) {
    const { items, total } = await listStrategiesPage(pageSize, page * pageSize);
    const before = byId.size;
    for (const item of items) {
      if (item && typeof item.id === "string") byId.set(item.id, item);
    }
    // Nothing new: either the end, or a server that ignored the offset and
    // re-sent rows we hold. Either way there is nothing more to fetch.
    if (byId.size === before) break;
    // A short page is the last page.
    if (items.length < pageSize) break;
    // The server told us how many there are in total.
    if (total !== null && byId.size >= total) break;
  }
  return [...byId.values()];
}

export function getStrategyDocument(
  id: string,
): Promise<{ strategy_document: string | null; gtm_document: string | null }> {
  return api(`/strategies/${id}/document`);
}

export function getAnalytics(
  id: string,
  granularity = "day",
): Promise<AnalyticsOut> {
  return api(`/strategies/${id}/analytics?granularity=${granularity}`);
}

/** ICP criteria: industries, keywords, locations, company sizes, job titles. */
export interface IcpCriteria {
  industries?: string[];
  keywords?: string[];
  locations?: string[];
  company_size_ranges?: string[];
  titles?: string[];
}

/** Update the ICP (Ideal Customer Profile) search criteria for a strategy.
 *  Requires an Autopilot launch to exist (run the pipeline first).
 *  Criteria are used to find new leads when Run Pipeline is clicked or auto-runs. */
export async function updateIcp(
  id: string,
  criteria: IcpCriteria,
): Promise<{ icp: IcpCriteria; summary: string; strategy_id: string }> {
  return api(`/strategies/${id}/icp`, {
    method: "PATCH",
    body: { icp: criteria },
  });
}

/** Get the current ICP criteria for a strategy. */
export interface IcpResponse {
  strategy_id: string;
  icp: IcpCriteria;
  has_criteria: boolean;
}

export async function getIcp(id: string): Promise<IcpResponse> {
  return api(`/strategies/${id}/icp`);
}

/** Monthly lead target and sourcing pace. */
export interface LeadTargetInfo {
  strategy_id: string;
  monthly_lead_target: number | null;
  lead_target_enabled: boolean;
  sourced_this_month: number;
  remaining_budget: number;
  days_left_in_month: number;
  today_quota: number;
  next_search_size: number;
  reason: string | null;
}

/** Get the current monthly lead target and sourcing pace for a strategy. */
export async function getLeadTarget(id: string): Promise<LeadTargetInfo> {
  return api(`/strategies/${id}/lead-target`);
}

/** Set the monthly lead target for a strategy.
 *  Sourcing will be spread across the remaining days of the month.
 *  Must be between 1 and the plan's max_leads_per_strategy. */
export async function setLeadTarget(
  id: string,
  target: number,
): Promise<LeadTargetInfo> {
  return api(`/strategies/${id}/lead-target`, {
    method: "PUT",
    body: { monthly_lead_target: target },
  });
}

/** Clear the monthly lead target for a strategy (stops auto-sourcing pace). */
export async function clearLeadTarget(id: string): Promise<LeadTargetInfo> {
  return api(`/strategies/${id}/lead-target`, {
    method: "DELETE",
  });
}

/** Run the Pipeline: source new leads and dispatch due messages for one strategy.
 *  Requires ICP criteria to be set. */
export async function runPipeline(
  id: string,
  options: { verified_leads_first?: boolean } = {},
): Promise<{
  ok: boolean;
  strategy_id: string;
  sourcing: string;
  sourcing_message: string;
  sourcing_reason?: string;
  sourcing_batch_id?: string;
  enrollment?: Record<string, unknown>;
  enrollment_summary?: string;
  advance_queued?: boolean;
  messages_dispatched_now: number;
  messages_dispatched_total: number;
  error?: string;
  errors?: Record<string, unknown>;
  nothing_happened: boolean;
  nothing_happened_reason?: string;
  summary?: string;
}> {
  return api(`/strategies/${id}/run-outbound`, {
    method: "POST",
    body: options,
  });
}
