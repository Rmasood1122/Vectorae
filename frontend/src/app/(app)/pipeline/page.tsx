"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import Link from "next/link";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { listAllLeadsForStrategy, updateLeadStatus, deleteLead, getOptin,
         ALLOWED_TRANSITIONS, canTransition } from "@/lib/api/leads";
import { sessionEpoch } from "@/lib/api/client";
import { type PipelineRunRow, type PipelineRunSnapshot, type PipelineRunStrategy,
         overallMessage, pipelineRunKey,
         rowFromError, rowFromResult, runPipeline } from "@/lib/api/pipelineRun";
import { useLeaveWarningWhileRunning, usePipelineRunSnapshot } from "@/lib/pipelineRunGuard";
import { listStrategies } from "@/lib/api/strategies";
import type { LeadOut, LeadStatus } from "@/lib/api/types";
import { AsyncState } from "@/components/ui/skeleton";
import { Badge, statusTone } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { ConfirmDialog, Modal } from "@/components/ui/dialog";
import { useToast } from "@/components/ui/toast";
import { ScoreBadge } from "@/components/leads/ScoreBadge";
import { FptaBadges } from "@/components/leads/FptaBadges";
import { FunnelView } from "@/components/pipeline/FunnelView";
import { StrategyPicker } from "@/components/strategy/StrategyPicker";
import { PipelineRunPanel } from "@/components/pipeline/PipelineRunPanel";
import { stageHelp, stageLabel } from "@/lib/plainWords";
import { cn } from "@/lib/utils";

// The wording lives in lib/plainWords so this board and the CRM table can
// never say different things about the same stage.
// Feature Group 7. closed_lost / disqualified are exits, like dropped, and
// get no column.
const COLUMN_STAGES: LeadStatus[] = [
  "sourced",
  "enriched",
  "email_found",
  "verified",
  "flagged",
  "contacted",
  "replied",
  "meeting_booked",
  "opportunity",
  "closed_won",
];

const COLUMNS: { status: LeadStatus; label: string; help: string }[] =
  COLUMN_STAGES.map((status) => ({
    status,
    label: stageLabel(status),
    help: stageHelp(status),
  }));

// Every strategy, every lead. A strategy's leads come paginated (the
// backend's default page is 50) -- fetching only the first page, or only
// the first few strategies, silently truncated the board and the funnel to
// whichever leads happened to sort first, so counts here disagreed with the
// Leads page (which asks GET /leads for the real, DB-side total) and with
// the Campaigns page's own per-sequence sent counts. listAllLeadsForStrategy
// follows every page; every strategy is included, not just the first 5.
function useAllLeads() {
  return useQuery({
    queryKey: ["leads", "all"],
    queryFn: async () => {
      // Through api(), never a raw fetch: api() sends the selected workspace's
      // X-Workspace-Id header, and the per-strategy lead calls below do too.
      // A raw fetch listed one account's strategies while listLeads asked as
      // another, so every id came back 404 "strategy not found".
      const strats = await listStrategies();
      if (!strats.length) return [] as LeadOut[];
      const results = await Promise.all(
        strats.map(s => listAllLeadsForStrategy(s.id))
      );
      return results.filter(Boolean).flat();
    },
    refetchInterval: 30_000,
  });
}

