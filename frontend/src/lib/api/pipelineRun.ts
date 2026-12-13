/** Run Pipeline: one strategy's run, and how to say what happened
 *  (docs/features/run-pipeline.md; app/services/pipeline_run.py).
 *
 *  The rule this module exists for: a strategy is reported as having run only
 *  when the SERVER says something happened. A refusal, a rate limit, a failed
 *  call and "nothing happened" are each their own state, in words. */

import { ApiError, SPEND_LIMIT_CODES, api } from "./client";
import type { StrategyOut } from "./types";
import { getActiveWorkspace } from "../workspace";

/** The 202 body of POST /strategies/{id}/run-outbound: every key
 *  `pipeline_run.run` puts in its result (app/services/pipeline_run.py). */
export interface PipelineRunResult {
  strategy_id: string;
  /** False only when a step raised; the step names are in `errors`. */
  ok: boolean;
  /** The server's one-paragraph account of this run. Shown as-is. */
  summary: string;
  /** True when no search started, nobody was enrolled, Autopilot was not
   *  queued and no message was dispatched. */
  nothing_happened: boolean;
  nothing_happened_reason: string | null;
  /** "started" | "in_flight" | "refused" | "error" | "skipped" (verified
   *  leads first, and some were waiting) */
  sourcing: string;
  /** Echo of the option; absent on an older server. */
  verified_leads_first?: boolean;
  /** Verified leads waiting when the option was on; null when it was off. */
  verified_waiting?: number | null;
  /** Why no search started, or what went wrong with one that did: e.g.
   *  "batch_in_flight", "autopilot_sources", "plan_lead_room", "no_icp",
   *  "owner_not_found", "publish_failed", "forecast_not_linked", "error", or
   *  a spend guard's own code. An open set: never switch on it for wording,
   *  `sourcing_message` is the sentence. Null for a clean start. */
  sourcing_reason: string | null;
  /** The server's sentence for `sourcing_reason`; null for a clean start. */
  sourcing_message: string | null;
  sourcing_batch_id?: string | null;
  sourcing_requested_leads?: number | null;
  /** Set (ISO instant) when the search listed as running has not moved for
   *  so long that it looks stuck; null for a healthy one. */
  sourcing_stalled_since?: string | null;
  /** What a person can do about the sourcing answer, as a stable string:
   *  "clear_stalled" when the search listed as running stopped and can be
   *  cleared (`clearStalledSearch`). Null or absent when there is nothing to
   *  press; absent on a server older than this field. */
  sourcing_action?: string | null;
  standing_sequence: boolean;
  /** standing_enrollment.enroll_new_leads' own dict; null with no standing
   *  sequence. */
  enrollment: {
    sequence_id: string | null;
    enrolled: number;
    held_back: number;
    reason: string | null;
    already_enrolled?: number;
    detail?: string | null;
  } | null;
  /** "queued" | "off" | "error" */
  autopilot: string;
  advance_queued?: boolean;
  /** Handed to the send task, not sent: every send-time check still applies. */
  messages_dispatched_now: number;
  /** Due first messages left for the next sending sweep (they are spaced
   *  out rather than sent at once). */
  messages_held_for_next_sweep?: number;
  /** Names of the steps that raised: "sourcing", "enrollment", "autopilot",
   *  "dispatch". */
  errors: string[];
}

/** One call, never retried here: the route allows 5 an hour per strategy and
 *  a call can start paid lead sourcing. */
export function runPipeline(
  strategyId: string,
  opts?: { verifiedLeadsFirst?: boolean; source?: string },
): Promise<PipelineRunResult> {
  const body: Record<string, unknown> = { verified_leads_first: !!opts?.verifiedLeadsFirst };
  if (opts?.source) {
    body.source = opts.source;
  }
  return api(`/strategies/${strategyId}/run-outbound`, {
    method: "POST",
    body,
  });
}

/** GET /strategies/{id}/run-outbound/preview: verified leads no sequence has
 *  enrolled yet (the ones "verified leads first" contacts before searching). */
export interface PipelineRunPreview {
  strategy_id: string;
  verified_waiting: number;
  /** Whether a standing sequence would enrol them during the run. */
  standing_sequence: boolean;
}

export function getPipelineRunPreview(strategyId: string): Promise<PipelineRunPreview> {
  return api(`/strategies/${strategyId}/run-outbound/preview`);
}

