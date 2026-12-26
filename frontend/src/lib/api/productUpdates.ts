/** Admin > Product updates (docs/features/product-updates.md). */
import { apiClient } from "./client";

export interface ProductUpdate {
  id: string;
  title: string;
  changed_on: string;
  published_at: string | null;
  sent: number;
  /** The email as plain text, exactly as readers get it. */
  preview: string;
}

export interface ProductUpdateDraft {
  title: string;
  changed_on: string;
  what_changed: string;
  affects: string;
  better: string;
  weaker: string;
  vs_competitors: string | null;
  competitor_source_url: string | null;
}

export const productUpdatesApi = {
  list: () => apiClient.get<{ updates: ProductUpdate[]; audience: number }>(
    "/admin/product-updates"),
  create: (draft: ProductUpdateDraft) =>
    apiClient.post<ProductUpdate>("/admin/product-updates", draft),
  publish: (id: string) => apiClient.post(`/admin/product-updates/${id}/publish`),
  remove: (id: string) => apiClient.delete(`/admin/product-updates/${id}`),
};