function LeadDrawer({ lead, onClose }: { lead: LeadOut; onClose: () => void }) {
  const [confirmDelete, setConfirmDelete] = useState(false);
  const qc = useQueryClient();
  const toast = useToast();
  const { data: optin } = useQuery({
    queryKey: ["optin", lead.id],
    queryFn: () => getOptin(lead.id),
    retry: false,
  });

  async function handleDelete() {
    try {
      await deleteLead(lead.id);
      toast("Lead deleted (GDPR erasure)", "success");
      qc.invalidateQueries({ queryKey: ["leads"] });
      onClose();
    } catch {
      toast("Could not delete lead", "error");
    }
  }

  return (
    <>
      <Modal open onClose={onClose} title={lead.full_name ?? lead.email ?? "Lead"}>
        <div className="space-y-3 text-sm">
          <p><span className="text-muted-foreground">Title:</span> {lead.title ?? "—"}</p>
          <p><span className="text-muted-foreground">Company:</span> {lead.company ?? "—"}</p>
          <p><span className="text-muted-foreground">Email:</span> {lead.email ?? "—"}</p>
          <p><span className="text-muted-foreground">Phone:</span> {lead.phone ?? "—"}</p>
          <p><span className="text-muted-foreground">Status:</span>{" "}
            <Badge tone={statusTone(lead.status)}>{lead.status}</Badge>
          </p>
          <p>
            <span className="text-muted-foreground">WhatsApp opt-in:</span>{" "}
            {optin ? (
              <Badge tone={optin.current_status === "opted_in" ? "success" : "default"}>
                {optin.current_status}
              </Badge>
            ) : (
              lead.whatsapp_opted_in != null ? (
                <Badge tone={lead.whatsapp_opted_in ? "success" : "default"}>
                  {lead.whatsapp_opted_in ? "opted-in" : "not opted-in"}
                </Badge>
              ) : "—"
            )}
          </p>
          {lead.enrichment_json && Object.keys(lead.enrichment_json).length > 0 && (
            <details className="rounded border border-border p-2">
              <summary className="cursor-pointer font-medium">Extra details</summary>
              <pre className="mt-2 max-h-40 overflow-auto text-xs">
                {JSON.stringify(lead.enrichment_json, null, 2)}
              </pre>
            </details>
          )}
          <div className="flex flex-wrap items-center gap-2 pt-2">
            {/* Feature Group 7: the drawer is a glance; the detail page holds
                the Meeting Prep brief and Log Meeting Outcome. */}
            <Link
              href={`/leads/detail?id=${lead.id}`}
              className="inline-flex h-8 items-center rounded border border-border px-3 text-xs font-medium hover:bg-muted"
            >
              Open full lead
            </Link>
            <Button variant="destructive" size="sm"
                    onClick={() => setConfirmDelete(true)}>
              Delete (GDPR erasure)
            </Button>
          </div>
        </div>
      </Modal>
      <ConfirmDialog
        open={confirmDelete}
        onClose={() => setConfirmDelete(false)}
        onConfirm={handleDelete}
        title="Permanently delete lead?"
        body="This erases all personal data for this contact. This action is irreversible."
        confirmLabel="Delete"
      />
    </>
  );
}

function LeadCard({
  lead,
  onDragStart,
  onClick,
}: {
  lead: LeadOut;
  onDragStart: (e: React.DragEvent) => void;
  onClick: () => void;
}) {
  return (
    <Card
      draggable
      onDragStart={onDragStart}
      onClick={onClick}
      className="cursor-pointer hover:shadow-md active:opacity-70"
      role="button"
      tabIndex={0}
      aria-label={`${lead.full_name ?? lead.email}: ${lead.status}`}
      onKeyDown={(e) => e.key === "Enter" && onClick()}
    >
      <CardContent className="p-3 text-sm">
        <div className="flex items-start justify-between gap-2">
          <p className="truncate font-medium">{lead.full_name ?? lead.email}</p>
          {/* Feature Group 1: AI booking likelihood. Unscored leads show
              nothing rather than a misleading zero. */}
          <ScoreBadge score={lead.ai_booking_likelihood} reason={lead.ai_score_reason} compact />
        </div>
        <p className="truncate text-xs text-muted-foreground">{lead.company}</p>
        {/* Part 1 Feature 2: which of the four is weak, on the card itself. */}
        <div className="mt-1"><FptaBadges lead={lead} compact /></div>
      </CardContent>
    </Card>
  );
}

/** Run Pipeline for ONE chosen strategy (run-pipeline-v2 P1.1; the owner's
 *  words: "when I click on Run Pipeline ask to select a strategy").
 *
 *  BEHAVIOUR CHANGE. This used to list the workspace's strategies itself and
 *  call POST /strategies/{id}/run-outbound for every one of them, in turn, on
 *  a single click — each of which can start a paid lead search. The click now
 *  only opens the chooser (StrategyPicker); `run` is called with the strategy
 *  the person picked, and nothing else is touched.
 *
 *  What the click did is kept in the query cache (PipelineRunSnapshot,
 *  lib/api/pipelineRun): the panel links to the Needs approval tab, and
 *  coming back from it must not have thrown the results away (or re-enabled
 *  the button while a run is still going). The shell reads the same entry to
 *  lock the workspace switcher while it runs. A full page reload clears it. */
