/** The 2-step verification API client (docs/features/two-step-verification.md).
 *
 *  What matters here:
 *    * a password that needs a second step saves NO session and ends nobody
 *      else's: login() throws the challenge instead of returning a user;
 *    * the second step saves the session the way a one-step sign-in does, on
 *      the web (cookie transport) and on the native app (body transport);
 *    * nothing secret -- challenge, code, authenticator key, recovery code --
 *      is ever written to localStorage or sessionStorage;
 *    * every call names the route and body the server documents.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const platform = vi.hoisted(() => ({ native: false }));
vi.mock("@/lib/platform", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/lib/platform")>();
  return { ...actual, isNative: () => platform.native };
});

import { login } from "@/lib/api/auth";
import { ApiError, SESSION_ENDED_EVENT, hasSession, clearSession } from "@/lib/api/client";
import { createApiKey } from "@/lib/api/ecosystem";
import { decideConsent } from "@/lib/api/oauth";
import {
  TwoStepRequiredError,
  completeTwoStepLogin,
  confirmSentMethod,
  confirmTotp,
  isChallengeDead,
  needsTwoStepCode,
  regenerateRecoveryCodes,
  removeTwoStepMethod,
  secondsUntil,
  sendActionCode,
  sendLoginCode,
  setPreferredMethod,
  startSentMethod,
  startTotp,
  turnOffTwoStep,
  twoStepErrorText,
  waitWords,
} from "@/lib/api/twoStep";

const CHALLENGE = "challenge-token-for-tests";
const SECRET = "JBSWY3DPEHPK3PXP";
const RECOVERY = "abcd-efgh-jkmn-pqrs";
const CODE = "135790";

function json(status: number, body: unknown): Response {
  return new Response(JSON.stringify(body), {
    status, headers: { "Content-Type": "application/json" },
  });
}

let fetchMock: ReturnType<typeof vi.fn>;

function call(index = -1): { url: string; init: RequestInit; body: Record<string, unknown> } {
  const calls = fetchMock.mock.calls;
  const [url, init] = calls[index < 0 ? calls.length + index : index];
  const raw = (init as RequestInit).body;
  return { url: String(url), init: init as RequestInit,
           body: typeof raw === "string" ? JSON.parse(raw) : {} };
}

function storedText(): string {
  const dump = (store: Storage) =>
    Array.from({ length: store.length }, (_, i) => {
      const key = store.key(i) ?? "";
      return `${key}=${store.getItem(key)}`;
    }).join("\n");
  return `${dump(localStorage)}\n${dump(sessionStorage)}`;
}

beforeEach(() => {
  platform.native = false;
  localStorage.clear();
  sessionStorage.clear();
  clearSession();
  fetchMock = vi.fn(async () => json(200, {}));
  vi.stubGlobal("fetch", fetchMock);
});

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("signing in with 2-step verification on", () => {
  const challenge = {
    two_factor_required: true, challenge: CHALLENGE, methods: ["totp", "email"],
    preferred: "totp",
  };

  it("the password step throws the challenge and creates no session", async () => {
    fetchMock.mockResolvedValueOnce(json(200, challenge));
    const ended = vi.fn();
    window.addEventListener(SESSION_ENDED_EVENT, ended);
    const err = await login("a@example.com", "pw-for-test-only", false).catch((e) => e);
    window.removeEventListener(SESSION_ENDED_EVENT, ended);
    expect(err).toBeInstanceOf(TwoStepRequiredError);
    expect((err as TwoStepRequiredError).challenge.methods).toEqual(["totp", "email"]);
    expect((err as Error).message).not.toContain(CHALLENGE);
    expect(hasSession()).toBe(false);
    expect(ended).not.toHaveBeenCalled();
    expect(call().body).toEqual({
      email: "a@example.com", password: "pw-for-test-only", remember_me: false });
    expect(storedText()).not.toContain(CHALLENGE);
  });

  it("an account without it signs in exactly as before", async () => {
    fetchMock.mockResolvedValueOnce(json(200, {
      access_token: "access-1", expires_in: 900, user: { id: "u1", email: "a@example.com" },
    }));
    const user = await login("a@example.com", "pw-for-test-only");
    expect(user.email).toBe("a@example.com");
    expect(hasSession()).toBe(true);
  });

  it("the second step sends challenge, method and code and saves the session (web)", async () => {
    fetchMock.mockResolvedValueOnce(json(200, {
      access_token: "access-2", expires_in: 900, user: { id: "u1", email: "a@example.com" },
    }));
    const user = await completeTwoStepLogin(CHALLENGE, "totp", CODE);
    const { url, init, body } = call();
    expect(url).toMatch(/\/auth\/login\/2fa$/);
    expect(init.method).toBe("POST");
    expect(body).toEqual({ challenge: CHALLENGE, method: "totp", code: CODE });
    // Cookie transport on the web: the refresh token arrives as an HttpOnly cookie.
    expect(init.credentials).toBe("include");
    expect((init.headers as Record<string, string>)["X-Auth-Transport"]).toBe("cookie");
    expect((init.headers as Record<string, string>).Authorization).toBeUndefined();
    expect(user.id).toBe("u1");
    expect(hasSession()).toBe(true);
    expect(storedText()).not.toContain(CHALLENGE);
    expect(storedText()).not.toContain(CODE);
  });

  it("the native app uses the body transport, not the cookie", async () => {
    platform.native = true;
    fetchMock.mockResolvedValueOnce(json(200, {
      access_token: "access-3", refresh_token: "refresh-3", expires_in: 900,
      user: { id: "u1", email: "a@example.com" },
    }));
    await completeTwoStepLogin(CHALLENGE, "recovery", RECOVERY);
    const { init, body } = call();
    expect(body).toEqual({ challenge: CHALLENGE, method: "recovery", code: RECOVERY });
    expect(init.credentials).toBeUndefined();
    expect((init.headers as Record<string, string>)["X-Auth-Transport"]).toBeUndefined();
    expect(hasSession()).toBe(true);
    expect(storedText()).not.toContain(RECOVERY);
    expect(storedText()).not.toContain(CHALLENGE);
  });

  it("a wrong code saves nothing and keeps the server's sentence and code", async () => {
    fetchMock.mockResolvedValueOnce(json(400, { detail: {
      error: "two_step_code_invalid", message: "That code is not right.", attempts_left: 3 } }));
    const err = await completeTwoStepLogin(CHALLENGE, "totp", "000000").catch((e) => e);
    expect(err).toBeInstanceOf(ApiError);
    expect((err as ApiError).code).toBe("two_step_code_invalid");
    expect(isChallengeDead(err)).toBe(false);
    expect(hasSession()).toBe(false);
  });

  it("a dead challenge and a lockout are recognisable", async () => {
    fetchMock.mockResolvedValueOnce(json(400, { detail: {
      error: "two_step_challenge_invalid", message: "Sign in again." } }));
    expect(isChallengeDead(await completeTwoStepLogin(CHALLENGE, "totp", CODE).catch((e) => e)))
      .toBe(true);
    fetchMock.mockResolvedValueOnce(json(429, { detail: {
      error: "two_step_locked", message: "Too many wrong codes.", retry_after: 600 } }));
    const locked = await completeTwoStepLogin(CHALLENGE, "totp", CODE).catch((e) => e);
    expect(twoStepErrorText(locked, "x")).toBe("Too many wrong codes. (wait 10 minutes)");
  });

  it("asks for a sign-in code for the challenge without an access token", async () => {
    fetchMock.mockResolvedValueOnce(json(200, { status: "sent", method: "sms",
      destination: "+14*******123", expires_at: "x", resend_available_at: "y" }));
    await sendLoginCode(CHALLENGE, "sms");
    const { url, body, init } = call();
    expect(url).toMatch(/\/auth\/login\/2fa\/send$/);
    expect(body).toEqual({ challenge: CHALLENGE, method: "sms" });
    expect((init.headers as Record<string, string>).Authorization).toBeUndefined();
  });
});

describe("enrolment and settings calls", () => {
  it("each call goes to its documented route with its documented body", async () => {
    const proof = { password: "pw-for-test-only", method: "totp" as const, code: CODE };
    const cases: [() => Promise<unknown>, string, string, Record<string, unknown>][] = [
      [() => startTotp("pw-for-test-only"), "POST", "/auth/two-step/totp/start",
        { password: "pw-for-test-only" }],
      [() => confirmTotp(CODE), "POST", "/auth/two-step/totp/confirm", { code: CODE }],
      [() => startSentMethod("email", "pw-for-test-only"), "POST",
        "/auth/two-step/email/start", { password: "pw-for-test-only" }],
      [() => confirmSentMethod("sms", CODE), "POST", "/auth/two-step/sms/confirm",
        { code: CODE }],
      [() => sendActionCode("email"), "POST", "/auth/two-step/code/send", { method: "email" }],
      // Security review H1: the default method is a 2-step setting like the
      // rest, so it carries the password and a current code.
      [() => setPreferredMethod("sms", proof), "PUT", "/auth/two-step/preferred",
        { method: "sms", password: "pw-for-test-only", two_step_method: "totp",
          two_step_code: CODE }],
      // Security review H1: adding a method once 2-step is on sends a factor.
      [() => startTotp("pw-for-test-only", { method: "email", code: CODE }), "POST",
        "/auth/two-step/totp/start",
        { password: "pw-for-test-only", two_step_method: "email", two_step_code: CODE }],
      [() => startSentMethod("sms", "pw-for-test-only", { method: "recovery", code: RECOVERY }),
        "POST", "/auth/two-step/sms/start",
        { password: "pw-for-test-only", two_step_method: "recovery", two_step_code: RECOVERY }],
      [() => regenerateRecoveryCodes(proof), "POST",
        "/auth/two-step/recovery-codes/regenerate", proof],
      [() => removeTwoStepMethod("email", proof), "POST",
        "/auth/two-step/methods/email/disable", proof],
      [() => turnOffTwoStep(proof), "POST", "/auth/two-step/disable", proof],
    ];
    for (const [run, method, path, body] of cases) {
      await run();
      const sent = call();
      expect(sent.url.endsWith(path), path).toBe(true);
      expect(sent.init.method, path).toBe(method);
      expect(sent.body, path).toEqual(body);
    }
    expect(storedText()).not.toContain(CODE);
    expect(storedText()).not.toContain("pw-for-test-only");
  });

  it("the authenticator key and recovery codes are returned and never stored", async () => {
    fetchMock.mockResolvedValueOnce(json(200, { secret: SECRET,
      otpauth_uri: `otpauth://totp/Vectorae:a%40example.com?secret=${SECRET}` }));
    expect((await startTotp("pw-for-test-only")).secret).toBe(SECRET);
    fetchMock.mockResolvedValueOnce(json(200, { status: "enabled", method: "totp",
      recovery_codes: [RECOVERY] }));
    expect((await confirmTotp(CODE)).recovery_codes).toEqual([RECOVERY]);
    expect(storedText()).not.toContain(SECRET);
    expect(storedText()).not.toContain(RECOVERY);
  });

  // Security review M1: switching 2-step on signs out every OTHER sign-in,
  // so the server must be told which one is asking.
  it("the web app names its sign-in with the refresh cookie, not the body", async () => {
    await startTotp("pw-for-test-only");
    const start = call();
    expect(start.body).toEqual({ password: "pw-for-test-only" });
    expect(start.init.credentials).toBe("include");
    expect((start.init.headers as Record<string, string>)["X-Auth-Transport"]).toBe("cookie");
    await confirmTotp(CODE);
    expect(call().init.credentials).toBe("include");
  });

  it("the native app names its sign-in in the body of every enrolment call", async () => {
    platform.native = true;
    const { setSession, clearSession: clearStored } = await import("@/lib/auth-session");
    await setSession({ accessToken: "access-for-test", refreshToken: "refresh-for-test" });
    try {
      const cases: [() => Promise<unknown>, Record<string, unknown>][] = [
        [() => startTotp("pw-for-test-only"),
          { password: "pw-for-test-only", refresh_token: "refresh-for-test" }],
        [() => confirmTotp(CODE), { code: CODE, refresh_token: "refresh-for-test" }],
        [() => startSentMethod("email", "pw-for-test-only"),
          { password: "pw-for-test-only", refresh_token: "refresh-for-test" }],
        [() => confirmSentMethod("email", CODE), { code: CODE, refresh_token: "refresh-for-test" }],
      ];
      for (const [run, body] of cases) {
        await run();
        expect(call().body).toEqual(body);
        expect(call().init.credentials).toBeUndefined();
      }
    } finally {
      await clearStored();
    }
  });
});

describe("step-up on sensitive actions", () => {
  it("an API key request carries the code only when one is given", async () => {
    await createApiKey("Zapier");
    expect(call().body).toEqual({ name: "Zapier" });
    await createApiKey("Zapier", { method: "email", code: CODE });
    expect(call().body).toEqual({ name: "Zapier", two_step_method: "email", two_step_code: CODE });
  });

  it("a connector approval carries the code only when one is given", async () => {
    await decideConsent("req-1", true);
    expect(call().body).toEqual({ approve: true });
    await decideConsent("req-1", true, { method: "totp", code: CODE });
    expect(call().body).toEqual({ approve: true, two_step_method: "totp", two_step_code: CODE });
  });

  it("recognises the refusal that asks for a code", async () => {
    fetchMock.mockResolvedValueOnce(json(403, { detail: {
      error: "two_step_required", message: "Enter a current 2-step verification code.",
      methods: ["totp"], preferred: "totp" } }));
    const err = await createApiKey("Zapier").catch((e) => e);
    expect(needsTwoStepCode(err)).toBe(true);
    expect(needsTwoStepCode(new ApiError(403, "admin privileges required"))).toBe(false);
  });
});

describe("waiting words", () => {
  it("counts down from an ISO time and never goes negative", () => {
    const now = Date.parse("2026-12-01T12:00:00Z");
    expect(secondsUntil("2026-12-01T12:00:45Z", now)).toBe(45);
    expect(secondsUntil("2026-12-01T11:59:00Z", now)).toBe(0);
    expect(secondsUntil(null, now)).toBe(0);
    expect(secondsUntil("not a date", now)).toBe(0);
    expect(waitWords(45)).toBe("wait 45 seconds");
    expect(waitWords(60)).toBe("wait 1 minute");
    expect(waitWords(601)).toBe("wait 11 minutes");
  });
});
