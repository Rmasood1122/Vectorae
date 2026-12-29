"use client";

import { Suspense } from "react";
import { useSearchParams } from "next/navigation";

import { OverduePage } from "@/components/overdue/OverduePage";

/** `/overdue?strategy=<id>` shows one campaign. The key starts a new page, and
 *  so an empty selection, when the filter changes. */
function FromAddress() {
  const strategyId = useSearchParams()?.get("strategy") || undefined;
  return <OverduePage key={strategyId ?? ""} strategyId={strategyId} />;
}

// The static export needs useSearchParams inside a Suspense boundary.
export default function Page() {
  return <Suspense fallback={null}><FromAddress /></Suspense>;
}
