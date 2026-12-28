"use client";

/** What the Why page's sections share: the states of a request, a list of
 *  emails or people with its real total, ticks, and a confirmation. */

import { useState, type ReactNode } from "react";
import Link from "next/link";
import {
  keepPreviousData, useMutation, useQuery, useQueryClient, type UseQueryResult,
} from "@tanstack/react-query";

import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Modal } from "@/components/ui/dialog";
import { AsyncState } from "@/components/ui/skeleton";
import { MAX_TICKED, canExplain, type Page, type WhyRow } from "@/lib/api/why";

export const PAGE_SIZE = 25;
/** 44 px, the smallest comfortable touch target. */
export const TAP = "h-auto min-h-11 whitespace-normal text-sm";

export const num = (n: number) => n.toLocaleString("en-US");
export const count = (n: number, one: string, many = `${one}s`) => `${num(n)} ${n === 1 ? one : many}`;
export const errorText = (error: unknown) =>
  (error instanceof Error && error.message ? error.message : "Something went wrong. Try again.");

export function whenText(iso: string | null): string {
  const at = iso ? new Date(iso) : null;
  if (!at || Number.isNaN(at.getTime())) return "Date not recorded";
  return at.toLocaleString("en-US", { dateStyle: "medium", timeStyle: "short" });
}

export function Alert({ children }: { children: ReactNode }) {
  return (
    <p role="alert" className="break-words rounded border border-destructive p-3 text-sm font-medium">
      {children}
    </p>
  );
}

/** Loading, failed or loaded. A failed request never renders its children, so
 *  nothing here can show a zero that was not counted. */
export function QueryState<T>({ query, children }: {
  query: UseQueryResult<T>;
  children: (data: T) => ReactNode;
}) {
  const retry = (
    <Button type="button" variant="outline" className={TAP} disabled={query.isFetching}
            onClick={() => void query.refetch()}>
      Try again
    </Button>
  );
  if (query.data === undefined) {
    return (
      <div className="space-y-2">
        <AsyncState isLoading={query.isPending} error={query.error}>{null}</AsyncState>
        {query.isError && retry}
      </div>
    );
  }
  return (
    <>
      {query.isError && (
        <div className="mb-3 space-y-2">
          <Alert>This may be out of date. {errorText(query.error)}</Alert>
          {retry}
        </div>
      )}
      {children(query.data)}
    </>
  );
}

/** Anything saved here can move an email between groups, so all of it is read again. */
export function useRefreshWhy() {
  const client = useQueryClient();
  return () => Promise.all([
    client.invalidateQueries({ queryKey: ["why"] }),
    client.invalidateQueries({ queryKey: ["delivery-notices"] }),
  ]);
}

export interface Ticks {
  ids: ReadonlySet<string>;
  toggle: (id: string) => void;
  /** Tick or untick these together. */
  set: (ids: string[], on: boolean) => void;
  clear: () => void;
}

/** Ticked emails. They survive moving to another page of the same list. */
export function useTicks(): Ticks {
  const [ids, setIds] = useState<ReadonlySet<string>>(new Set());
  const set = (which: string[], on: boolean) => setIds((before) => {
    const next = new Set(before);
    for (const id of which) {
      if (!on) next.delete(id);
      else if (next.size < MAX_TICKED) next.add(id);
    }
    return next;
  });
  return { ids, set, toggle: (id) => set([id], !ids.has(id)), clear: () => setIds(new Set()) };
}

