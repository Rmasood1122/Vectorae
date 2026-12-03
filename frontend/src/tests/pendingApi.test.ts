/** The Needs approval tab's API module and nav entry.
 *
 *  The category keys are ONE constant shared by the type, the labels and the
 *  page -- the old page typed plural keys the API never sent. They mirror
 *  app/services/pending_items.py CATEGORIES, in the same order. */
import { beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("@/lib/api/client", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/lib/api/client")>();
  return { ...actual, api: vi.fn() };
});

import { api } from "@/lib/api/client";
import {
  PENDING_CATEGORIES,
  PENDING_CATEGORY_LABELS,
  PENDING_LINK_LABELS,
  pendingApi,
  type PendingItem,
} from "@/lib/api/pending";
import { NAV } from "@/components/shell/nav";

const mockedApi = vi.mocked(api);

function item(approve: PendingItem["approve"]): PendingItem {
  return {
    id: "send_approval:2026-12-03:whatsapp",
    category: "send_approval",
    title: "t",
    detail: "d",
    description: "d",
    created_at: null,
    action_url: "/send-approval",
    approve,
  };
}

describe("pending API module", () => {
  beforeEach(() => vi.clearAllMocks());

  it("names exactly the categories the backend emits", () => {
    expect([...PENDING_CATEGORIES]).toEqual([
      "send_approval",
      "send_review",
      "copy_guard_hold",
      "held_message",
      "flagged_lead",
      "reply_draft",
      "sequence_approval",
      "autopilot_hold",
      "mailbox_inactive",
      "inbox_reply",
      "linkedin_task",
    ]);
  });

  it("has a label for every category and no label for anything else", () => {
    expect(Object.keys(PENDING_CATEGORY_LABELS).sort()).toEqual([...PENDING_CATEGORIES].sort());
  });

  it("has a link label for every category", () => {
    expect(Object.keys(PENDING_LINK_LABELS).sort()).toEqual([...PENDING_CATEGORIES].sort());
  });

  it("does not promise that the settings page can switch a mailbox back on", () => {
    // The one mailbox item means "no custom SMTP mailbox is active"; the
    // settings page lists active mailboxes only, so neither label may say
    // "switched off" or "mailbox settings" (needs-approval-tab.md section 3).
    expect(PENDING_CATEGORY_LABELS.mailbox_inactive).toBe("No active SMTP mailbox");
    expect(PENDING_LINK_LABELS.mailbox_inactive).toBe("Open email settings");
  });

  it("lists from GET /pending", async () => {
    mockedApi.mockResolvedValueOnce({ items: [] });
    await pendingApi.list();
    expect(mockedApi).toHaveBeenCalledWith("/pending");
  });

  it("approves through the descriptor's own method, path and body", async () => {
    mockedApi.mockResolvedValueOnce({});
    await pendingApi.approve(
      item({ method: "POST", path: "/send-approval/approve", body: { channels: ["whatsapp"] } }),
    );
    expect(mockedApi).toHaveBeenCalledWith("/send-approval/approve", {
      method: "POST",
      body: { channels: ["whatsapp"] },
    });
  });

  it("refuses to approve an item that has no approve route", async () => {
    await expect(pendingApi.approve(item(null))).rejects.toThrow(
      /cannot be approved here/i,
    );
    expect(mockedApi).not.toHaveBeenCalled();
  });
});

describe("nav", () => {
  it("calls the /pending entry Needs approval", () => {
    expect(NAV.find((n) => n.href === "/pending")?.label).toBe("Needs approval");
  });
});