/** One lead search that stopped, as POST
 *  /strategies/{id}/leads/search/clear-stalled reports it
 *  (app/services/lead_search_recovery.py `_describe`). */
export interface StalledSearch {
  batch_id: string;
  stage: string;
  started_at: string | null;
  last_moved_at: string;
  leads_total: number;
  leads_by_status: Record<string, number>;
  /** What can be done with the leads it holds; `message` is the sentence. */
  next_steps: { action: string; leads: number; message: string }[];
  /** Set when the search moved recently enough that its next step may only
   *  be waiting in the queue (a worker that is down or behind). The
   *  server's sentence; shown as-is, as a warning. */
  caution?: string | null;
  /** The server's sentence for this search: when it started, where it
   *  stopped, how many leads it holds. Shown as-is. */
  summary: string;
}

export interface ClearStalledReport {
  strategy_id: string;
  dry_run: boolean;
  /** The searches that were cleared; under a dry run, the ones that would be. */
  cleared: StalledSearch[];
  /** Searches that made progress recently: possibly running, never touched. */
  skipped_running: { batch_id: string; stage: string; last_moved_at: string | null }[];
  leads_deleted: number;
  leads_changed: number;
  can_search_again: boolean;
  message: string;
}

/** Preview (`dryRun` true) or apply the clear of a lead search that stopped
 *  and never finished (docs/features/stuck-lead-search.md). Applying with
 *  nothing to clear is a 409 whose `detail` is the server's sentence. */
export function clearStalledSearch(
  strategyId: string,
  dryRun: boolean,
): Promise<ClearStalledReport> {
  return api(`/strategies/${strategyId}/leads/search/clear-stalled`, {
    method: "POST", body: { dry_run: dryRun },
  });
}

export type PipelineRunState =
  | "done"          // something happened, no step failed, the lead search is fine
  | "no_search"     // something happened, but no new lead search (refused / stuck)
  | "partial"       // something happened AND a step failed
  | "nothing"       // the call worked; nothing happened (the reason is given)
  | "refused"       // 409, or a spending limit: the server's own sentence
  | "rate_limited"  // 429 rate_limit_exceeded
  | "failed";       // the call failed, or a step failed and nothing happened

export const PIPELINE_RUN_STATE_LABEL: Record<PipelineRunState, string> = {
  done: "Done",
  no_search: "Done, but no new lead search",
  partial: "Done, with a failed step",
  nothing: "Nothing happened",
  refused: "Refused",
  rate_limited: "Rate limited",
  failed: "Failed",
};

export interface PipelineRunRow {
  strategyId: string;
  name: string;
  state: PipelineRunState;
  /** The server's summary or refusal sentence; our own words only when the
   *  server sent none (a rate limit, a call that never completed). */
  text: string;
  /** Set when the lead search did not start for a reason a person should
   *  look at, or the running one looks stuck: the server's own sourcing
   *  sentence, shown on its own above the summary. */
  sourcingMessage?: string;
  /** A plain line above a refusal's server sentence, for the known cases. */
  hint?: string;
  /** Set when the server named something the person can press for this row
   *  (`sourcing_action`). Only the values this page has a control for. */
  action?: "clear_stalled";
}

/** The row's text with the lead-search sentence taken out, for a row that
 *  shows that sentence on its own above it: the server's `summary` repeats
 *  it, and reading the same paragraph twice hides the rest. `row.text` itself
 *  stays the whole summary (a toast shows only that). */
export function textBesideSourcing(row: PipelineRunRow): string {
  if (!row.sourcingMessage || !row.text.includes(row.sourcingMessage)) return row.text;
  const rest = row.text.replace(row.sourcingMessage, "").replace(/\s+/g, " ").trim();
  // "Nothing happened:" with nothing after it: the sentence above is the reason.
  if (rest === "" || rest.endsWith(":")) return "";
  return rest;
}

/** The strategy fields a row is built from. `status` and `campaign_state`
 *  are what GET /strategies returned (strategy_read.list_owned); absent on an
 *  older server, in which case no plain line is offered. */
export type PipelineRunStrategy =
  Pick<StrategyOut, "id" | "product_name"> & { status?: string; campaign_state?: string | null };

/** Did anything actually happen for this strategy? Only these are counted as
 *  "ran" in the overall message. */
export function somethingHappened(row: PipelineRunRow): boolean {
  return row.state === "done" || row.state === "partial" || row.state === "no_search";
}

