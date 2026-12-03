"use client";

/**
 * QueryProvider — real TanStack Query provider.
 *
 * Was a no-op passthrough shim until M8: M5 pages used plain fetch() via
 * lib/api/client so no QueryClient was wired up. M8 added pages that call
 * useQuery() directly (pipeline, campaigns, settings, admin/*), which
 * crashed at runtime with "No QueryClient set, use QueryClientProvider to
 * set one" because this provider never actually provided one.
 */
import { useEffect, useState, type ReactNode } from "react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { SESSION_ENDED_EVENT } from "@/lib/api/client";

export function QueryProvider({ children }: { children: ReactNode }) {
  // useState ensures one QueryClient per component tree (not per render),
  // and — critically for Next.js App Router — a fresh client per request
  // on the server while staying stable across client re-renders.
  const [queryClient] = useState(
    () =>
      new QueryClient({
        defaultOptions: {
          queries: {
            staleTime: 30_000,
            retry: 1,
            refetchOnWindowFocus: false,
          },
        },
      })
  );

  // This client lives in the root layout, so it outlives a sign-out, and its
  // keys (["strategies"], ["leads", "all"], the Run Pipeline results) do not
  // name an account. When the session ends, every cached row belongs to the
  // account that just left: cancel what is in flight and drop all of it.
  useEffect(() => {
    const drop = () => {
      void queryClient.cancelQueries();
      queryClient.clear();
    };
    window.addEventListener(SESSION_ENDED_EVENT, drop);
    return () => window.removeEventListener(SESSION_ENDED_EVENT, drop);
  }, [queryClient]);

  return (
    <QueryClientProvider client={queryClient}>{children}</QueryClientProvider>
  );
}