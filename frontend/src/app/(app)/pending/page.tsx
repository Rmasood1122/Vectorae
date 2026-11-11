"use client";

import Link from "next/link";
import { useQuery } from "@tanstack/react-query";
import { CheckCircle2, ClipboardList, ExternalLink, RefreshCw } from "lucide-react";

import { pendingApi, type PendingItem } from "@/lib/api/pending";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { AsyncState } from "@/components/ui/skeleton";

const CATEGORY_LABELS: Record<PendingItem["category"], string> = {
  send_approval: "Send Approval",
  inbox_replies: "Inbox Replies",
  linkedin_tasks: "LinkedIn Tasks",
  review_items: "Review Items",
};

const CATEGORY_COLORS: Record<PendingItem["category"], string> = {
  send_approval: "bg-orange-100 text-orange-800 dark:bg-orange-900/30 dark:text-orange-300",
  inbox_replies: "bg-blue-100 text-blue-800 dark:bg-blue-900/30 dark:text-blue-300",
  linkedin_tasks: "bg-sky-100 text-sky-800 dark:bg-sky-900/30 dark:text-sky-300",
  review_items: "bg-purple-100 text-purple-800 dark:bg-purple-900/30 dark:text-purple-300",
};

function PendingCard({ item }: { item: PendingItem }) {
  return (
    <Card className="mb-3">
      <CardContent className="pt-4 pb-4 flex items-start gap-3">
        <div className="flex-1 min-w-0">
          <div className="flex items-center gap-2 flex-wrap mb-1">
            <span
              className={`text-xs font-medium px-2 py-0.5 rounded-full ${CATEGORY_COLORS[item.category]}`}
            >
              {CATEGORY_LABELS[item.category]}
            </span>
          </div>
          <p className="font-medium text-sm leading-snug">{item.title}</p>
          {item.description && (
            <p className="text-xs text-muted-foreground mt-0.5 line-clamp-2">
              {item.description}
            </p>
          )}
        </div>
        {item.action_url && (
          <Link href={item.action_url}>
            <Button size="sm" variant="outline" className="shrink-0 gap-1">
              Go <ExternalLink className="h-3 w-3" />
            </Button>
          </Link>
        )}
      </CardContent>
    </Card>
  );
}

function relativeAge(iso: string): string {
  const ms = Date.now() - new Date(iso).getTime();
  if (ms < 60_000) return "just now";
  const minutes = Math.floor(ms / 60_000);
  if (minutes < 60) return `${minutes}m ago`;
  const hours = Math.floor(minutes / 60);
  if (hours < 24) return `${hours}h ago`;
  return `${Math.floor(hours / 24)}d ago`;
}

export default function PendingPage() {
  const query = useQuery({
    queryKey: ["pending"],
    queryFn: pendingApi.list,
    refetchInterval: 24 * 60 * 60 * 1000,
  });
  const { data, isLoading, error } = query;

  const items = data?.items ?? [];
  const total = data?.summary.total ?? 0;

  const grouped = items.reduce<Record<string, PendingItem[]>>((acc, item) => {
    if (!acc[item.category]) acc[item.category] = [];
    acc[item.category].push(item);
    return acc;
  }, {});

  return (
    <div className="max-w-2xl mx-auto px-4 py-6">
      <div className="flex items-center gap-2 mb-1">
        <ClipboardList className="h-5 w-5" />
        <h1 className="text-xl font-semibold">Pending</h1>
        {total > 0 && (
          <Badge variant="destructive" className="ml-1">
            {total}
          </Badge>
        )}
        <div className="ml-auto flex items-center gap-2">
          {data?.generated_at && (
            <span className="text-xs text-muted-foreground">
              Updated {relativeAge(data.generated_at)}
            </span>
          )}
          <Button
            size="sm"
            variant="ghost"
            onClick={() => query.refetch()}
            disabled={query.isFetching}
            className="gap-1"
            aria-label="Refresh pending items"
          >
            <RefreshCw className={`h-3 w-3 ${query.isFetching ? "animate-spin" : ""}`} />
            Refresh
          </Button>
        </div>
      </div>
      <p className="text-xs text-muted-foreground mb-6">
        Shows everything only you can do. Refreshes daily — use the button to check now.
      </p>

      <AsyncState isLoading={isLoading} error={error}>
        {items.length === 0 ? (
          <div className="flex flex-col items-center gap-3 py-16 text-center text-muted-foreground">
            <CheckCircle2 className="h-12 w-12 text-green-500" />
            <p className="font-medium">Nothing pending</p>
            <p className="text-sm">Vectorae is running fully automatically.</p>
          </div>
        ) : (
          <>
            {(Object.keys(CATEGORY_LABELS) as PendingItem["category"][])
              .filter((cat) => grouped[cat]?.length)
              .map((cat) => (
                <section key={cat} className="mb-6">
                  <h2 className="text-sm font-semibold text-muted-foreground uppercase tracking-wide mb-2">
                    {CATEGORY_LABELS[cat]} ({grouped[cat].length})
                  </h2>
                  {grouped[cat].map((item) => (
                    <PendingCard key={item.id} item={item} />
                  ))}
                </section>
              ))}
          </>
        )}
      </AsyncState>
    </div>
  );
}
