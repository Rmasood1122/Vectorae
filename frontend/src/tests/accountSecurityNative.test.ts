/** The native app has no refresh cookie, so the server cannot tell which
 *  sign-in a request came from unless the body names it. Since the N1 fix
 *  (docs/features/account-security-view.md) both revoke routes refuse a caller
 *  that does not name a LIVE sign-in, so both must carry the token in the app. */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("@/lib/api/client", async () => {
  const actual = await vi.importActual<typeof import("@/lib/api/client")>("@/lib/api/client");
  return { ...actual, usesCookieTransport: () => false };
});
vi.mock("@/lib/auth-session", async () => {
  const actual = await vi.importActual<typeof import("@/lib/auth-session")>("@/lib/auth-session");
  return { ...actual, getRefreshToken: async () => "native-refresh-token" };
});

import { revokeOtherSignIns, revokeSignIn } from "@/lib/api/accountSecurity";

let fetchMock: ReturnType<typeof vi.fn>;

beforeEach(() => {
  fetchMock = vi.fn(async () => new Response(
    JSON.stringify({ status: "revoked", current: false, signed_out: 1, message: "ok" }),
    { status: 200, headers: { "Content-Type": "application/json" } },
  ));
  vi.stubGlobal("fetch", fetchMock);
});

afterEach(() => {
  vi.unstubAllGlobals();
});

function lastInit(): RequestInit {
  return fetchMock.mock.calls[fetchMock.mock.calls.length - 1][1] as RequestInit;
}

describe("account security API client in the native app", () => {
  it("names this device's sign-in when ending one sign-in", async () => {
    await revokeSignIn("3f0c9a50-0000-4000-8000-000000000001");
    const init = lastInit();
    expect(init.method).toBe("DELETE");
    expect(JSON.parse(String(init.body))).toEqual({ refresh_token: "native-refresh-token" });
  });

  it("names this device's sign-in when signing out everywhere else", async () => {
    await revokeOtherSignIns();
    expect(JSON.parse(String(lastInit().body))).toEqual({ refresh_token: "native-refresh-token" });
  });
});
