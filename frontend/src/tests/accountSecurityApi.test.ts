/** The Security page's API client (docs/features/account-security-view.md).
 *
 *  Every list call names limit and offset (M-97), and every call goes to
 *  /auth/* with the cookie transport -- the refresh cookie is how the server
 *  knows which sign-in is "this device". */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import {
  listActivity,
  listSignIns,
  revokeOtherSignIns,
  revokeSignIn,
} from "@/lib/api/accountSecurity";

function json(status: number, body: unknown): Response {
  return new Response(JSON.stringify(body), {
    status, headers: { "Content-Type": "application/json" },
  });
}

let fetchMock: ReturnType<typeof vi.fn>;

function lastCall(): { url: string; init: RequestInit } {
  const [url, init] = fetchMock.mock.calls[fetchMock.mock.calls.length - 1];
  return { url: String(url), init: init as RequestInit };
}

beforeEach(() => {
  fetchMock = vi.fn(async () => json(200, { items: [], total: 0, limit: 20, offset: 0 }));
  vi.stubGlobal("fetch", fetchMock);
});

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("account security API client", () => {
  it("lists sign-ins with an explicit limit, offset and filter", async () => {
    await listSignIns({ limit: 20, offset: 40, activeOnly: true });
    const { url, init } = lastCall();
    expect(url).toMatch(/\/auth\/sessions\?limit=20&offset=40&active_only=true$/);
    expect(init.method).toBe("GET");
    expect(init.credentials).toBe("include");
    expect((init.headers as Record<string, string>)["X-Auth-Transport"]).toBe("cookie");
  });

  it("lists activity with an explicit limit and offset", async () => {
    await listActivity({ limit: 20, offset: 0 });
    expect(lastCall().url).toMatch(/\/auth\/activity\?limit=20&offset=0$/);
  });

  it("ends one sign-in by id with DELETE", async () => {
    fetchMock.mockResolvedValueOnce(json(200, { status: "revoked", current: false, message: "ok" }));
    await revokeSignIn("3f0c9a50-0000-4000-8000-000000000001");
    const { url, init } = lastCall();
    expect(url).toMatch(/\/auth\/sessions\/3f0c9a50-0000-4000-8000-000000000001$/);
    expect(init.method).toBe("DELETE");
    expect(init.credentials).toBe("include");
  });

  it("signs out everywhere else with the cookie and no token in the body on the web", async () => {
    fetchMock.mockResolvedValueOnce(json(200, { status: "revoked", signed_out: 1, message: "ok" }));
    await revokeOtherSignIns();
    const { url, init } = lastCall();
    expect(url).toMatch(/\/auth\/sessions\/revoke-others$/);
    expect(init.method).toBe("POST");
    expect(init.credentials).toBe("include");
    expect(String(init.body ?? "")).not.toMatch(/refresh_token/);
  });

  it("surfaces the server's sentence for a structured refusal", async () => {
    fetchMock.mockResolvedValueOnce(json(404, {
      detail: { error: "session_not_found", message: "That sign-in was not found on your account." },
    }));
    await expect(revokeSignIn("3f0c9a50-0000-4000-8000-000000000002")).rejects.toMatchObject({
      status: 404, code: "session_not_found",
      detail: "That sign-in was not found on your account.",
    });
  });
});
