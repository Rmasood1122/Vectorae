"use client";

/** "Which campaign is sending mail right now."
 *
 *  One row per campaign from GET /analytics/sending-now, refetched every
 *  SENDING_NOW_REFRESH_MS. The state is the server's, derived from the same
 *  facts the send path reads (docs/features/analytics-overview.md section 3);
 *  this component only words it. A state is always written out -- the badge
 *  colour and icon repeat it, they never carry it alone. */

import Link from "next/link";
import { useQuery } from "@tanstack/react-query";
import { CalendarClock, CircleDashed, Hand, Hourglass, MailX, PauseCircle, Send, ShieldQuestion } from "lucide-react";
import type { LucideIcon } from "lucide-react";

import {
  getSendingNow, SENDING_NOW_REFRESH_MS, type SendingCampaign, type SendingNow, type SendingState,
} from "@/lib/api/analyticsOverview";
import { LateText, NextSendText, WaitingReasons } from "@/components/analytics/QueueFacts";
import { Badge } from "@/components/ui/badge";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Skeleton } from "@/components/ui/skeleton";
import { campaignLabels } from "./CampaignComparisonChart";
import { formatInstant } from "./chartKit";

type Tone = "success" | "primary" | "warning" | "accent" | "default";

export const SENDING_STATES: Record<SendingState, { label: string; tone: Tone; icon: LucideIcon; help: string }> = {
  sending: { label: "Sending", tone: "success", icon: Send,
             help: "A message of this campaign left within the last sending round. "
               + "It does not mean one is leaving this second." },
  // "Queued" is not a promise: the round TRIES the messages, and the send
  // path can still hold each one (docs/features/analytics-overview.md §3).
  queued: { label: "Queued", tone: "primary", icon: Hourglass,
            help: "Messages are due. The next sending round will try them; a mailbox's "
              + "daily limit, the send window or a missing sender can still hold them." },
  waiting_for_approval: { label: "Waiting for approval", tone: "warning", icon: ShieldQuestion,
                          help: "Messages are due and held until today's sending is approved." },
  held: { label: "On hold", tone: "warning", icon: Hand,
          help: "Every message left waits for you to do something first." },
  scheduled: { label: "Scheduled", tone: "accent", icon: CalendarClock,
               help: "Messages are scheduled, none before the next sending round." },
  paused: { label: "Paused", tone: "warning", icon: PauseCircle,
            help: "The campaign is paused or stopped: nothing is sent." },
  idle: { label: "Idle", tone: "default", icon: CircleDashed, help: "Nothing is scheduled." },
};

/** Shown instead of the state when the server says the campaign's queued
 *  mail cannot leave at all (`blocked: "no_sender"`). */
export const NO_SENDER = {
  label: "No sender", tone: "warning" as Tone, icon: MailX,
  help: "Messages are due, but this account has no mailbox that can send email, so the "
    + "next sending round will hold them again. Connect a mailbox to send them.",
};

function StateBadge({ state, blocked }: { state: SendingState; blocked?: string | null }) {
  const meta = blocked === "no_sender" ? NO_SENDER : SENDING_STATES[state] ?? SENDING_STATES.idle;
  const Icon = meta.icon;
  return (
    <Badge tone={meta.tone} title={meta.help} className="gap-1">
      <Icon className="h-3 w-3" aria-hidden="true" />
      {meta.label}
    </Badge>
  );
}

function Row({ campaign, name, data }: { campaign: SendingCampaign; name: string; data: SendingNow }) {
  const format = (iso: string) => formatInstant(iso, data.timezone);
  return (
    <tr className="border-b border-border/40 align-top">
      <th scope="row" className="py-2 pr-3 text-left font-medium">{name}</th>
      <td className="py-2 pr-3"><StateBadge state={campaign.state} blocked={campaign.blocked} /></td>
      <td className="py-2 pr-3">
        {campaign.last_sent_at
          ? formatInstant(campaign.last_sent_at, data.timezone)
          : <span className="text-muted-foreground">None in the last {data.last_sent_lookback_days} days</span>}
      </td>
      <td className="py-2 pr-3 text-right tabular-nums">{campaign.sent_today}</td>
      <td className="py-2 pr-3 text-right tabular-nums">{campaign.due_now}</td>
      <td className="min-w-40 py-2 pr-3">
        <NextSendText queue={campaign} format={format} />
        <LateText queue={campaign} format={format} strategyId={campaign.strategy_id} />
      </td>
      <td className="min-w-48 py-2 pr-3"><WaitingReasons queue={campaign} /></td>
    </tr>
  );
}

