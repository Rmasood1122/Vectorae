import { api, announceSessionEnded, saveSession, usesCookieTransport, ApiError } from "./client";
import { getRefreshToken } from "../auth-session";
import type { TokenBundle, UserOut } from "./types";

/** 2-step verification (app/api/two_step.py,
 *  docs/features/two-step-verification.md).
 *
 *  NOTHING SECRET IS KEPT. A code, an authenticator key, a recovery code or a
 *  sign-in challenge passes through these functions and through component
 *  state only: none of them is written to localStorage, sessionStorage or the
 *  console, here or in the screens that call this module. */

export type TwoStepMethod = "totp" | "email" | "sms";
/** What can be presented as the second factor: a method, or a recovery code. */
export type TwoStepFactor = TwoStepMethod | "recovery";

export const TWO_STEP_METHODS: readonly TwoStepMethod[] = ["totp", "email", "sms"];

export const METHOD_LABEL: Record<TwoStepFactor, string> = {
  totp: "Authenticator app",
  email: "Email code",
  sms: "Text message code",
  recovery: "Recovery code",
};

/** Machine-readable refusals (ERRORS.md section 3). */
export const TWO_STEP_ERRORS = {
  required: "two_step_required",
  challengeInvalid: "two_step_challenge_invalid",
  locked: "two_step_locked",
  codeInvalid: "two_step_code_invalid",
  codeExpired: "two_step_code_expired",
  resendCooldown: "two_step_resend_cooldown",
  sendLimit: "two_step_send_limit",
  sessionUnknown: "two_step_session_unknown",
} as const;

export interface TwoStepMethodStatus {
  enabled: boolean;
  enabled_at: string | null;
  /** False when this deployment or this account cannot use the method. */
  available: boolean;
  unavailable_reason: string | null;
  /** Masked address or number the code goes to; null for the app. */
  destination: string | null;
}

export interface TwoStepStatus {
  enabled: boolean;
  methods: Record<TwoStepMethod, TwoStepMethodStatus>;
  preferred: TwoStepMethod | null;
  recovery_codes_remaining: number;
  /** Until when changes that need a code are paused on signed-in devices
   *  (too many wrong codes entered while signed in). */
  locked_until: string | null;
  /** Until when signing in with a code is paused (too many wrong codes at
   *  sign-in). The two are counted separately: neither causes the other. */
  sign_in_locked_until?: string | null;
  code_ttl_seconds: number;
  resend_cooldown_seconds: number;
}

export interface TotpEnrolment {
  /** The base32 key, for typing into an app that cannot scan. Shown once. */
  secret: string;
  /** What the QR code encodes. Rendered in the browser; sent nowhere. */
  otpauth_uri: string;
  issuer: string;
  account: string;
  digits: number;
  period_seconds: number;
  expires_in_seconds: number;
}

export interface CodeSent {
  status: "sent";
  method: TwoStepMethod;
  destination: string | null;
  expires_at: string;
  resend_available_at: string;
}

export interface MethodEnabled {
  status: "enabled";
  method: TwoStepMethod;
  /** Present only when this was the FIRST method: shown once, never again. */
  recovery_codes?: string[];
  /** Present only when this was the FIRST method: how many OTHER sign-ins
   *  (devices and connected apps) were ended by switching 2-step on. */
  other_sign_ins_ended?: number;
}

export interface TwoStepChange {
  status: string;
  enabled: boolean;
  methods_removed: TwoStepMethod[];
}

/** Password plus a current second factor (or a recovery code). */
export interface TwoStepProof {
  password: string;
  method: TwoStepFactor;
  code: string;
}

export const getTwoStepStatus = () => api<TwoStepStatus>("/auth/two-step");

/** A current second factor (or a recovery code). Needed, with the password,
 *  to ADD a method once 2-step verification is already on. */
export interface TwoStepFactorProof {
  method: TwoStepFactor;
  code: string;
}

/** Switching 2-step on signs out every OTHER sign-in, so the server has to
 *  know which one this is. The web app's refresh cookie says so by itself;
 *  the native app holds no cookie and names its session in the body, the way
 *  revokeOtherSignIns does. The token is read here and sent, never kept. */
async function thisSignIn(): Promise<{ refresh_token?: string }> {
  if (usesCookieTransport()) return {};
  const refresh = await getRefreshToken();
  return refresh ? { refresh_token: refresh } : {};
}

function enrolStartBody(password: string, proof?: TwoStepFactorProof) {
  return proof
    ? { password, two_step_method: proof.method, two_step_code: proof.code }
    : { password };
}

export const startTotp = async (password: string, proof?: TwoStepFactorProof) =>
  api<TotpEnrolment>("/auth/two-step/totp/start", {
    method: "POST", body: { ...enrolStartBody(password, proof), ...(await thisSignIn()) },
  });

export const confirmTotp = async (code: string) =>
  api<MethodEnabled>("/auth/two-step/totp/confirm", {
    method: "POST", body: { code, ...(await thisSignIn()) },
  });

export const startSentMethod = async (
  method: "email" | "sms", password: string, proof?: TwoStepFactorProof,
) =>
  api<CodeSent>(`/auth/two-step/${method}/start`, {
    method: "POST", body: { ...enrolStartBody(password, proof), ...(await thisSignIn()) },
  });

