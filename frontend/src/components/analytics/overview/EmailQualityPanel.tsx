"use client";

/** Spam rate, automatic-reply rate, human-reply rate, and what the weekly
 *  pattern job learned. Unknown is shown as unknown: Gmail's rate is a dash
 *  until Google reports one, and a pattern without enough evidence says so. */

import { useQuery } from "@tanstack/react-query";

import {
  getEmailQuality, type EmailQuality, type PatternItem,
} from "@/lib/api/emailQuality";
import { StatTile, formatCount } from "@/components/crm/dashboard/primitives";
import { Badge } from "@/components/ui/badge";
import { AsyncState } from "@/components/ui/skeleton";
import { ratePct } from "./DeliveryMetrics";

const REASONS: Record<string, string> = {
  subject_all_caps: "Subject in capitals",
  subject_fake_reply: "False Re: or Fwd: subject",
  subject_punctuation: "Repeated ! or $ in the subject",
  subject_too_long: "Very long subject",
  subject_emoji: "Emoji in the subject",
  link_shortener: "Shortened link",
  link_disguised: "Disguised link",
  too_many_links: "Too many links",
  invisible_characters: "Invisible characters",
  look_alike_letters: "Look-alike letters",
  spaced_out_word: "Word spelled with spaces",
  shouting: "Words in capitals",
  exclamation_marks: "Too many exclamation marks",
  dollar_run: "Runs of $ signs",
  emoji_heavy: "Many emoji",
  mostly_a_link: "Little more than a link",
};

export function reasonLabel(code: string): string {
  return code.startsWith("phrase:") ? `Phrase “${code.slice(7)}”` : REASONS[code] ?? code;
}

export function patternSummary(p: EmailQuality["patterns"]): string {
  const read = `${formatCount(p.emails)} emails and ${formatCount(p.replies)} human replies read`;
  switch (p.status) {
    case "not_run":
      return "The first weekly reading has not run yet.";
    case "insufficient":
      return `Not enough evidence yet: ${read}. It needs at least ${p.needs.emails} emails `
        + `(${p.mature_days} days old or more) and ${p.needs.replies} human replies. `
        + "Nothing is applied until then.";
    case "no_pattern":
      return `${read}. No pattern makes a clear difference that can be applied, so new emails are `
        + "written as before.";
    case "stale":
      return "The weekly reading has not run for over three weeks, so nothing is applied.";
    case "withdrawn":
      return `${read}. Emails written with the learned patterns got fewer replies than emails `
        + "without them, so they are no longer applied.";
    case "applied":
      return `${read}. New emails follow the patterns marked below; one lead in five is `
        + "written to without them, to measure whether they help.";
  }
}

function PatternRow({ item }: { item: PatternItem }) {
  const verdict = item.action === "prefer" ? "More replies"
    : item.action === "avoid" ? "Fewer replies" : "No clear difference";
  const tone = item.action === "prefer" ? "success"
    : item.action === "avoid" ? "destructive" : "default";
  return (
    <tr className="border-b border-border/40">
      <th scope="row" className="py-1.5 text-left font-medium">{item.label}</th>
      <td className="py-1.5 text-right">{ratePct(item.with_rate)} of {item.with_sent}</td>
      <td className="py-1.5 text-right">{ratePct(item.without_rate)} of {item.without_sent}</td>
      <td className="py-1.5 text-right">
        <Badge tone={tone}>{verdict}</Badge>
        {item.applied && (
          <span className="ml-2 text-xs text-muted-foreground">
            {item.action === "prefer" ? "used" : "removed"} in new emails
          </span>
        )}
      </td>
    </tr>
  );
}

export function EmailQualityPanel({ days, strategyId }: { days: number; strategyId?: string }) {
  const { data, isLoading, error } = useQuery({
    queryKey: ["analytics", "email-quality", days, strategyId ?? ""],
    queryFn: () => getEmailQuality(days, strategyId),
  });

  return (
    <section aria-labelledby="email-quality-heading" className="space-y-3">
      <h2 id="email-quality-heading" className="text-sm font-medium">Spam and replies</h2>
      <AsyncState isLoading={isLoading} error={error}>
        {data && (
          <>
            <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-4">
              <StatTile label="Spam rate (our check)" value={ratePct(data.spam.tagged_rate)}
                        sub={data.spam.enabled
                          ? `${data.spam.tagged} of ${data.spam.checked} emails tagged before `
                            + `sending; ${data.spam.fixed} fixed, ${data.spam.held} held`
                          : "The spam gate is switched off"} />
              <StatTile label="Spam rate (reported by Gmail)"
                        value={data.spam.gmail_reported
                          ? `${(data.spam.gmail_reported.rate * 100).toFixed(2)}%` : "—"}
                        sub={data.spam.gmail_reported
                          ? `${data.spam.gmail_reported.domain}, ${data.spam.gmail_reported.day}`
                          : "Gmail has reported no rate for your domains"} />
              <StatTile label="Automatic reply rate" value={ratePct(data.replies.auto_reply_rate)}
                        sub={`${data.replies.auto_replies} of ${data.replies.people_emailed} `
                          + "people emailed"} />
              <StatTile label="Human reply rate" value={ratePct(data.replies.human_reply_rate)}
                        sub={`${data.replies.human_replies} of ${data.replies.people_emailed} `
                          + "people emailed"} />
            </div>

            {data.spam.top_reasons.length > 0 && (
              <p className="text-sm text-muted-foreground">
                Most common reasons:{" "}
                {data.spam.top_reasons.map((r) => `${reasonLabel(r.code)} (${r.count})`).join(", ")}
              </p>
            )}

            <div className="rounded border border-border p-4">
              <h3 className="text-sm font-medium">
                What gets replies, across all your campaigns
              </h3>
              <p className="mt-1 text-sm text-muted-foreground">
                {data.patterns.enabled ? patternSummary(data.patterns)
                  : "The weekly pattern reading is switched off."}
              </p>
              {data.patterns.items.length > 0 && (
                <div className="mt-3 overflow-x-auto">
                  <table className="w-full text-sm" aria-label="Reply rate by writing pattern">
                    <thead>
                      <tr className="border-b border-border text-muted-foreground">
                        <th scope="col" className="pb-2 text-left">Pattern</th>
                        <th scope="col" className="pb-2 text-right">Reply rate with it</th>
                        <th scope="col" className="pb-2 text-right">Without it</th>
                        <th scope="col" className="pb-2 text-right">Result</th>
                      </tr>
                    </thead>
                    <tbody>
                      {data.patterns.items.map((item) => <PatternRow key={item.key} item={item} />)}
                    </tbody>
                  </table>
                </div>
              )}
              {data.patterns.lift && (
                <p className="mt-2 text-xs text-muted-foreground">
                  With the patterns: {data.patterns.lift.applied.replied} replies to{" "}
                  {data.patterns.lift.applied.sent} emails. Without:{" "}
                  {data.patterns.lift.holdout.replied} to {data.patterns.lift.holdout.sent}.
                </p>
              )}
            </div>
          </>
        )}
      </AsyncState>
    </section>
  );
}