export function SendingNowPanel() {
  const { data, error, isLoading, isFetching } = useQuery({
    queryKey: ["analytics", "sending-now"],
    queryFn: () => getSendingNow(),
    refetchInterval: SENDING_NOW_REFRESH_MS,
    staleTime: 0,
  });
  const names = campaignLabels(data?.campaigns ?? []);
  const waiting = data?.campaigns.some((c) => c.waiting_for_approval > 0) ?? false;

  return (
    <Card aria-labelledby="sending-now-title">
      <CardHeader>
        <CardTitle id="sending-now-title" className="text-sm">Sending now</CardTitle>
        <p className="text-xs text-muted-foreground">
          Which campaign is sending mail right now. Mail goes out in rounds
          {data ? `, one every ${data.sweep_minutes} minutes` : ""}; this list refreshes
          every {Math.round(SENDING_NOW_REFRESH_MS / 1000)} seconds.
        </p>
      </CardHeader>
      <CardContent>
        {isLoading && (
          <div role="status" aria-label="Loading" className="space-y-2">
            <Skeleton className="h-6 w-full" /><Skeleton className="h-6 w-full" />
          </div>
        )}
        {error != null && (
          <div role="alert" className="mb-3 rounded border border-destructive/40 p-3 text-sm">
            <p className="font-medium text-destructive">
              {data ? "Could not refresh. The rows below are the last ones loaded." : "Could not load which campaigns are sending."}
            </p>
            <p className="text-muted-foreground">
              {error instanceof Error ? error.message : "Unknown error"}
            </p>
          </div>
        )}
        {data && data.campaigns.length === 0 && (
          <p className="rounded border border-dashed border-border px-4 py-6 text-center text-sm text-muted-foreground">
            No campaigns yet. A campaign appears here once you create a strategy.
          </p>
        )}
        {data && data.campaigns.length > 0 && (
          <>
            {waiting && (
              <p className="mb-3 rounded border border-border bg-muted/40 p-2 text-xs">
                Some messages are due and wait for today&apos;s approval.{" "}
                <Link href="/send-approval" className="font-medium text-[rgb(var(--primary))] underline">
                  Approve today&apos;s sending
                </Link>
              </p>
            )}
            {data.sender_missing && (
              <p role="note" data-testid="sender-missing"
                 className="mb-3 rounded border border-border bg-muted/40 p-2 text-xs">
                <span className="font-medium">{data.sender_missing.title}</span>{" "}
                {data.sender_missing.fix}{" "}
                {data.sender_missing.link && (
                  <Link href={data.sender_missing.link}
                        className="font-medium text-[rgb(var(--primary))] underline">
                    Open mailbox settings
                  </Link>
                )}
              </p>
            )}
            <div className="overflow-x-auto">
              <table className="w-full text-sm" aria-labelledby="sending-now-title">
                <thead>
                  <tr className="border-b border-border text-left text-xs text-muted-foreground">
                    <th scope="col" className="pb-2 pr-3 font-medium">Campaign</th>
                    <th scope="col" className="pb-2 pr-3 font-medium">State</th>
                    <th scope="col" className="pb-2 pr-3 font-medium">Last sent</th>
                    <th scope="col" className="pb-2 pr-3 text-right font-medium">Sent today</th>
                    <th scope="col" className="pb-2 pr-3 text-right font-medium">Due now</th>
                    <th scope="col" className="pb-2 pr-3 font-medium">Next send</th>
                    <th scope="col" className="pb-2 pr-3 font-medium">Also waiting</th>
                  </tr>
                </thead>
                <tbody>
                  {data.campaigns.map((campaign) => (
                    <Row key={campaign.strategy_id} campaign={campaign} data={data}
                         name={names.get(campaign.strategy_id) ?? campaign.name} />
                  ))}
                </tbody>
              </table>
            </div>
            <p className="mt-2 text-xs text-muted-foreground">
              {data.total > data.campaigns.length
                && `Showing ${data.campaigns.length} of ${data.total} campaigns. `}
              Times are in {data.timezone}. As of {formatInstant(data.as_of, data.timezone)}
              {isFetching ? " (refreshing…)" : ""}. &quot;Sent today&quot; counts sent and bounced
              messages since midnight there.
            </p>
          </>
        )}
      </CardContent>
    </Card>
  );
}