export function RowList<T extends WhyRow>({ queryKey, load, label, noun, empty, ticks, extra, action, note }: {
  queryKey: readonly unknown[];
  load: (limit: number, offset: number) => Promise<Page<T>>;
  /** Names the list for a screen reader. */
  label: string;
  noun: [one: string, many: string];
  empty: string;
  /** Given: every row about an email a notice can explain gets a checkbox. */
  ticks?: Ticks;
  extra?: (row: T) => ReactNode;
  action?: (row: T) => ReactNode;
  /** A line above the list that depends on the real total. */
  note?: (total: number) => ReactNode;
}) {
  const [wanted, setOffset] = useState(0);
  const query = useQuery({
    queryKey: [...queryKey, wanted],
    queryFn: async () => {
      const page = await load(PAGE_SIZE, wanted);
      // The last row of the last page was just removed: show the page before.
      if (page.items.length > 0 || page.total === 0 || wanted === 0) return page;
      return load(PAGE_SIZE, Math.floor((page.total - 1) / PAGE_SIZE) * PAGE_SIZE);
    },
    placeholderData: keepPreviousData,
  });

  return (
    <QueryState query={query}>
      {({ total, offset, items }) => {
        const free = items.flatMap((r) => (canExplain(r) && !r.notice_id ? [r.message_id] : []));
        const allTicked = free.length > 0 && free.every((id) => ticks?.ids.has(id));
        return (
          <div className="space-y-2">
            {note?.(total)}
            {ticks && free.length > 1 && (
              <label className="flex min-h-11 items-center gap-3 text-sm font-medium">
                <Checkbox className="h-5 w-5" checked={allTicked}
                          onCheckedChange={(on) => ticks.set(free, on)} />
                Tick all {num(free.length)} on this page
              </label>
            )}
            {total === 0 ? <p className="text-sm">{empty}</p> : (
              <ul aria-label={label} aria-busy={query.isPlaceholderData}
                  className="divide-y divide-border border-y border-border">
                {items.map((row, i) => (
                  <Row key={row.message_id ?? `${row.lead_id}-${i}`} row={row} ticks={ticks}
                       extra={extra?.(row)} action={action?.(row)} />
                ))}
              </ul>
            )}
            {total > 0 && (
              <div className="flex flex-wrap items-center gap-2 text-sm">
                <p aria-live="polite" className="mr-auto">
                  {num(offset + 1)} to {num(offset + items.length)} of {count(total, ...noun)}
                </p>
                {total > PAGE_SIZE && (
                  <>
                    <Button type="button" variant="outline" className={TAP} aria-label={`Earlier page: ${label}`}
                            disabled={offset === 0 || query.isFetching}
                            onClick={() => setOffset(Math.max(0, offset - PAGE_SIZE))}>Back</Button>
                    <Button type="button" variant="outline" className={TAP} aria-label={`Next page: ${label}`}
                            disabled={offset + items.length >= total || query.isFetching}
                            onClick={() => setOffset(offset + PAGE_SIZE)}>Next</Button>
                  </>
                )}
              </div>
            )}
          </div>
        );
      }}
    </QueryState>
  );
}

export const rowName = (row: WhyRow) => row.name || row.email || row.company || "No name recorded";

function Row({ row, ticks, extra, action }: {
  row: WhyRow; ticks?: Ticks; extra?: ReactNode; action?: ReactNode;
}) {
  const id = canExplain(row) ? row.message_id : null;
  return (
    <li className="flex items-start gap-1 py-2">
      {ticks && (id && !row.notice_id ? (
        <label className="-ml-2 flex min-h-11 min-w-11 items-center justify-center">
          <Checkbox className="h-5 w-5" checked={ticks.ids.has(id)} onCheckedChange={() => ticks.toggle(id)}
                    aria-label={`Tick the email to ${rowName(row)}${row.subject ? `: ${row.subject}` : ""}`} />
        </label>
      ) : <span className="-ml-2 min-w-11" />)}
      <div className="flex min-w-0 flex-1 flex-col gap-2 sm:flex-row sm:items-start sm:justify-between">
        <div className="min-w-0 space-y-0.5 py-1 text-sm [overflow-wrap:anywhere]">
          <p>
            <Link href={`/leads/detail?id=${row.lead_id}`} className="font-medium underline underline-offset-2">
              {rowName(row)}
            </Link>
            {row.company && row.name && `, ${row.company}`}
          </p>
          {row.email && row.name && <p>{row.email}</p>}
          {row.subject && <p>Subject: {row.subject}</p>}
          {extra}
          <p className="text-muted-foreground">{whenText(row.when)}</p>
        </div>
        {action && <div className="flex shrink-0 flex-wrap gap-2">{action}</div>}
      </div>
    </li>
  );
}

/** Asks first, stays open while it works, and keeps a refusal on screen. */
export function ConfirmAction({ title, children, label, run, onClose }: {
  title: string;
  children: ReactNode;
  label: string;
  /** Closes the dialog when it resolves. */
  run: () => Promise<unknown>;
  onClose: () => void;
}) {
  const work = useMutation({ mutationFn: run, onSuccess: onClose });
  return (
    <Modal open onClose={onClose} title={title} locked={work.isPending}>
      <div className="space-y-4 text-sm">
        <div className="space-y-2 [overflow-wrap:anywhere]">{children}</div>
        {work.isError && <Alert>{errorText(work.error)}</Alert>}
        <div className="flex flex-wrap justify-end gap-2">
          <Button type="button" variant="outline" className={TAP} disabled={work.isPending} onClick={onClose}>
            Cancel
          </Button>
          <Button type="button" className={TAP} disabled={work.isPending} onClick={() => work.mutate()}>
            {work.isPending ? "Working…" : label}
          </Button>
        </div>
      </div>
    </Modal>
  );
}