function useRunPipeline() {
  const toast = useToast();
  const qc = useQueryClient();
  const key = pipelineRunKey();
  const snapshot = usePipelineRunSnapshot();
  const [starting, setStarting] = useState(false);
  const running = starting || !!snapshot?.running;
  // Also set by the shell's workspace switcher; here too, because this page
  // can be rendered without it and the run must be protected either way.
  useLeaveWarningWhileRunning(running);

  /** `strategy` is whatever the chooser handed back: never derived here, so
   *  there is no path from a click to a run without an explicit id. */
  const run = async (strategy: PipelineRunStrategy) => {
    if (!strategy?.id) return;
    if (starting || snapshot?.running) return;
    // The account this run belongs to. If the session ends or is replaced
    // while the call is in flight (sign-out, a refused refresh, another
    // sign-in), its result belongs to nobody who is signed in now.
    const session = sessionEpoch();
    const sessionChanged = () => sessionEpoch() !== session;
    setStarting(true);

    const rows: PipelineRunRow[] = [];
    const publish = (isRunning: boolean) =>
      qc.setQueryData<PipelineRunSnapshot>(key, { rows: [...rows], total: 1, running: isRunning });
    publish(true);
    setStarting(false);

    // ONE call, and NEVER a retry: the route allows 5 calls an hour per
    // strategy and a call can start paid lead sourcing.
    let row: PipelineRunRow;
    try {
      row = rowFromResult(strategy, await runPipeline(strategy.id));
    } catch (err) {
      // Shown as what it is (refused / rate limited / failed), never skipped.
      row = rowFromError(strategy, err);
    }
    if (sessionChanged()) {
      // Nothing of this run is shown to whoever is signed in next; the entry
      // is emptied so the run reads as over.
      qc.setQueryData<PipelineRunSnapshot | null>(key, null);
      return;
    }
    rows.push(row);
    publish(false);

    const { message, tone } = overallMessage(rows);
    toast(message, tone);
    qc.invalidateQueries({ queryKey: ["leads"] });
    qc.invalidateQueries({ queryKey: ["sequences"] });
  };

  const dismiss = () => qc.setQueryData<PipelineRunSnapshot | null>(key, null);

  return { run, running, snapshot, dismiss };
}

type PipelineView = "board" | "funnel";

const VIEW_KEY = "vectorae.pipeline_view";

/** Remembered in this browser. Never throws -- a blocked localStorage must
 *  not stop the page rendering; it just falls back to the board. */
function readView(): PipelineView {
  try {
    return window.localStorage.getItem(VIEW_KEY) === "funnel" ? "funnel" : "board";
  } catch {
    return "board";
  }
}

