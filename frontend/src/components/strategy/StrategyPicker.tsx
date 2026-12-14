"use client";

/** Pick ONE strategy (run-pipeline-v2 P1.2).
 *
 *  The owner's requirement, verbatim: "when I click on Run Pipeline ask to
 *  select a strategy". This is the asking. It runs nothing itself: it hands
 *  the chosen strategy back and the caller decides what to do with it, so the
 *  same chooser can front any per-strategy action.
 *
 *  Two things it deliberately does NOT do:
 *
 *  1. It does not sum the first page. `listAllStrategies` states the limit
 *     and follows the pages to the end (M-97: a list call with an unstated
 *     limit is not safe to count, which is how the Pipeline page's own lead
 *     counts came to disagree with two other screens). There is no
 *     `.slice(0, N)` here either — the page this replaces capped the list at
 *     five strategies.
 *  2. It does not invent a reason a strategy cannot be run. GET /strategies
 *     carries only the server's own `status` and `campaign_state`
 *     (app/services/strategy_read.py `list_owned`), and those values are
 *     shown as the server spelled them. The authoritative sentence is the
 *     409 detail of POST /strategies/{id}/run-outbound
 *     (app/services/pipeline_run.py `refusal`), which only a real run
 *     produces; the caller shows it then (lib/api/pipelineRun rowFromError).
 *     Which rows are offered mirrors that same function — verified status,
 *     active campaign — so a run is not started that the server would refuse.
 *
 *  P1.3 ("I want this workflow in every Run Pipeline Button"): a surface that
 *  already knows a strategy — its own page, a sequence card — passes
 *  `preselectedId`. That row is listed first and marked; it is NOT chosen.
 *  The person still presses its button, because every button asks. */

import { useQuery } from "@tanstack/react-query";
import { Button } from "@/components/ui/button";
import { Modal } from "@/components/ui/dialog";
import { AsyncState } from "@/components/ui/skeleton";
import { Badge } from "@/components/ui/badge";
import { cn } from "@/lib/utils";
import { STRATEGY_PAGE_SIZE, listAllStrategies } from "@/lib/api/strategies";
import { strategyDisplayName } from "@/lib/api/pipelineRun";
import type { StrategyOut } from "@/lib/api/types";

/** The status app/services/pipeline_run.py `refusal` requires. */
const RUNNABLE_STATUS = "verified";
/** sequence_engine.CAMPAIGN_ACTIVE, the campaign state it requires. */
const RUNNABLE_CAMPAIGN_STATE = "active";

/** Whether the server would let this strategy run, as far as the list says.
 *  A field the list did not carry (an older server) is not treated as a
 *  refusal: the server itself decides, and a 409 is reported as what it is. */
export function isRunnable(strategy: StrategyOut): boolean {
  if (strategy.status !== undefined && strategy.status !== RUNNABLE_STATUS) return false;
  const state = strategy.campaign_state;
  return !(state !== undefined && state !== null && state !== RUNNABLE_CAMPAIGN_STATE);
}

/** Which rows may be chosen, for an action whose precondition is not the
 *  pipeline run's (the strategy page's lead-search card needs a verified
 *  strategy and no particular campaign state). `needs` finishes the sentence
 *  "The server lists this campaign as … ." in the caller's words about its
 *  own action; the listed values stay the server's. */
export interface StrategyRequirement {
  canChoose: (strategy: StrategyOut) => boolean;
  needs: string;
}

const RUN_REQUIREMENT: StrategyRequirement = {
  canChoose: isRunnable,
  needs: `Running the pipeline needs status ${RUNNABLE_STATUS} and campaign_state `
    + `${RUNNABLE_CAMPAIGN_STATE}.`,
};

/** The preselected strategy first, the rest in the server's order. */
function preselectedFirst(strategies: StrategyOut[], preselectedId?: string): StrategyOut[] {
  if (!preselectedId) return strategies;
  const own = strategies.filter((s) => s.id === preselectedId);
  return own.length ? [...own, ...strategies.filter((s) => s.id !== preselectedId)] : strategies;
}

export function StrategyPicker({
  open,
  onClose,
  onChoose,
  title = "Which campaign should run?",
  /** Shown above the list; the caller says what choosing will do. */
  description = "Pick one campaign. Running it can start a paid lead search, so "
    + "nothing runs until you choose.",
  busy = false,
  preselectedId,
  requirement = RUN_REQUIREMENT,
}: {
  open: boolean;
  onClose: () => void;
  onChoose: (strategy: StrategyOut) => void;
  title?: string;
  description?: string;
  /** True while the caller is acting on a choice already made. */
  busy?: boolean;
  /** The strategy the opening surface is about. Marked, never auto-chosen. */
  preselectedId?: string;
  requirement?: StrategyRequirement;
}) {
  const { data, isLoading, error } = useQuery({
    queryKey: ["strategies", "all", STRATEGY_PAGE_SIZE],
    queryFn: () => listAllStrategies(),
    enabled: open,
    retry: false,
  });
  const strategies = preselectedFirst(data ?? [], preselectedId);

  return (
    <Modal open={open} onClose={onClose} title={title} locked={busy}>
      <div className="space-y-3 p-4">
        <p className="text-sm text-muted-foreground">{description}</p>
        {error ? (
          <p role="alert" className="text-sm text-destructive">
            Could not load your campaigns, so nothing was run. Check your
            connection and try again.
          </p>
        ) : (
          <AsyncState
            isLoading={isLoading}
            error={null}
            empty={!strategies.length}
            emptyLabel="No campaigns yet. Create one first, then run the pipeline for it."
          >
            <p className="text-xs text-muted-foreground" data-testid="strategy-picker-count">
              {strategies.length} campaign(s)
            </p>
            <ul className="max-h-80 space-y-2 overflow-y-auto">
              {strategies.map((s) => {
                const runnable = requirement.canChoose(s);
                const preselected = s.id === preselectedId;
                return (
                  <li
                    key={s.id}
                    data-testid={`strategy-option-${s.id}`}
                    aria-current={preselected ? "true" : undefined}
                    className={cn(
                      "flex items-start justify-between gap-3 rounded border border-border p-3",
                      preselected && "border-primary bg-primary/5",
                    )}
                  >
                    <div className="min-w-0 space-y-1">
                      <p className="truncate text-sm font-medium">
                        {strategyDisplayName(s)}
                      </p>
                      {preselected && (
                        <p className="text-xs text-muted-foreground">
                          <Badge tone="accent">This campaign</Badge> You opened this from
                          it. Confirm it, or pick another.
                        </p>
                      )}
                      {/* The server's own words for why it is not runnable.
                          Never a sentence of ours: see the file comment. */}
                      {!runnable && (
                        <p className="text-xs text-muted-foreground">
                          The server lists this campaign as{" "}
                          <Badge tone="warning">status: {s.status}</Badge>{" "}
                          <Badge tone="warning">
                            campaign_state: {s.campaign_state ?? "—"}
                          </Badge>
                          . {requirement.needs}
                        </p>
                      )}
                    </div>
                    <Button
                      size="sm"
                      data-testid={`strategy-choose-${s.id}`}
                      disabled={!runnable || busy}
                      onClick={() => onChoose(s)}
                    >
                      Run this one
                    </Button>
                  </li>
                );
              })}
            </ul>
          </AsyncState>
        )}
        <div className="flex justify-end pt-1">
          <Button variant="outline" size="sm" onClick={onClose} disabled={busy}>
            Cancel
          </Button>
        </div>
      </div>
    </Modal>
  );
}
