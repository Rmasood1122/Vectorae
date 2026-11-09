/**
 * Admin > Datasets: the shared business dataset (docs/features/business-dataset.md).
 * An admin imports it once; every pipeline filters it by its own ICP.
 * apiClient returns the parsed body (there is no `.data`).
 */
import { apiClient } from "./client";

export interface Facet {
  value: string;
  count: number;
}

export interface Dataset {
  id: string;
  name: string;
  source_url: string;
  /** importing | ready | failed */
  status: string;
  active: boolean;
  column_mapping: Record<string, string> | null;
  rows_seen: number;
  rows_imported: number;
  rows_skipped: number;
  error: string | null;
  created_at: string | null;
  finished_at: string | null;
  /** Last progress write, to tell a running import from a stalled one. */
  updated_at: string | null;
  /** A failed or unfinished URL import can be continued. */
  resumable: boolean;
  facets?: { industry: Facet[]; state: Facet[]; city: Facet[] };
}

/** The Texas TDLR "All Licenses" SODA2 endpoint, offered as the default. */
export const TDLR_URL = "https://data.texas.gov/resource/7358-krk7.json";

/** An import with no progress for this long is shown as stalled. */
export const STALLED_AFTER_MS = 10 * 60_000;

export const datasetsApi = {
  list: () => apiClient.get<{ items: Dataset[] }>("/admin/datasets"),
  get: (id: string) => apiClient.get<Dataset>(`/admin/datasets/${id}`),
  importFromUrl: (name: string, url: string) =>
    apiClient.post<Dataset & { queued: boolean }>("/admin/datasets", { name, url }),
  upload: (file: File, name: string) => {
    const formData = new FormData();
    formData.append("file", file);
    formData.append("name", name);
    return apiClient.post<Dataset>("/admin/datasets/upload", undefined, { formData });
  },
  resume: (id: string) =>
    apiClient.post<Dataset & { queued: boolean }>(`/admin/datasets/${id}/resume`),
  setActive: (id: string, active: boolean) =>
    apiClient.patch<Dataset>(`/admin/datasets/${id}`, { active }),
  remove: (id: string) => apiClient.delete<void>(`/admin/datasets/${id}`),
};

/** What the status column says, and whether an import looks stuck. */
export function describeStatus(d: Dataset, now: number = Date.now()): {
  label: string;
  stalled: boolean;
} {
  if (d.status === "ready") return { label: d.active ? "Ready" : "Switched off", stalled: false };
  if (d.status === "failed") return { label: "Failed", stalled: false };
  const last = d.updated_at ? Date.parse(d.updated_at) : NaN;
  const stalled = d.status === "importing" && Number.isFinite(last) && now - last > STALLED_AFTER_MS;
  return { label: stalled ? "Stalled" : "Importing…", stalled };
}