/** Should a person read this row? Everything except a clean run and a plain
 *  "nothing to do" -- and those too, when the lead search needs a look. */
export function needsAttention(row: PipelineRunRow): boolean {
  if (row.sourcingMessage) return true;
  return row.state !== "done" && row.state !== "nothing";
}

/** The name a person knows the strategy by: its product's name (GET
 *  /strategies returns `product_name`; a strategy has no name of its own). */
export function strategyDisplayName(strategy: Pick<StrategyOut, "id" | "product_name">): string {
  return strategy.product_name?.trim() || `Strategy ${strategy.id.slice(0, 8)}`;
}

/** The sourcing sentence to put in front of a person, or undefined when the
 *  lead search is fine: it started, or a HEALTHY one is already running.
 *
 *  Keyed on the step's status and the stalled marker only. `sourcing_reason`
 *  is an open set (a spend guard puts its own code there), so an unknown one
 *  is treated like any other refusal and the server's sentence is shown. */
function sourcingProblem(result: PipelineRunResult): string | undefined {
  if (result.sourcing === "started") return undefined;
  // Skipped on purpose for waiting verified leads: not a problem when the run
  // did something; when it did nothing, the summary already says why.
  if (result.sourcing === "skipped") return undefined;
  const stalled = !!result.sourcing_stalled_since;
  if (result.sourcing === "in_flight" && !stalled) return undefined;
  if (typeof result.sourcing_message === "string" && result.sourcing_message.trim()) {
    return result.sourcing_message;
  }
  // The server gave no sentence. Say what is known rather than nothing.
  if (stalled) return "The lead search listed as running looks stuck.";
  return result.sourcing_reason
    ? `No new lead search was started (reason code: ${result.sourcing_reason}).`
    : "No new lead search was started, and the server did not say why.";
}

export function rowFromResult(
  strategy: PipelineRunStrategy,
  result: PipelineRunResult,
): PipelineRunRow {
  const base = { strategyId: strategy.id, name: strategyDisplayName(strategy) };
  if (typeof result?.summary !== "string" || typeof result.nothing_happened !== "boolean") {
    // An answer without the result fields (a server older than this page):
    // what happened is not known, so it is not reported as run.
    return {
      ...base, state: "failed",
      text: "The server answered without saying what happened, so this run is not confirmed.",
    };
  }
  const stepFailed = result.ok === false;
  const sourcingMessage = sourcingProblem(result);
  let state: PipelineRunState;
  if (result.nothing_happened) state = stepFailed ? "failed" : "nothing";
  else if (stepFailed) state = "partial";
  // One due message handed over does not make a refused or stuck lead search
  // a clean run: `nothing_happened` is false, and the row must not be green.
  else state = sourcingMessage ? "no_search" : "done";
  return {
    ...base, state, text: result.summary,
    ...(sourcingMessage ? { sourcingMessage } : {}),
    ...(result.sourcing_action === "clear_stalled" ? { action: "clear_stalled" as const } : {}),
  };
}

/** The plain line for a 409, chosen from the strategy's own state as the
 *  server listed it -- the 409 body is one sentence with no code
 *  (app/api/strategies.py run_outbound raises `detail=<str>`), and that
 *  sentence is never parsed. Same order as `pipeline_run.refusal`: status
 *  first, then the campaign state. Undefined when the state is not known. */
function refusalHint(strategy: PipelineRunStrategy): string | undefined {
  if (strategy.status !== undefined && strategy.status !== "verified") {
    return "This campaign's strategy research is not finished and approved yet, so the "
      + "pipeline cannot run for it. Open the strategy to see where it is.";
  }
  const state = strategy.campaign_state;
  if (strategy.status === "verified" && state && state !== "active") {
    return state === "stopped"
      ? "This campaign was stopped, so the pipeline did not run for it."
      : "This campaign is paused, so the pipeline did not run for it. Resume it on the "
        + "Campaigns page, then run the pipeline again.";
  }
  return undefined;
}

/** "in about 12 minutes"; for a short wait, seconds. */
function waitText(seconds: number): string {
  if (seconds < 90) return `in about ${Math.max(1, Math.round(seconds))} seconds`;
  const minutes = Math.ceil(seconds / 60);
  return `in about ${minutes} minutes`;
}

