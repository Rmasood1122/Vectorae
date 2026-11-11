import { api } from "./client";

export interface PendingItem {
  id: string;
  category: "send_approval" | "inbox_replies" | "linkedin_tasks" | "review_items";
  title: string;
  description: string;
  action_url: string | null;
  created_at: string | null;
}

export interface PendingResponse {
  items: PendingItem[];
  generated_at: string;
  summary: {
    total: number;
    by_category: Record<string, number>;
  };
}

export const pendingApi = {
  list: () => api<PendingResponse>("/pending"),
};
