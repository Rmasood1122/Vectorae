"use client";

import { useQuery } from "@tanstack/react-query";
import { apiClient } from "../client";

export interface ImportHistoryItem {
  import_id: string;
  filename: string;
  status: string;
  total_rows: number;
  valid_rows: number;
  failed_rows: number;
  created_leads: number;
  created_at: string;
  import_started_at?: string;
  import_completed_at?: string;
}

export interface ImportHistoryResponse {
  total: number;
  items: ImportHistoryItem[];
}

export function useImportHistory(skip: number = 0, limit: number = 10) {
  return useQuery({
    queryKey: ["bulk-import-history", skip, limit],
    queryFn: async () => {
      const response = await apiClient.get("/bulk-import/jobs", {
        params: { skip, limit },
      });
      return response.data as ImportHistoryResponse;
    },
    staleTime: 30 * 1000, // 30 seconds
  });
}