export function rowFromError(
  strategy: PipelineRunStrategy,
  error: unknown,
): PipelineRunRow {
  const base = { strategyId: strategy.id, name: strategyDisplayName(strategy) };
  if (!(error instanceof ApiError)) {
    return {
      ...base, state: "failed",
      text: "The request did not complete. Check your connection. It is not known "
        + "whether this run started.",
    };
  }
  if (error.status === 409) {
    // Not verified, or the campaign is paused: the server's own words, with
    // a plain line above them when the strategy's state says which it is.
    const hint = refusalHint(strategy);
    return { ...base, state: "refused", text: error.detail, ...(hint ? { hint } : {}) };
  }
  if (error.status === 429) {
    if (error.code !== undefined && SPEND_LIMIT_CODES.includes(error.code) && error.detail) {
      return { ...base, state: "refused", text: error.detail };
    }
    const when = error.retryAfter !== undefined
      ? `Try again ${waitText(error.retryAfter)}.`
      : "Try again later; the server did not say when.";
    return {
      ...base, state: "rate_limited",
      text: `Run Pipeline was used too many times for this strategy in the last hour, `
        + `so nothing was run. ${when}`,
    };
  }
  if (error.status === 404) {
    return {
      ...base, state: "failed",
      text: "This strategy was not found for the account you are working in.",
    };
  }
  return { ...base, state: "failed", text: error.detail || `The server answered ${error.status}.` };
}

/** The overall message after a click: counts only strategies where something
 *  happened, is a success only when every one of them ran cleanly, and says
 *  how many need a person's attention. */
export function overallMessage(
  rows: PipelineRunRow[],
): { message: string; tone: "success" | "info" | "error" } {
  const total = rows.length;
  const happened = rows.filter(somethingHappened).length;
  const clean = rows.filter((r) => r.state === "done" && !needsAttention(r)).length;
  const attention = rows.filter(needsAttention).length;
  const failed = rows.some((r) => r.state === "failed" || r.state === "partial");
  const attentionText = `${attention} ${attention === 1 ? "needs" : "need"} attention`;
  if (happened === 0) {
    return {
      message: `Nothing happened for any of ${total} campaign(s)`
        + (attention ? `: ${attentionText}. ` : ". ")
        + "The reasons are listed on the page.",
      tone: failed ? "error" : "info",
    };
  }
  return {
    message: `Something happened for ${happened} of ${total} campaign(s)`
      + (attention ? `: ${clean} ran, ${attentionText}. ` : ". ")
      + "What each one did is listed on the page.",
    tone: attention === 0 && clean === total ? "success" : failed ? "error" : "info",
  };
}

// --------------------------------------------------------------------------
// A run in progress, shared across the app
// --------------------------------------------------------------------------

/** Run the pipeline for the strategy a person CHOSE, and say what happened.
 *
 *  The one way a surface starts a run (run-pipeline-v2 P1.3; the owner's
 *  words: "I want this workflow in every Run Pipeline Button: when I click
 *  on Run Pipeline ask to select a strategy"). It takes the strategy object
 *  the chooser handed back, not a bare id, so a caller cannot reach
 *  `runPipeline` with an id it made up; a missing id is refused here, before
 *  any request, because `/strategies//run-outbound` must never be posted.
 *
 *  ONE call, never retried. A refusal, a rate limit or a failure comes back
 *  as a row (rowFromError), in the same words on every surface. */
export async function runChosenStrategy(
  strategy: PipelineRunStrategy,
  opts?: { verifiedLeadsFirst?: boolean; source?: string },
): Promise<PipelineRunRow> {
  if (!strategy?.id) {
    throw new Error("No strategy was chosen, so nothing was run.");
  }
  try {
    return rowFromResult(strategy, await runPipeline(strategy.id, opts));
  } catch (err) {
    return rowFromError(strategy, err);
  }
}

/** What the last Run Pipeline click did. Kept in the React Query cache, per
 *  workspace, rather than in component state: the panel links to the Needs
 *  approval tab and coming back must not throw the results away, and the
 *  shell (the workspace switcher) reads `running` from the same entry. */
export interface PipelineRunSnapshot {
  rows: PipelineRunRow[];
  total: number;
  running: boolean;
}

/** The cache key of the active workspace's run. */
export function pipelineRunKey(): [string, string] {
  return ["pipeline-run-results", getActiveWorkspace() ?? "personal"];
}
