"use client";

import { Suspense, useState, useCallback } from "react";
import Link from "next/link";
import { usePathname, useRouter, useSearchParams } from "next/navigation";
import { useQuery } from "@tanstack/react-query";
import { Search, Upload } from "lucide-react";
import { STAGE_LABEL, stageLabel } from "@/lib/plainWords";
import { ApiError } from "@/lib/api/client";
import { listAllLeads, listLeads } from "@/lib/api/leads";
import { strategyDisplayName } from "@/lib/api/pipelineRun";
import { listStrategies } from "@/lib/api/strategies";
import type { LeadOut, LeadStatus } from "@/lib/api/types";
import { Badge, statusTone } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { BulkImportDialog } from "@/components/bulk-import/BulkImportDialog";
import { useQueryClient } from "@tanstack/react-query";

const PAGE_SIZE = 50;

// Wording from lib/plainWords, so a tab here and a column on the Pipeline
// board always say the same thing about the same stage.
// "flagged" is here because the Needs-approval tab links to it
// (/leads?strategy=<id>&status=flagged): the filter a link applies must be
// one the person can see selected, and pick again.
const TAB_STATUSES: LeadStatus[] = ["verified", "flagged", "contacted", "replied",
                                    "meeting_booked", "closed_won", "dropped"];

/** Every real lead status: the keys of the one table that names them all
 *  (lib/plainWords STAGE_LABEL is a Record<LeadStatus, string>, so the
 *  compiler keeps it complete). A `?status=` value is checked against this. */
const LEAD_STATUSES = Object.keys(STAGE_LABEL) as LeadStatus[];

/** `?status=` as a lead status, or undefined for anything else. */
function statusFromQuery(value: string | null): LeadStatus | undefined {
  return LEAD_STATUSES.find((status) => status === value);
}

const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

/** `?strategy=` as a strategy id, or undefined. The value goes into a request
 *  path, so anything that is not shaped like an id is ignored. */
function strategyFromQuery(value: string | null): string | undefined {
  return value && UUID.test(value) ? value : undefined;
}

/** `invalidStrategy`: the link named a campaign with a value that is not an
 *  id. It is ignored (above), and the page says so -- a link that silently
 *  opens every campaign's leads reads as "this campaign has all of these". */
interface Filters { status?: LeadStatus; strategy?: string; invalidStrategy?: boolean }

function filtersFromQuery(params: { get(name: string): string | null }): Filters {
  const rawStrategy = params.get("strategy");
  const strategy = strategyFromQuery(rawStrategy);
  return {
    status: statusFromQuery(params.get("status")),
    strategy,
    ...(rawStrategy && !strategy ? { invalidStrategy: true } : {}),
  };
}

/** The tabs: All, the usual statuses, and -- when the URL names a real status
 *  that has no tab -- that one too, so the filter in force is always shown. */
function statusTabs(current: LeadStatus | undefined) {
  const statuses = current && !TAB_STATUSES.includes(current)
    ? [...TAB_STATUSES, current] : TAB_STATUSES;
  return [
    { label: "All", value: undefined as LeadStatus | undefined },
    ...statuses.map((value) => ({ label: stageLabel(value), value })),
  ];
}

// Static export: a page that reads the query string must do it under a
// Suspense boundary (the same shape as the Inbox page).
export default function LeadsPage() {
  return (
    <Suspense fallback={null}>
      <LeadsView />
    </Suspense>
  );
}

