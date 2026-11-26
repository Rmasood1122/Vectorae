/** The Pipeline page showed "strategy not found" for a user acting in a
 *  workspace: it listed strategies with a raw fetch that carried no
 *  X-Workspace-Id, then asked for each strategy's leads through api(), which
 *  does carry it -- so the two calls acted as different accounts and every
 *  strategy id came back 404. Every call the page makes must name the same
 *  workspace. */
import { afterEach, describe, expect, it, vi } from "vitest";
import React from "react";
import { render, screen } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";

vi.mock("@/components/ui/toast", () => ({ useToast: () => vi.fn() }));
import { setActiveWorkspace } from "@/lib/workspace";
import PipelinePage from "@/app/(app)/pipeline/page";

afterEach(() => {
  setActiveWorkspace(null);
  vi.unstubAllGlobals();
});

function json(body: unknown) {
  return new Response(JSON.stringify(body), {
    status: 200, headers: { "Content-Type": "application/json" },
  });
}

describe("Pipeline page in a workspace", () => {
  it("lists strategies and their leads as the same workspace", async () => {
    const fetchMock = vi.fn(async (url: string) => {
      if (url.endsWith("/strategies")) return json([{ id: "s1" }]);
      if (url.includes("/strategies/s1/leads")) {
        return json({
          items: [{ id: "l1", full_name: "Ada Example", company: "Example Co",
                    email: "ada@example.com", status: "verified" }],
          total: 1, limit: 50, offset: 0,
        });
      }
      return json({});
    });
    vi.stubGlobal("fetch", fetchMock);
    setActiveWorkspace("ws-1");

    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(<QueryClientProvider client={client}><PipelinePage /></QueryClientProvider>);

    expect(await screen.findByText("1 leads")).toBeInTheDocument();
    const calls = fetchMock.mock.calls as unknown as [string, RequestInit][];
    const strategyCalls = calls.filter(([u]) => u.includes("/strategies"));
    expect(strategyCalls.map(([u]) => u.replace(/^.*\/strategies/, "/strategies")))
      .toEqual(["/strategies", "/strategies/s1/leads"]);
    for (const [, init] of strategyCalls) {
      expect((init.headers as Record<string, string>)["X-Workspace-Id"]).toBe("ws-1");
    }
  });
});
