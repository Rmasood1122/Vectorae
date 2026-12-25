"use client";

/** What is waiting for a person: GET /pending, the same list and the same
 *  cache as the Needs approval page. Nothing here decides or sends anything. */

import { useCallback, useMemo, useSyncExternalStore } from "react";
import { useQuery } from "@tanstack/react-query";

import { pendingApi, type PendingItem } from "@/lib/api/pending";
import { SESSION_ENDED_EVENT } from "@/lib/sessionEvents";

export const PENDING_KEY = ["pending"] as const;

/** Items put off with "Later", oldest first. For this visit only: an item put
 *  off goes to the back of the line, it is not hidden or decided. */
let later: readonly string[] = [];
const watchers = new Set<() => void>();
const set = (next: readonly string[]) => { later = next; watchers.forEach((w) => w()); };
if (typeof window !== "undefined") window.addEventListener(SESSION_ENDED_EVENT, () => set([]));
const subscribe = (w: () => void) => { watchers.add(w); return () => { watchers.delete(w); }; };
const NONE: readonly string[] = [];

export function inLine(items: readonly PendingItem[], putOff: readonly string[]): PendingItem[] {
  const place = new Map(putOff.map((id, i) => [id, i + 1]));
  return [...items].sort((a, b) => (place.get(a.id) ?? 0) - (place.get(b.id) ?? 0));
}

export function useNeeds() {
  const query = useQuery({ queryKey: PENDING_KEY, queryFn: pendingApi.list, refetchInterval: 5 * 60_000 });
  const putOff = useSyncExternalStore(subscribe, () => later, () => NONE);
  const items = useMemo(() => inLine(query.data?.items ?? [], putOff), [query.data, putOff]);
  const postpone = useCallback((id: string) => set([...later.filter((x) => x !== id), id]), []);
  return { items, total: query.data?.summary.total ?? 0, isLoading: query.isLoading, error: query.error, postpone };
}

/** "3 things need you" / "All clear". */
export function needsTitle(total: number): string {
  if (total === 0) return "All clear";
  return `${total} ${total === 1 ? "thing needs" : "things need"} you`;
}
