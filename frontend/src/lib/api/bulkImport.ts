import { apiClient } from "./client";

export interface BulkImportJob {
  import_id: string;
  status: string;
  filename: string;
  validation_complete?: boolean;
  /** Why the server refused the file (its own parser message), if it did. */
  error?: string | null;
  total_rows?: number;
  valid_rows?: number;
  failed_rows?: number;
}

/** What GET /bulk-import/{id}/preview actually returns. */
interface ServerPreview {
  import_id: string;
  total_count: number;
  valid_count: number;
  error_count: number;
  preview: Array<{
    row_number: number;
    email?: string;
    client_name?: string;
    company?: string;
    status: string;
    error?: string;
  }>;
}

export interface BulkImportPreview {
  import_id: string;
  total_rows: number;
  valid_rows: number;
  invalid_rows: number;
  rows: Array<{
    row_number: number;
    data: Record<string, unknown>;
    status: string;
    error?: string;
  }>;
}

export async function uploadBulkImport(
  file: File,
  strategyId?: string,
): Promise<BulkImportJob> {
  const formData = new FormData();
  formData.append("file", file);
  // Every lead belongs to a strategy: without it the server creates none.
  if (strategyId) formData.append("strategy_id", strategyId);

  // As `formData`, not as a JSON body: passed as `body`, the client
  // JSON-stringified the FormData to "{}" under a boundary-less multipart
  // header, so the server never received a file and every upload failed (422).
  // The browser sets the multipart Content-Type (with its boundary) itself.
  // apiClient returns the parsed body itself -- there is no `.data`.
  return apiClient.post<BulkImportJob>("/bulk-import/upload", undefined, { formData });
}

/** The server's preview in the shape the dialog renders. The two never
 * matched (total_count vs total_rows, preview vs rows), so the dialog read
 * `undefined.slice` and crashed on every upload. */
export function toPreview(data: ServerPreview): BulkImportPreview {
  return {
    import_id: data.import_id,
    total_rows: data.total_count ?? 0,
    valid_rows: data.valid_count ?? 0,
    invalid_rows: data.error_count ?? 0,
    rows: (data.preview ?? []).map((row) => ({
      row_number: row.row_number,
      data: { email: row.email, client_name: row.client_name, company: row.company },
      status: row.status,
      error: row.error || undefined,
    })),
  };
}

export async function getPreview(importId: string): Promise<BulkImportPreview> {
  return toPreview(await apiClient.get<ServerPreview>(`/bulk-import/${importId}/preview`));
}

export async function confirmImport(importId: string): Promise<BulkImportJob> {
  return apiClient.post<BulkImportJob>(`/bulk-import/${importId}/confirm`);
}
