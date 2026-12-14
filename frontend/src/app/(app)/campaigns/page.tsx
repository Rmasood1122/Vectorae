"use client";

import { useState } from "react";
import { useSearchParams } from "next/navigation";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { listStrategies } from "@/lib/api/strategies";
import { useCampaign, useSequences } from "@/lib/api/hooks";
import { pauseCampaign, resumeCampaign } from "@/lib/api/campaigns";
import { type PipelineRunRow, type PipelineRunStrategy,
         runChosenStrategy } from "@/lib/api/pipelineRun";
import { useStrategyChoice } from "@/components/strategy/useStrategyChoice";
import type { SequenceOut, StrategyOut } from "@/lib/api/types";
import { AsyncState } from "@/components/ui/skeleton";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Input, Label, Textarea } from "@/components/ui/input";
import { useToast } from "@/components/ui/toast";
import { StrategyCalls } from "@/components/calls/CallHistory";
import { CreateSequenceModal } from "@/components/campaigns/CreateSequenceModal";
import { PipelineRunOutcome } from "@/components/pipeline/PipelineRunPanel";
import { DeleteSequenceDialog } from "@/components/campaigns/DeleteSequenceDialog";
import { SequenceCard } from "@/components/campaigns/SequenceCard";
import { EnrollLeadsModal } from "@/components/campaigns/EnrollLeadsModal";
import { RunPipelineModal } from "@/components/campaigns/RunPipelineModal";
import { FunnelHeatmap } from "@/components/campaigns/FunnelHeatmap";
import { ReengagementPanel } from "@/components/campaigns/ReengagementPanel";
import { SendTimePanel } from "@/components/campaigns/SendTimePanel";
import { TemplatesPanel } from "@/components/campaigns/TemplatesPanel";
import { useAuthStore } from "@/lib/stores/authStore";
import { SentimentTrend } from "@/components/campaigns/SentimentTrend";
import { ReviewQueuePanel } from "@/components/campaigns/ReviewQueuePanel";
import { planHoldNotice } from "@/lib/planHolds";
import { pct } from "@/lib/utils";
import { bounceOverThreshold, bouncePauseText } from "@/lib/campaignBounce";

// --------------------------------------------------------------------------
// Strategy selector
// --------------------------------------------------------------------------
function useStrategyList() {
  return useQuery({ queryKey: ["strategies"], queryFn: listStrategies });
}

// --------------------------------------------------------------------------
// Per-channel stats card
// --------------------------------------------------------------------------
function ChannelCard({ label, stats }: {
  label: string;
  stats: {
    sent_total: number; delivery_rate: number | null; reply_rate: number | null;
    sends_today?: number | null; daily_cap_today?: number | null;
    window_open_count?: number; needs_template_count?: number;
  };
}) {
  return (
    <Card>
      <CardHeader><CardTitle className="text-sm">{label}</CardTitle></CardHeader>
      <CardContent className="grid grid-cols-2 gap-2 text-sm">
        <div>
          <p className="text-xs text-muted-foreground">Sent total</p>
          <p className="font-semibold">{stats.sent_total}</p>
        </div>
        <div>
          <p className="text-xs text-muted-foreground">Delivery</p>
          <p className="font-semibold">{pct(stats.delivery_rate)}</p>
        </div>
        <div>
          <p className="text-xs text-muted-foreground">Reply rate</p>
          <p className="font-semibold">{pct(stats.reply_rate)}</p>
        </div>
        {stats.sends_today != null && (
          <div>
            <p className="text-xs text-muted-foreground">Today / cap</p>
            <p className="font-semibold">{stats.sends_today} / {stats.daily_cap_today ?? "—"}</p>
          </div>
        )}
        {stats.window_open_count != null && (
          <div>
            <p className="text-xs text-muted-foreground">Windows open</p>
            <p className="font-semibold">{stats.window_open_count}</p>
          </div>
        )}
        {stats.needs_template_count != null && stats.needs_template_count > 0 && (
          <div className="col-span-2">
            <Badge tone="warning">{stats.needs_template_count} need template</Badge>
          </div>
        )}
      </CardContent>
    </Card>
  );
}

