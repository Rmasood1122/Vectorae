"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import Link from "next/link";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { listLeads, updateLeadStatus, deleteLead, getOptin,
         ALLOWED_TRANSITIONS, canTransition } from "@/lib/api/leads";
import { getAccessTokenSync } from "@/lib/auth-session";
import { BASE, api } from "@/lib/api/client";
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

// Pick the first strategy from a tiny listing query so the kanban works
// without a strategy selector in MVP. A future iteration can scope per-strategy.
function useAllLeads() {
  return useQuery({
    queryKey: ["leads", "all"],
    queryFn: async () => {
      const strats = await fetch(
        // Reuse client.ts's BASE rather than re-deriving the origin here —
        // a second copy of the fallback is a second way to ship localhost.
        `${BASE}/strategies`,
        // Was reading the old, removed localStorage key ("leadpilot.access")
        // — a leftover from before client.ts was fixed to route tokens
        // through auth-session.ts (sessionStorage on web / Preferences on
        // native). This always sent an empty Bearer token in production.
        { headers: { Authorization: `Bearer ${getAccessTokenSync() ?? ""}` } },
      ).then(r => r.json()) as { id: string }[];
      if (!strats.length) return [] as LeadOut[];
      const results = await Promise.all(
        strats.slice(0, 5).map(s =>
          listLeads(s.id).then(r => r.items)
        )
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

function useRunPipeline() {
  const toast = useToast();
  const qc = useQueryClient();
  const [running, setRunning] = useState(false);

  const run = useCallback(async () => {
    setRunning(true);
    try {
      const strats = await fetch(
        `${BASE}/strategies`,
        { headers: { Authorization: `Bearer ${getAccessTokenSync() ?? ""}` } },
      ).then(r => r.json()) as { id: string }[];

      if (!strats.length) {
        toast("No strategies found — create a campaign first", "error");
        return;
      }

      let totalDispatched = 0;
      for (const s of strats) {
        try {
          const result = await api<{
            advance_queued: boolean;
            messages_dispatched_now: number;
          }>(`/strategies/${s.id}/run-outbound`, { method: "POST" });
          totalDispatched += result.messages_dispatched_now ?? 0;
        } catch {
          // skip paused / unverified strategies silently
        }
      }

      toast(
        `Pipeline triggered for ${strats.length} campaign(s). ${totalDispatched} message(s) dispatched now.`,
        "success",
      );
      qc.invalidateQueries({ queryKey: ["leads"] });
    } catch {
      toast("Failed to trigger pipeline", "error");
    } finally {
      setRunning(false);
    }
  }, [toast, qc]);

  return { run, running };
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
  const { run: runPipeline, running: pipelineRunning } = useRunPipeline();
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
            onClick={runPipeline}
            disabled={pipelineRunning}
            aria-busy={pipelineRunning}
          >
            {pipelineRunning ? "Running…" : "Run Pipeline"}
          </Button>
        </div>
      </div>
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