function LeadsView() {
  const queryClient = useQueryClient();
  const router = useRouter();
  const pathname = usePathname();
  const params = useSearchParams();
  // The filters start from the URL (/leads?strategy=<id>&status=<status>)
  // and follow it whenever it changes -- a link, the back button, a reload.
  // Changing a filter here updates the state at once and writes the URL
  // (replace, not push: a filter click is not a page in the history).
  const queryString = params.toString();
  const [appliedQuery, setAppliedQuery] = useState(queryString);
  const [filters, setFilterState] = useState<Filters>(() => filtersFromQuery(params));
  const [search, setSearch] = useState("");
  const [debouncedSearch, setDebouncedSearch] = useState("");
  const [offset, setOffset] = useState(0);
  const [importOpen, setImportOpen] = useState(false);
  if (appliedQuery !== queryString) {
    // The URL changed under the page: adopt it (state derived from a prop,
    // adjusted during render rather than in an effect).
    setAppliedQuery(queryString);
    setFilterState(filtersFromQuery(params));
    setOffset(0);
  }
  const { status: statusFilter, strategy: strategyFilter, invalidStrategy } = filters;

  const setFilters = useCallback((next: Filters) => {
    const query = new URLSearchParams();
    if (next.strategy) query.set("strategy", next.strategy);
    if (next.status) query.set("status", next.status);
    const qs = query.toString();
    setFilterState(next);
    setOffset(0);
    router.replace(qs ? `${pathname}?${qs}` : pathname, { scroll: false });
  }, [router, pathname]);

  const { data: strategies } = useQuery({ queryKey: ["strategies"], queryFn: listStrategies });

  const handleSearchChange = useCallback((e: React.ChangeEvent<HTMLInputElement>) => {
    const val = e.target.value;
    setSearch(val);
    setOffset(0);
    // Simple debounce via timeout
    const t = setTimeout(() => setDebouncedSearch(val), 300);
    return () => clearTimeout(t);
  }, []);

  const { data, isLoading, error } = useQuery({
    queryKey: ["all-leads", strategyFilter ?? null, statusFilter, debouncedSearch, offset],
    queryFn: () =>
      // One strategy's leads come from its own route; GET /leads has no
      // strategy filter. That route has no text search (see the search box).
      strategyFilter
        ? listLeads(strategyFilter, { status: statusFilter, limit: PAGE_SIZE, offset })
        : listAllLeads({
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

      {invalidStrategy && (
        <p role="status" data-testid="leads-invalid-filter"
           className="rounded border border-warning bg-card px-3 py-2 text-sm">
          The campaign filter in this link was not valid, so it was ignored. Leads
          from all campaigns are shown; choose a campaign below to filter.
        </p>
      )}

      <div className="flex flex-wrap items-start gap-3">
        {/* Search bar */}
        <div className="max-w-sm flex-1">
          <div className="relative">
            <Search aria-hidden="true"
                    className="absolute left-2.5 top-2.5 h-4 w-4 text-muted-foreground" />
            <input
              type="text"
              placeholder="Search name, email, company…"
              aria-label="Search leads by name, email or company"
              aria-describedby={strategyFilter ? "leads-search-note" : undefined}
              value={strategyFilter ? "" : search}
              disabled={!!strategyFilter}
              onChange={handleSearchChange}
              className="w-full rounded-md border border-border bg-background py-2 pl-8 pr-3 text-sm focus:outline-none focus:ring-1 focus:ring-primary disabled:cursor-not-allowed disabled:opacity-60"
            />
          </div>
          {strategyFilter && (
            <p id="leads-search-note" className="mt-1 text-xs text-muted-foreground">
              Search covers all campaigns. Choose “All campaigns” to search.
            </p>
          )}
        </div>

        {/* Campaign (strategy) filter */}
        <select
          aria-label="Filter by campaign"
          value={strategyFilter ?? ""}
          onChange={(e) =>
            setFilters({ status: statusFilter, strategy: e.target.value || undefined })}
          className="rounded-md border border-border bg-card px-2 py-2 text-sm"
        >
          <option value="">All campaigns</option>
          {strategies?.map((s) => (
            <option key={s.id} value={s.id}>{strategyDisplayName(s)}</option>
          ))}
          {/* A strategy named in the URL that is not in the list (still
              loading, or not this account's) stays selectable as itself. */}
          {strategyFilter && !strategies?.some((s) => s.id === strategyFilter) && (
            <option value={strategyFilter}>Campaign {strategyFilter.slice(0, 8)}</option>
          )}
        </select>
      </div>

      {/* Status filter tabs */}
      <div className="flex flex-wrap gap-1" role="group" aria-label="Filter by lead status">
        {statusTabs(statusFilter).map((tab) => (
          <button
            key={tab.label}
            type="button"
            aria-pressed={statusFilter === tab.value}
            onClick={() => setFilters({ status: tab.value, strategy: strategyFilter })}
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
            {isLoading ? "Loading…" : error ? "Leads" : `${total.toLocaleString()} lead${total === 1 ? "" : "s"}`}
          </CardTitle>
        </CardHeader>
        <CardContent className="p-0">
          {isLoading ? (
            <div className="p-6 text-center text-sm text-muted-foreground">Loading…</div>
          ) : error ? (
            <div role="alert" className="p-6 text-center text-sm text-destructive">
              Could not load leads: {error instanceof ApiError ? error.detail : "check your connection and try again."}
            </div>
          ) : leads.length === 0 ? (
            <div className="p-6 text-center text-sm text-muted-foreground">
              {debouncedSearch || statusFilter || strategyFilter ? "No leads match your filters." : "No leads yet. Import a CSV or run lead sourcing from a strategy."}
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