// --------------------------------------------------------------------------
// Sequence viewer (the card itself lives in components/campaigns/SequenceCard)
// --------------------------------------------------------------------------
function SequencesPanel({ strategyId, strategy }: {
  strategyId: string;
  /** The strategy as GET /strategies listed it: its name, and the status and
   *  campaign state a refusal's plain line is chosen from. */
  strategy?: PipelineRunStrategy;
}) {
  const toast = useToast();
  const qc = useQueryClient();
  const { data, isLoading, error } = useSequences(strategyId);
  // GAP-LV-06: a strategy can end up with several identically-named cadences
  // and no way to remove one. Deleting is permanent, so it is confirmed.
  const [deleting, setDeleting] = useState<SequenceOut | null>(null);
  const [showCreate, setShowCreate] = useState(false);

  // The same call as the Pipeline page's button, for this one strategy:
  // POST /strategies/{id}/run-outbound. It does NOT force a send. It starts a
  // lead search if one is due, enrols new verified leads into the standing
  // sequence, nudges Autopilot and hands over the messages ALREADY due --
  // every send-time check still applies. So it is not called "Send now", and
  // what it did is the server's own summary, worded as the Pipeline page
  // words it (refused / rate limited / failed included). One call, never
  // retried: the route allows 5 an hour and a call can start paid sourcing.
  const [runResult, setRunResult] = useState<{ strategyId: string; row: PipelineRunRow } | null>(null);
  // P1.3 (the owner's words: "I want this workflow in every Run Pipeline
  // Button: when I click on Run Pipeline ask to select a strategy"). The
  // button opens the strategy chooser with THIS strategy marked; the one
  // confirmed there is handed to RunPipelineModal ("Verified leads first"),
  // and its Run makes the call. `strategy` (the page's own row) is no longer
  // a run target by itself: only what the chooser handed back is.
  const [runFor, setRunFor] = useState<PipelineRunStrategy | null>(null);
  const choice = useStrategyChoice({
    preselectedId: strategyId,
    onChosen: (chosen) => setRunFor(chosen),
  });
  const { mutate: runNow, isPending: isRunning } = useMutation({
    mutationFn: ({ target, verifiedLeadsFirst, source }: {
      target: PipelineRunStrategy; verifiedLeadsFirst: boolean; source?: string;
    }): Promise<PipelineRunRow> =>
      runChosenStrategy(target, { verifiedLeadsFirst, source }),
    onSuccess: (row) => {
      setRunResult({ strategyId: row.strategyId, row });
      // Named when it is not the strategy this tab is showing: its result
      // row is not shown here (below), so the toast is where it is said.
      toast(row.strategyId === strategyId ? row.text : `${row.name}: ${row.text}`,
        row.state === "done" ? "success"
        : row.state === "failed" ? "error" : "info");
      qc.invalidateQueries({ queryKey: ["sequences"] });
      qc.invalidateQueries({ queryKey: ["campaign"] });
    },
    // runChosenStrategy only throws when it was handed no strategy.
    onError: (err) => toast(err instanceof Error ? err.message : "Nothing was run.", "error"),
  });
  // A result belongs to the strategy it was run for, not to whichever one is
  // selected afterwards.
  const shownRun = runResult && runResult.strategyId === strategyId ? runResult.row : null;

  // sequence-management-ui: "Activate" and "Enroll Leads" both open the
  // same picker (leaving every lead unchecked enrolls every verified one,
  // which is exactly what "Activate" means for a sequence with no steps
  // enrolled yet).
  const [enrolling, setEnrolling] = useState<SequenceOut | null>(null);
  return (
    <>
      {choice.picker}
      {runFor && (
        <RunPipelineModal
          strategyId={runFor.id}
          onClose={() => setRunFor(null)}
          onRun={(verifiedFirst, source) => {
            const target = runFor;
            setRunFor(null);
            runNow({ target, verifiedLeadsFirst: verifiedFirst, source });
          }}
        />
      )}
      {enrolling && (
        <EnrollLeadsModal
          strategyId={strategyId}
          sequence={enrolling}
          onClose={() => setEnrolling(null)}
        />
      )}
      {showCreate && (
        <CreateSequenceModal
          strategyId={strategyId}
          onClose={() => setShowCreate(false)}
          onSuccess={() => setShowCreate(false)}
        />
      )}
      <AsyncState isLoading={isLoading} error={error}
                  empty={!data?.length}
                  emptyLabel={
                    <div className="space-y-3">
                      <p>No sequences configured.</p>
                      <Button onClick={() => setShowCreate(true)}>
                        + Create sequence
                      </Button>
                    </div>
                  }>
        <div className="mb-3 flex justify-end">
          <Button onClick={() => setShowCreate(true)} variant="outline" size="sm">
            + New sequence
          </Button>
        </div>
        {shownRun && (
          <section aria-label="Pipeline run result" data-testid="campaign-run-result"
                   className="mb-3 flex items-start justify-between gap-3 rounded border border-border bg-card p-3 text-sm">
            <PipelineRunOutcome row={shownRun} />
            <Button variant="outline" size="sm" onClick={() => setRunResult(null)}
                    aria-label="Dismiss pipeline run result">
              Dismiss
            </Button>
          </section>
        )}
        <div className="space-y-2">
        {deleting && (
          <DeleteSequenceDialog
            strategyId={strategyId}
            sequenceId={deleting.id}
            sequenceName={deleting.name}
            open
            onClose={() => setDeleting(null)}
          />
        )}
        {data?.map((seq: SequenceOut) => (
          <SequenceCard
            key={seq.id}
            strategyId={strategyId}
            sequence={seq}
            isRunning={isRunning}
            onRun={choice.ask}
            onEnroll={() => setEnrolling(seq)}
            onDelete={() => setDeleting(seq)}
          />
        ))}
        </div>
      </AsyncState>
    </>
  );
}

