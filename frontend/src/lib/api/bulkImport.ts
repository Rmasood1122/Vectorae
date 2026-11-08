import { apiClient } from "./client";

export interface BulkImportJob {
  import_id: string;
  status: string;
  filename: string;
  validation_complete?: boolean;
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

  const response = await apiClient.post("/bulk-import/upload", formData, {
    headers: {
      "Content-Type": "multipart/form-data",
    },
  });

  return response.data;
}

export async function getPreview(importId: string): Promise<BulkImportPreview> {
  const response = await apiClient.get(`/bulk-import/${importId}/preview`);
  return response.data;
}

export async function confirmImport(importId: string): Promise<BulkImportJob> {
  const response = await apiClient.post(`/bulk-import/${importId}/confirm`);
  return response.data;
}