export const confirmSentMethod = async (method: "email" | "sms", code: string) =>
  api<MethodEnabled>(`/auth/two-step/${method}/confirm`, {
    method: "POST", body: { code, ...(await thisSignIn()) },
  });

/** Email or text a code for proving the second factor while signed in. */
export const sendActionCode = (method: "email" | "sms") =>
  api<CodeSent>("/auth/two-step/code/send", { method: "POST", body: { method } });

/** Which method the sign-in page offers first. Like every other change to
 *  2-step verification, it needs the password and a current second factor. */
export const setPreferredMethod = (method: TwoStepMethod, proof: TwoStepProof) =>
  api<{ preferred: TwoStepMethod }>("/auth/two-step/preferred", {
    method: "PUT",
    body: {
      method, password: proof.password,
      two_step_method: proof.method, two_step_code: proof.code,
    },
  });

export const regenerateRecoveryCodes = (proof: TwoStepProof) =>
  api<{ recovery_codes: string[] }>("/auth/two-step/recovery-codes/regenerate", {
    method: "POST", body: proof,
  });

export const removeTwoStepMethod = (method: TwoStepMethod, proof: TwoStepProof) =>
  api<TwoStepChange>(`/auth/two-step/methods/${method}/disable`, {
    method: "POST", body: proof,
  });

export const turnOffTwoStep = (proof: TwoStepProof) =>
  api<TwoStepChange>("/auth/two-step/disable", { method: "POST", body: proof });

// ── Sign-in: the second step ───────────────────────────────────────────────

/** What POST /auth/login answers for an account with 2-step on: no tokens,
 *  only a short-lived challenge. */
export interface TwoStepChallenge {
  two_factor_required: true;
  challenge: string;
  methods: TwoStepMethod[];
  preferred: TwoStepMethod | null;
}

export function isTwoStepChallenge(value: unknown): value is TwoStepChallenge {
  return (
    typeof value === "object" && value !== null &&
    (value as { two_factor_required?: unknown }).two_factor_required === true &&
    typeof (value as { challenge?: unknown }).challenge === "string"
  );
}

/** Thrown by login() when the password was right and the account needs the
 *  second step. Its message is fixed; the challenge is never part of it. */
export class TwoStepRequiredError extends Error {
  readonly challenge: TwoStepChallenge;
  constructor(challenge: TwoStepChallenge) {
    super("2-step verification is required to finish signing in.");
    this.name = "TwoStepRequiredError";
    this.challenge = challenge;
  }
}

/** Email or text the sign-in code for a challenge. */
export const sendLoginCode = (challenge: string, method: "email" | "sms") =>
  api<CodeSent>("/auth/login/2fa/send", {
    method: "POST", body: { challenge, method }, auth: false,
  });

/** Finish signing in. The session is saved exactly as a one-step sign-in
 *  saves it: an HttpOnly cookie on the web, the body on the native app
 *  (lib/api/client.ts decides, by platform). */
export async function completeTwoStepLogin(
  challenge: string, method: TwoStepFactor, code: string,
): Promise<UserOut> {
  const bundle = await api<TokenBundle>("/auth/login/2fa", {
    method: "POST", body: { challenge, method, code }, auth: false,
  });
  // Signing in replaces whoever was signed in on this tab (see login()).
  announceSessionEnded();
  saveSession(bundle);
  return bundle.user;
}

/** True when the server said the challenge is finished (expired, used, or
 *  too many wrong codes): the person must start again with the password. */
export function isChallengeDead(err: unknown): boolean {
  return err instanceof ApiError && err.code === TWO_STEP_ERRORS.challengeInvalid;
}

/** What every route answers for a suspended account (app/services/auth.py):
 *  403 with this exact detail. Since the 2026-12-04 security review the
 *  sign-in routes answer it too -- after the password, so only someone who
 *  has the password is told -- instead of handing out tokens or a code. */
export const ACCOUNT_SUSPENDED_DETAIL = "account suspended";
export const ACCOUNT_SUSPENDED_MESSAGE =
  "This account is suspended, so it cannot be signed in to. Contact support if you think this is a mistake.";

export function isAccountSuspended(err: unknown): boolean {
  return err instanceof ApiError && err.status === 403 && err.detail === ACCOUNT_SUSPENDED_DETAIL;
}

/** True when an action was refused only for want of a 2-step code. */
export function needsTwoStepCode(err: unknown): boolean {
  return err instanceof ApiError && err.code === TWO_STEP_ERRORS.required;
}

/** The server's sentence, with the wait added when it named one. */
export function twoStepErrorText(err: unknown, fallback: string): string {
  if (!(err instanceof ApiError) || !err.detail) return fallback;
  if (err.retryAfter && err.retryAfter > 0) {
    return `${err.detail} (${waitWords(err.retryAfter)})`;
  }
  return err.detail;
}

export function waitWords(seconds: number): string {
  if (seconds < 60) return `wait ${Math.ceil(seconds)} seconds`;
  const minutes = Math.ceil(seconds / 60);
  return `wait ${minutes} minute${minutes === 1 ? "" : "s"}`;
}

/** Seconds from `now` until an ISO time, never negative. */
export function secondsUntil(iso: string | null | undefined, now: number = Date.now()): number {
  if (!iso) return 0;
  const at = new Date(iso).getTime();
  return Number.isNaN(at) ? 0 : Math.max(0, Math.ceil((at - now) / 1000));
}
