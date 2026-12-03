"use client";

/** Needs approval: everything on the account that waits for a person, in one
 *  place (docs/features/needs-approval-tab.md). Items the server marks with
 *  an `approve` route are approved here, one at a time, through that route;
 *  the rest link to the page that handles them. */
import Link from "next/link";
import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { CheckCircle2, ClipboardList, ExternalLink } from "lucide-react";

import {
  PENDING_CATEGORIES,
  PENDING_CATEGORY_LABELS,
  PENDING_LINK_LABELS,
  pendingApi,
  type PendingCategory,
  type PendingItem,
} from "@/lib/api/pending";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import { AsyncState } from "@/components/ui/skeleton";

const QUERY_KEY = ["pending"] as const;

function PendingCard({ item }: { item: PendingItem }) {
  const qc = useQueryClient();
  const [refusal, setRefusal] = useState<string | null>(null);
  const approve = useMutation({
    mutationFn: () => pendingApi.approve(item),
    onMutate: () => setRefusal(null),
    // The server's own sentence (ApiError.message is its `detail`), never a
    // generic one: it says which rule refused and what to do.
    onError: (e) => setRefusal(e instanceof Error ? e.message : "The approval was refused."),
    // After success AND after a refusal: a refusal usually means the item
    // changed since the list was loaded.
    onSettled: () => qc.invalidateQueries({ queryKey: QUERY_KEY }),
  });

  return (
    <Card className="mb-3">
      <CardContent className="pt-4 pb-4 flex items-start gap-3">
        <div className="flex-1 min-w-0">
          <p className="font-medium text-sm leading-snug">{item.title}</p>
          {item.detail && (
            <p className="text-xs text-muted-foreground mt-0.5">{item.detail}</p>
          )}
          {/* A held message is read before it is approved: the words the
              approval would send, as the server snapshotted them. */}
          {(item.subject || item.body_excerpt) && (
            <blockquote
              aria-label="Message to approve"
              className="mt-2 rounded border border-border bg-muted px-3 py-2 text-xs"
            >
              {item.subject && <p className="font-medium">{item.subject}</p>}
              {item.body_excerpt && (
                <p className="mt-1 whitespace-pre-wrap text-muted-foreground">
                  {item.body_excerpt}
                  {item.body_truncated && "…"}
                </p>
              )}
              {item.body_truncated && (
                <p className="mt-1 text-muted-foreground">
                  This is the start of the message. Open it to read all of it.
                </p>
              )}
            </blockquote>
          )}
          {item.approve_blocked && (
            <p className="text-xs text-muted-foreground mt-1">{item.approve_blocked}</p>
          )}
          {refusal && (
            <p role="alert" className="text-xs text-destructive mt-1">
              {refusal}
            </p>
          )}
        </div>
        <div className="flex shrink-0 flex-col items-end gap-2">
          {item.approve && (
            <Button
              size="sm"
              onClick={() => approve.mutate()}
              disabled={approve.isPending}
              aria-label={`Approve: ${item.title}`}
            >
              {approve.isPending ? "Approving…" : "Approve"}
            </Button>
          )}
          <Link
            href={item.action_url}
            className="inline-flex items-center gap-1 text-xs font-medium underline underline-offset-2"
          >
            {PENDING_LINK_LABELS[item.category]}
            <ExternalLink className="h-3 w-3" aria-hidden="true" />
          </Link>
        </div>
      </CardContent>
    </Card>
  );
}

export default function PendingPage() {
  const { data, isLoading, error } = useQuery({
    queryKey: QUERY_KEY,
    queryFn: pendingApi.list,
    refetchInterval: 5 * 60 * 1000,
  });

  const items = data?.items ?? [];
  const total = data?.summary.total ?? 0;
  const grouped = new Map<PendingCategory, PendingItem[]>();
  for (const item of items) {
    grouped.set(item.category, [...(grouped.get(item.category) ?? []), item]);
  }

  return (
    <div className="max-w-2xl mx-auto px-4 py-6">
      <div className="flex items-center gap-2 mb-6">
        <ClipboardList className="h-5 w-5" aria-hidden="true" />
        <h1 className="text-xl font-semibold">Needs approval</h1>
        {total > 0 && (
          <Badge
            variant="destructive"
            className="ml-1"
            aria-label={`${total} ${total === 1 ? "item needs" : "items need"} you`}
          >
            {total}
          </Badge>
        )}
      </div>

      <AsyncState isLoading={isLoading} error={error}>
        {items.length === 0 ? (
          <div className="flex flex-col items-center gap-3 py-16 text-center text-muted-foreground">
            <CheckCircle2 className="h-12 w-12 text-green-500" aria-hidden="true" />
            <p className="font-medium">Nothing needs your approval</p>
            <p className="text-sm">
              Messages held for review appear here as each one comes due to send.
            </p>
          </div>
        ) : (
          PENDING_CATEGORIES.filter((category) => grouped.get(category)?.length).map((category) => {
            const rows = grouped.get(category) ?? [];
            // The server's total: the list is capped per category.
            const count = data?.summary.by_category[category] ?? rows.length;
            const headingId = `pending-${category}`;
            return (
              <section key={category} className="mb-6" aria-labelledby={headingId}>
                <h2
                  id={headingId}
                  className="text-sm font-semibold text-muted-foreground uppercase tracking-wide mb-2"
                >
                  {PENDING_CATEGORY_LABELS[category]} ({count})
                </h2>
                {rows.map((item) => (
                  <PendingCard key={item.id} item={item} />
                ))}
                {count > rows.length && (
                  <p className="text-xs text-muted-foreground">
                    Showing {rows.length} of {count}. The rest appear as these are handled.
                  </p>
                )}
              </section>
            );
          })
        )}
      </AsyncState>
    </div>
  );
}
