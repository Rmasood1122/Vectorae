/** Run Pipeline: one strategy's run, and how to say what happened
 *  (docs/features/run-pipeline.md; app/services/pipeline_run.py).
 *
 *  The rule this module exists for: a strategy is reported as having run only
 *  when the SERVER says something happened. A refusal, a rate limit, a failed
 *  call and "nothing happened" are each their own state, in words. */

import { ApiError, SPEND_LIMIT_CODES, api } from "./client";
import type { StrategyOut } from "./types";

/** The 202 body of POST /strategies/{id}/run-outbound, as `pipeline_run.run`
 *  builds it. */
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
  /** "started" | "in_flight" | "refused" | "error" */
  sourcing: string;
  sourcing_reason: string | null;
  sourcing_message: string | null;
  sourcing_batch_id?: string | null;
  sourcing_requested_leads?: number | null;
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
  errors: string[];
}

/** One call, never retried here: the route allows 5 an hour per strategy and
 *  a call can start paid lead sourcing. */
export function runPipeline(strategyId: string): Promise<PipelineRunResult> {
  return api(`/strategies/${strategyId}/run-outbound`, { method: "POST" });
}

export type PipelineRunState =
  | "done"          // something happened and no step failed
  | "partial"       // something happened AND a step failed
  | "nothing"       // the call worked; nothing happened (the reason is given)
  | "refused"       // 409, or a spending limit: the server's own sentence
  | "rate_limited"  // 429 rate_limit_exceeded
  | "failed";       // the call failed, or a step failed and nothing happened

export const PIPELINE_RUN_STATE_LABEL: Record<PipelineRunState, string> = {
  done: "Done",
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
}

/** Did anything actually happen for this strategy? Only these are counted as
 *  "ran" in the overall message. */
export function somethingHappened(row: PipelineRunRow): boolean {
  return row.state === "done" || row.state === "partial";
}

/** The name a person knows the strategy by: its product's name (GET
 *  /strategies returns `product_name`; a strategy has no name of its own). */
export function strategyDisplayName(strategy: Pick<StrategyOut, "id" | "product_name">): string {
  return strategy.product_name?.trim() || `Strategy ${strategy.id.slice(0, 8)}`;
}

export function rowFromResult(
  strategy: Pick<StrategyOut, "id" | "product_name">,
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
  let state: PipelineRunState;
  if (result.nothing_happened) state = stepFailed ? "failed" : "nothing";
  else state = stepFailed ? "partial" : "done";
  return { ...base, state, text: result.summary };
}

/** "in about 12 minutes"; for a short wait, seconds. */
function waitText(seconds: number): string {
  if (seconds < 90) return `in about ${Math.max(1, Math.round(seconds))} seconds`;
  const minutes = Math.ceil(seconds / 60);
  return `in about ${minutes} minutes`;
}

export function rowFromError(
  strategy: Pick<StrategyOut, "id" | "product_name">,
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
    // Not verified, or the campaign is paused: the server's own words.
    return { ...base, state: "refused", text: error.detail };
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
 *  happened, and is a success only when every one of them did. */
export function overallMessage(
  rows: PipelineRunRow[],
): { message: string; tone: "success" | "info" | "error" } {
  const total = rows.length;
  const happened = rows.filter(somethingHappened).length;
  const failed = rows.some((r) => r.state === "failed" || r.state === "partial");
  if (happened === 0) {
    return {
      message: `Nothing happened for any of ${total} campaign(s). The reasons are listed on the page.`,
      tone: failed ? "error" : "info",
    };
  }
  const allClean = rows.every((r) => r.state === "done");
  return {
    message: `Something happened for ${happened} of ${total} campaign(s). `
      + "What each one did is listed on the page.",
    tone: allClean ? "success" : failed ? "error" : "info",
  };
}
