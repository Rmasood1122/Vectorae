/** When a session ends, nothing of that account may be left in this tab.
 *
 *  The QueryClient lives in the root layout and its keys do not name an
 *  account (["strategies"], ["leads", "all"], the Run Pipeline results with
 *  gcTime Infinity), and the selected workspace is a localStorage key. A
 *  founder who signs out of one client account and into another in the same
 *  browser was shown the first account's rows. What matters: every way a
 *  session ends -- sign out, a refused refresh, signing in as someone else --
 *  empties the cache and removes the workspace key. */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import React from "react";
import { render } from "@testing-library/react";
import { type QueryClient, useQueryClient } from "@tanstack/react-query";

import { QueryProvider } from "@/components/providers/QueryProvider";
import { clearSession, refreshSession, sessionEpoch } from "@/lib/api/client";
import { login, logout } from "@/lib/api/auth";
import { getActiveWorkspace, setActiveWorkspace } from "@/lib/workspace";

let client: QueryClient;
/** Hands the provider's own QueryClient to the test. */
function Grab({ onClient }: { onClient: (c: QueryClient) => void }) {
  const queryClient = useQueryClient();
  React.useEffect(() => { onClient(queryClient); }, [onClient, queryClient]);
  return null;
}
const keep = (c: QueryClient) => { client = c; };

function json(status: number, body: unknown) {
  return new Response(JSON.stringify(body), {
    status, headers: { "Content-Type": "application/json" },
  });
}

function seed() {
  render(<QueryProvider><Grab onClient={keep} /></QueryProvider>);
  client.setQueryData(["strategies"], [{ id: "s1", product_name: "Account A product" }]);
  client.setQueryData(["leads", "all"], [{ id: "l1" }]);
  client.setQueryData(["pipeline-run-results", "ws-a"], { rows: [], total: 1, running: false });
  setActiveWorkspace("ws-a");
  expect(client.getQueryCache().getAll()).toHaveLength(3);
  expect(window.localStorage.getItem("leadpilot.workspace")).toBe("ws-a");
}

function expectNothingLeft() {
  expect(client.getQueryCache().getAll()).toEqual([]);
  expect(client.getQueryData(["strategies"])).toBeUndefined();
  expect(window.localStorage.getItem("leadpilot.workspace")).toBeNull();
  expect(getActiveWorkspace()).toBeNull();
}

beforeEach(() => {
  window.localStorage.clear();
});

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("ending a session leaves nothing of the account behind", () => {
  it("logout empties the query cache and removes the workspace key", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => new Response(null, { status: 204 })));
    seed();
    await logout();
    expectNothingLeft();
  });

  it("logout does the same when the API is unreachable", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => { throw new TypeError("Failed to fetch"); }));
    seed();
    await logout();
    expectNothingLeft();
  });

  it("a refused token refresh (401) does the same", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => json(401, { detail: "invalid refresh token" })));
    seed();
    expect(await refreshSession()).toBe(false);
    expectNothingLeft();
  });

  it("a refresh that merely failed (5xx) ends nothing", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => json(503, { detail: "unavailable" })));
    seed();
    expect(await refreshSession()).toBe(false);
    expect(client.getQueryCache().getAll()).toHaveLength(3);
    expect(getActiveWorkspace()).toBe("ws-a");
  });

  it("signing in as another account drops the previous account's cache", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => json(200, {
      access_token: "t", expires_in: 900, user: { id: "u2", email: "b@example.com" },
    })));
    seed();
    await login("b@example.com", "pw-for-test-only");
    expectNothingLeft();
  });

  it("the session epoch changes, so multi-request work can tell", () => {
    const before = sessionEpoch();
    clearSession();
    expect(sessionEpoch()).not.toBe(before);
  });
});
