"use client";

import { useState, useCallback } from "react";
import Link from "next/link";
import { useQuery } from "@tanstack/react-query";
import { Search, Upload } from "lucide-react";
import { stageLabel } from "@/lib/plainWords";
import { listAllLeads } from "@/lib/api/leads";
import type { LeadOut, LeadStatus } from "@/lib/api/types";
import { Badge, statusTone } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { BulkImportDialog } from "@/components/bulk-import/BulkImportDialog";
import { useQueryClient } from "@tanstack/react-query";

const PAGE_SIZE = 50;

// Wording from lib/plainWords, so a tab here and a column on the Pipeline
// board always say the same thing about the same stage.
const STATUS_TABS: Array<{ label: string; value: LeadStatus | undefined }> = [
  { label: "All", value: undefined },
  ...(["verified", "contacted", "replied", "meeting_booked", "closed_won",
       "dropped"] as LeadStatus[]).map((value) => ({
    label: stageLabel(value),
    value,
  })),
];

export default function LeadsPage() {
  const queryClient = useQueryClient();
  const [search, setSearch] = useState("");
  const [debouncedSearch, setDebouncedSearch] = useState("");
  const [statusFilter, setStatusFilter] = useState<LeadStatus | undefined>(undefined);
  const [offset, setOffset] = useState(0);
  const [importOpen, setImportOpen] = useState(false);

  const handleSearchChange = useCallback((e: React.ChangeEvent<HTMLInputElement>) => {
    const val = e.target.value;
    setSearch(val);
    setOffset(0);
    // Simple debounce via timeout
    const t = setTimeout(() => setDebouncedSearch(val), 300);
    return () => clearTimeout(t);
  }, []);

  const { data, isLoading } = useQuery({
    queryKey: ["all-leads", statusFilter, debouncedSearch, offset],
    queryFn: () =>
      listAllLeads({
        status: statusFilter,
        search: debouncedSearch || undefined,
        limit: PAGE_SIZE,
        offset,
      }),
  });

  const leads = data?.items ?? [];
  const total = data?.total ?? 0;
  const totalPages = Math.ceil(total / PAGE_SIZE);
  const currentPage = Math.floor(offset / PAGE_SIZE) + 1;

  return (
    <div className="space-y-4 p-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <h1 className="text-lg font-semibold">Leads</h1>
        <Button size="sm" className="gap-2" onClick={() => setImportOpen(true)}>
          <Upload size={16} />
          Import Leads
        </Button>
      </div>

      {/* Search bar */}
      <div className="relative max-w-sm">
        <Search className="absolute left-2.5 top-2.5 h-4 w-4 text-muted-foreground" />
        <input
          type="text"
          placeholder="Search name, email, company…"
          value={search}
          onChange={handleSearchChange}
          className="w-full rounded-md border border-border bg-background py-2 pl-8 pr-3 text-sm focus:outline-none focus:ring-1 focus:ring-primary"
        />
      </div>

      {/* Status filter tabs */}
      <div className="flex flex-wrap gap-1">
        {STATUS_TABS.map((tab) => (
          <button
            key={tab.label}
            onClick={() => { setStatusFilter(tab.value); setOffset(0); }}
            className={`rounded-full px-3 py-1 text-xs font-medium transition-colors ${
              statusFilter === tab.value
                ? "bg-primary text-primary-foreground"
                : "bg-muted text-muted-foreground hover:bg-muted/80"
            }`}
          >
            {tab.label}
          </button>
        ))}
      </div>

      {/* Results */}
      <Card>
        <CardHeader className="pb-2">
          <CardTitle className="text-sm text-muted-foreground">
            {isLoading ? "Loading…" : `${total.toLocaleString()} lead${total === 1 ? "" : "s"}`}
          </CardTitle>
        </CardHeader>
        <CardContent className="p-0">
          {isLoading ? (
            <div className="p-6 text-center text-sm text-muted-foreground">Loading…</div>
          ) : leads.length === 0 ? (
            <div className="p-6 text-center text-sm text-muted-foreground">
              {debouncedSearch || statusFilter ? "No leads match your filters." : "No leads yet. Import a CSV or run lead sourcing from a strategy."}
            </div>
          ) : (
            <ul className="divide-y">
              {leads.map((lead) => (
                <LeadRow key={lead.id} lead={lead} />
              ))}
            </ul>
          )}
        </CardContent>
      </Card>

      {/* Pagination */}
      {totalPages > 1 && (
        <div className="flex items-center justify-center gap-2 text-sm">
          <Button
            variant="outline"
            size="sm"
            disabled={offset === 0}
            onClick={() => setOffset(Math.max(0, offset - PAGE_SIZE))}
          >
            Previous
          </Button>
          <span className="text-muted-foreground">
            Page {currentPage} of {totalPages}
          </span>
          <Button
            variant="outline"
            size="sm"
            disabled={offset + PAGE_SIZE >= total}
            onClick={() => setOffset(offset + PAGE_SIZE)}
          >
            Next
          </Button>
        </div>
      )}

      {/* Bulk import dialog (no strategyId — imports land without a strategy) */}
      <BulkImportDialog
        open={importOpen}
        onOpenChange={setImportOpen}
        onSuccess={() => {
          queryClient.invalidateQueries({ queryKey: ["all-leads"] });
        }}
      />
    </div>
  );
}

function LeadRow({ lead }: { lead: LeadOut }) {
  return (
    <li>
      <Link
        href={`/leads/detail?id=${lead.id}`}
        className="flex flex-wrap items-center justify-between gap-2 px-4 py-3 hover:bg-muted/50 transition-colors"
      >
        <div className="min-w-0">
          <p className="truncate font-medium text-sm">
            {lead.full_name ?? "Unnamed"}
          </p>
          <p className="truncate text-xs text-muted-foreground">
            {[lead.title, lead.company, lead.email].filter(Boolean).join(" · ")}
          </p>
        </div>
        <Badge tone={statusTone(lead.status)} className="shrink-0 text-xs">
          {lead.status}
        </Badge>
      </Link>
    </li>
  );
}