export default function PipelinePage() {
  const { data: leads, isLoading, error } = useAllLeads();
  const qc = useQueryClient();
  const toast = useToast();
  const dragRef = useRef<{ lead: LeadOut } | null>(null);
  const [draggingOver, setDraggingOver] = useState<LeadStatus | null>(null);
  const [selected, setSelected] = useState<LeadOut | null>(null);
  const { run: runOneStrategy, running: pipelineRunning, snapshot: pipelineRun,
          dismiss: dismissPipelineRun } = useRunPipeline();
  // P1.1: the button asks first. It opens the chooser and runs nothing.
  const [choosingStrategy, setChoosingStrategy] = useState(false);
  // Starts as "board" so the server render and the first client render agree;
  // the remembered choice is applied right after mount.
  const [view, setView] = useState<PipelineView>("board");
  useEffect(() => { setView(readView()); }, []);
  const chooseView = (next: PipelineView) => {
    setView(next);
    try { window.localStorage.setItem(VIEW_KEY, next); } catch { /* not fatal */ }
  };

  const byStatus = useCallback(
    (status: LeadStatus) => (leads ?? []).filter(l => l.status === status),
    [leads],
  );

  async function handleDrop(toStatus: LeadStatus) {
    const fromLead = dragRef.current?.lead;
    setDraggingOver(null);
    if (!fromLead) return;
    if (fromLead.status === toStatus) return;
    if (!canTransition(fromLead.status, toStatus)) {
      toast(`Cannot move from ${fromLead.status} to ${toStatus}`, "error");
      return;
    }
    try {
      await updateLeadStatus(fromLead.id, toStatus);
      qc.invalidateQueries({ queryKey: ["leads"] });
    } catch (err) {
      toast((err as Error).message ?? "Transition rejected", "error");
      qc.invalidateQueries({ queryKey: ["leads"] }); // snap back
    }
  }

  return (
    <div className="space-y-4">
      <div className="flex items-center justify-between">
        <h1 className="text-xl font-semibold">Pipeline</h1>
        <div className="flex items-center gap-3">
          <p className="text-sm text-muted-foreground">{leads?.length ?? "—"} leads</p>
          <div className="flex rounded border border-border" role="group" aria-label="Pipeline view">
            {(["board", "funnel"] as PipelineView[]).map((v) => (
              <button
                key={v}
                type="button"
                onClick={() => { chooseView(v); }}
                aria-pressed={view === v}
                className={cn(
                  "px-2.5 py-1 text-xs capitalize",
                  view === v ? "bg-primary text-primary-foreground" : "text-muted-foreground",
                )}
              >
                {v}
              </button>
            ))}
          </div>
          <Button
            size="sm"
            onClick={() => setChoosingStrategy(true)}
            disabled={pipelineRunning}
            aria-busy={pipelineRunning}
          >
            {pipelineRunning ? "Running…" : "Run Pipeline"}
          </Button>
        </div>
      </div>
      {/* Rendered only while open, like the lead drawer: a <dialog> left
          mounted keeps its contents in the DOM after close. */}
      {choosingStrategy && (
        <StrategyPicker
          open
          onClose={() => setChoosingStrategy(false)}
          onChoose={(strategy) => {
            // Closed first: the run's own panel reports what happened, and
            // the chooser must not sit over it.
            setChoosingStrategy(false);
            void runOneStrategy(strategy);
          }}
        />
      )}
      {pipelineRun && (
        <PipelineRunPanel
          rows={pipelineRun.rows}
          total={pipelineRun.total}
          running={pipelineRun.running}
          onDismiss={dismissPipelineRun}
        />
      )}
      <AsyncState isLoading={isLoading} error={error}
                  empty={!leads?.length}
                  emptyLabel="No leads yet. Source leads from a campaign.">
        {view === "funnel" && <FunnelView leads={leads ?? []} />}
        {/* Horizontal scroll on mobile; full grid on desktop */}
        <div className={cn(
          "flex gap-3 overflow-x-auto pb-4 md:grid md:grid-cols-4 md:overflow-visible lg:grid-cols-8",
          view === "funnel" && "hidden",
        )}>
          {COLUMNS.map(({ status, label }) => {
            const col = byStatus(status);
            const isDragOver = draggingOver === status;
            return (
              <section
                key={status}
                aria-label={`${label} column`}
                className={cn(
                  "flex min-w-[200px] flex-col gap-2 rounded border border-border bg-muted/40 p-2 transition-colors md:min-w-0",
                  isDragOver && "border-primary bg-primary/5",
                )}
                onDragOver={e => { e.preventDefault(); setDraggingOver(status); }}
                onDragLeave={() => setDraggingOver(null)}
                onDrop={() => handleDrop(status)}
              >
                <div className="flex items-center justify-between px-1">
                  <span className="text-xs font-medium text-muted-foreground uppercase tracking-wide">
                    {label}
                  </span>
                  <span className="text-xs text-muted-foreground">{col.length}</span>
                </div>
                {col.map(lead => (
                  <LeadCard
                    key={lead.id}
                    lead={lead}
                    onDragStart={e => {
                      dragRef.current = { lead };
                      e.dataTransfer.effectAllowed = "move";
                    }}
                    onClick={() => setSelected(lead)}
                  />
                ))}
              </section>
            );
          })}
        </div>
      </AsyncState>
      {selected && (
        <LeadDrawer lead={selected} onClose={() => setSelected(null)} />
      )}
    </div>
  );
}