// --------------------------------------------------------------------------
// Main page
// --------------------------------------------------------------------------
// "review" is Part 1 Feature 5: messages held for explicit human approval.
// It sits beside the campaign tabs rather than inside a strategy, because a
// held message belongs to the person who has to approve it, not to one
// campaign's dashboard.
const TABS = ["overview", "sequences", "templates", "review", "funnel", "sentiment", "calls"] as const;
type Tab = (typeof TABS)[number];

export default function CampaignsPage() {
  const toast = useToast();
  const qc = useQueryClient();
  const { user } = useAuthStore();
  // Feature Group 3: alerts deep-link here as /campaigns?strategy=<id>&tab=<tab>
  // (the static export cannot serve /campaigns/<id>).
  const params = useSearchParams();
  const initialTab = params.get("tab");
  const [strategyId, setStrategyId] = useState<string>(params.get("strategy") ?? "");
  const [tab, setTab] = useState<Tab>(
    TABS.includes(initialTab as Tab) ? (initialTab as Tab) : "overview",
  );
  const { data: strats } = useStrategyList();
  // The strategy every part of this page acts on: the one picked, else the
  // first listed -- the same one the select shows. The overview query, Pause
  // and Resume used the raw state instead, so with no manual pick (every
  // single-strategy account) the overview never loaded and Pause would have
  // posted to /strategies//campaign/pause.
  const effectiveStratId = strategyId || (strats?.[0]?.id ?? "");
  const effectiveStrategy = strats?.find((s) => s.id === effectiveStratId);
  const { data: campaign, isLoading: camLoading, error: camError } = useCampaign(effectiveStratId);

  const { mutate: pause } = useMutation({
    mutationFn: () => pauseCampaign(effectiveStratId),
    onSuccess: () => { qc.invalidateQueries({ queryKey: ["campaign"] }); toast("Campaign paused", "info"); },
    onError: (e) => toast((e as Error).message, "error"),
  });
  const { mutate: resume } = useMutation({
    mutationFn: () => resumeCampaign(effectiveStratId),
    onSuccess: () => { qc.invalidateQueries({ queryKey: ["campaign"] }); toast("Campaign resumed", "success"); },
    onError: (e) => toast((e as Error).message, "error"),
  });

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center gap-3">
        <h1 className="text-xl font-semibold">Campaigns</h1>
        <select
          className="rounded border border-border bg-card px-2 py-1 text-sm"
          value={effectiveStratId}
          onChange={e => setStrategyId(e.target.value)}
          aria-label="Select strategy"
        >
          <option value="">Select strategy…</option>
          {strats?.map(s => (
            <option key={s.id} value={s.id}>
              {(s as unknown as { product_name?: string }).product_name ?? s.id.slice(0, 8)}
            </option>
          ))}
        </select>
      </div>

      {/* Tabs */}
      <div className="flex gap-2 border-b border-border">
        {TABS.map(t => (
          <button key={t} onClick={() => setTab(t)}
                  className={`pb-2 text-sm font-medium capitalize transition-colors border-b-2 ${
                    tab === t ? "border-primary text-[rgb(var(--primary))]"
                              : "border-transparent text-muted-foreground hover:text-foreground"
                  }`}>
            {t}
          </button>
        ))}
      </div>

      {tab === "overview" && effectiveStratId && (
        <AsyncState isLoading={camLoading} error={camError}
                    empty={!campaign} emptyLabel="No campaign data yet.">
          {campaign && (
            <div className="space-y-4">
              {/* Pause/resume banner */}
              {(campaign.campaign_state === "paused_bounce_rate" ||
                campaign.campaign_state === "paused_manual" ||
                // Feature Group 9: sending domain found on a blocklist.
                campaign.campaign_state === "paused_blacklist") && (
                <div role="alert" className="flex flex-wrap items-center justify-between gap-3 rounded border border-warning bg-card p-4 text-sm">
                  <div>
                    <p className="font-medium">Campaign paused</p>
                    <p className="text-muted-foreground">
                      {campaign.campaign_state === "paused_bounce_rate"
                        ? bouncePauseText(campaign)
                        : campaign.campaign_pause_reason ?? "Manually paused"}
                    </p>
                  </div>
                  <Button onClick={() => resume()} variant="outline">Resume</Button>
                </div>
              )}

              {/* Messages held by the send-time plan check */}
              {planHoldNotice(campaign.plan_holds) && (
                <div role="status" data-testid="plan-hold-notice"
                     className="rounded border border-warning bg-card p-4 text-sm">
                  <p className="font-medium">Some messages are on hold</p>
                  <p className="text-muted-foreground">{planHoldNotice(campaign.plan_holds)}</p>
                </div>
              )}

              {/* Per-channel cards */}
              <div className="grid gap-3 sm:grid-cols-2">
                <ChannelCard label="Gmail" stats={campaign.channels.email} />
                <ChannelCard label="WhatsApp" stats={campaign.channels.whatsapp} />
              </div>

              {/* Aggregate stats */}
              <Card>
                <CardContent className="grid grid-cols-2 gap-3 p-gutter text-sm sm:grid-cols-4">
                  <div>
                    <p className="text-xs text-muted-foreground">Reply rate</p>
                    <p className="font-semibold">{pct(campaign.reply_rate)}</p>
                  </div>
                  <div>
                    <p className="text-xs text-muted-foreground">Bounce rate</p>
                    <p className={`font-semibold ${bounceOverThreshold(campaign) ? "text-destructive" : ""}`}>
                      {pct(campaign.bounce_rate)}
                    </p>
                  </div>
                  <div>
                    <p className="text-xs text-muted-foreground">Meetings</p>
                    <p className="font-semibold">{campaign.meetings_booked ?? "—"}</p>
                  </div>
                  <div>
                    <p className="text-xs text-muted-foreground">Total sent</p>
                    <p className="font-semibold">{campaign.sent_total}</p>
                  </div>
                </CardContent>
              </Card>

              {campaign.campaign_state === "active" && (
                <Button variant="outline" onClick={() => pause()}>Pause campaign</Button>
              )}

              {/* Feature Group 3: per-campaign smart send time. */}
              <SendTimePanel strategyId={effectiveStratId} />

              {/* Feature 5: opt-in post-sequence re-engagement. */}
              <ReengagementPanel strategyId={effectiveStratId} />
            </div>
          )}
        </AsyncState>
      )}

      {tab === "sequences" && effectiveStratId && (
        <SequencesPanel strategyId={effectiveStratId} strategy={effectiveStrategy} />
      )}
      {tab === "templates" && effectiveStratId && (
        <TemplatesPanel strategyId={effectiveStratId}
                        canManage={!!user?.is_admin} />
      )}
      {/* Part 1 Feature 5: the human review queue. Not scoped to a strategy —
          it is everything waiting on THIS user. */}
      {tab === "review" && <ReviewQueuePanel />}
      {/* Feature Group 6: AI call history for every lead in the campaign. */}
      {tab === "calls" && effectiveStratId && (
        <StrategyCalls strategyId={effectiveStratId} />
      )}
      {/* Feature Group 3: where the campaign converts, and how replies feel. */}
      {tab === "funnel" && effectiveStratId && (
        <FunnelHeatmap strategyId={effectiveStratId} />
      )}
      {tab === "sentiment" && effectiveStratId && (
        <SentimentTrend strategyId={effectiveStratId} />
      )}
    </div>
  );
}