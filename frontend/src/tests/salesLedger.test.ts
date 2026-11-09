import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { billingApi } from "@/lib/api/billing";
import { salesApi } from "@/lib/api/adminSales";
import { CANCEL_REASONS } from "@/components/billing/PlanCard";

let calls: { url: string; init: RequestInit }[] = [];
beforeEach(() => {
  calls = [];
  vi.stubGlobal("fetch", vi.fn(async (url: string, init: RequestInit) => {
    calls.push({ url, init });
    return new Response("{}", { status: 200, headers: { "content-type": "application/json" } });
  }));
});
afterEach(() => { vi.unstubAllGlobals(); });

describe("cancel with an optional reason", () => {
  it("sends the reason the customer picked", async () => {
    await billingApi.cancel({ reason: "too_expensive", comment: "Budget" });
    expect(calls[0].url).toMatch(/\/billing\/cancel$/);
    expect(calls[0].init.method).toBe("POST");
    expect(JSON.parse(calls[0].init.body as string)).toEqual({
      reason: "too_expensive", comment: "Budget" });
  });
  it("still cancels when no reason is given", async () => {
    await billingApi.cancel();
    expect(calls[0].init.method).toBe("POST");
    expect(calls[0].url).toMatch(/\/billing\/cancel$/);
  });
  it("offers the same reason codes the backend accepts", () => {
    expect(CANCEL_REASONS.map(([code]) => code)).toEqual([
      "too_expensive", "not_enough_meetings", "missing_features", "switched_tool",
      "not_needed_now", "technical_issues", "too_complex", "customer_service", "other",
    ]);
  });
});

describe("admin sales wire", () => {
  it("records a payout for one role", async () => {
    await salesApi.addPayout("c1", { role: "closer" });
    expect(calls[0].url).toMatch(/\/admin\/sales\/customers\/c1\/payouts$/);
    expect(calls[0].init.method).toBe("POST");
    expect(JSON.parse(calls[0].init.body as string)).toEqual({ role: "closer" });
  });
  it("adds a salesperson", async () => {
    await salesApi.addRep({ name: "Sara", setter_rate_bp: 1000 });
    expect(calls[0].url).toMatch(/\/admin\/sales\/reps$/);
    expect(JSON.parse(calls[0].init.body as string)).toEqual({ name: "Sara", setter_rate_bp: 1000 });
  });
});
