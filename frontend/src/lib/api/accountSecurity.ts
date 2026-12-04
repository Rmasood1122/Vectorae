/** Account security view (docs/features/account-security-view.md):
 *  where the account is signed in, and what has happened on it.
 *
 *  Both lists are PAGED and every call names its `limit` and `offset`: the
 *  server's answer carries `total`, so a page is never mistaken for the whole
 *  list (MEMORY M-97).
 *
 *  All four routes are under /auth/, so on the web the API client sends them
 *  with the HttpOnly refresh cookie -- that cookie is how the server knows
 *  which sign-in is "this device". The native app keeps its refresh token in
 *  OS storage and names it in the body of "sign out everywhere else", exactly
 *  as logout() does. */
import { getRefreshToken } from "../auth-session";
import { api, usesCookieTransport } from "./client";

export const SIGN_INS_PAGE_SIZE = 20;
export const ACTIVITY_PAGE_SIZE = 20;

export interface SignIn {
  /** The sign-in's id (its session family). Never a token. */
  id: string;
  kind: "sign_in" | "connector";
  connector_name: string | null;
  /** "Chrome on Windows", or "Unknown device". */
  device: string;
  /** The start of the raw user agent the device reported. */
  user_agent: string | null;
  ip: string | null;
  first_seen_at: string | null;
  last_active_at: string | null;
  /** True for the sign-in this request came from. */
  current: boolean;
  active: boolean;
  ended_at: string | null;
  ended_reason: string | null;
  ended_label: string | null;
}

export interface SignInPage {
  items: SignIn[];
  total: number;
  limit: number;
  offset: number;
  /** False when the server could not tell which sign-in this is (no refresh
   *  cookie: the native app), so no item is marked `current`. */
  current_known: boolean;
  /** How long a signed-out device's access token can still work. */
  access_token_lifetime_seconds: number;
}

export interface RevokeResult {
  status: "revoked" | "already_ended";
  current: boolean;
  message: string;
  access_token_lifetime_seconds: number;
}

export interface RevokeOthersResult {
  status: "revoked";
  signed_out: number;
  message: string;
  access_token_lifetime_seconds: number;
}

export type ActivityActor = "you" | "member" | "admin" | "system";

/** The words for who did it. `you` has none: the screen shows your own
 *  address and device instead. */
export const ACTOR_LABEL: Record<Exclude<ActivityActor, "you">, string> = {
  member: "By a member of your workspace",
  admin: "By a Vectorae administrator",
  system: "By Vectorae, automatically",
};

/** An answer from a server that predates `actor` carries only `by_you`. */
export function activityActor(item: Pick<ActivityItem, "by_you"> & { actor?: ActivityActor }): ActivityActor {
  if (item.actor === "you" || item.actor === "member" || item.actor === "admin"
      || item.actor === "system") return item.actor;
  return item.by_you ? "you" : "member";
}

export interface ActivityItem {
  id: string;
  action: string;
  /** A plain sentence; the raw action name when the server has none. */
  label: string;
  at: string | null;
  /** False = it happened to your data, done by someone else (see `actor`). */
  by_you: boolean;
  /** WHO did it, as far as you may be told: you, a member of your workspace,
   *  a Vectorae administrator, or Vectorae itself (no person). The server
   *  decides this from what the actor is; it never names the actor. */
  actor: ActivityActor;
  ip: string | null;
  device: string | null;
  details: Record<string, string | number | boolean>;
}

export interface ActivityPage {
  items: ActivityItem[];
  total: number;
  limit: number;
  offset: number;
}

function query(params: Record<string, string | number | boolean>): string {
  const q = new URLSearchParams();
  for (const [key, value] of Object.entries(params)) q.set(key, String(value));
  return q.toString();
}

export function listSignIns(opts: {
  limit: number;
  offset: number;
  activeOnly: boolean;
}): Promise<SignInPage> {
  return api<SignInPage>(`/auth/sessions?${query({
    limit: opts.limit, offset: opts.offset, active_only: opts.activeOnly,
  })}`);
}

/** The server ends a sign-in only for a caller it can show is itself still
 *  signed in. On the web the refresh cookie says so; the native app has no
 *  cookie, so it names its own sign-in in the body, as below. */
export async function revokeSignIn(id: string): Promise<RevokeResult> {
  const refresh = usesCookieTransport() ? null : await getRefreshToken();
  return api<RevokeResult>(`/auth/sessions/${encodeURIComponent(id)}`, {
    method: "DELETE",
    ...(refresh ? { body: { refresh_token: refresh } } : {}),
  });
}

export async function revokeOtherSignIns(): Promise<RevokeOthersResult> {
  const refresh = usesCookieTransport() ? null : await getRefreshToken();
  return api<RevokeOthersResult>("/auth/sessions/revoke-others", {
    method: "POST",
    body: refresh ? { refresh_token: refresh } : {},
  });
}

export function listActivity(opts: { limit: number; offset: number }): Promise<ActivityPage> {
  return api<ActivityPage>(`/auth/activity?${query({ limit: opts.limit, offset: opts.offset })}`);
}

/** "15 minutes" from the server's own figure -- never a hard-coded number. */
export function lifetimeWords(seconds: number): string {
  if (!Number.isFinite(seconds) || seconds <= 0) return "a short while";
  if (seconds < 120) return `${Math.round(seconds)} seconds`;
  return `${Math.floor(seconds / 60)} minutes`;
}

/** The extra facts an activity row may show, as words. Only keys the server
 *  allow-lists ever arrive; anything this function does not know is dropped
 *  rather than printed raw. */
export function activityDetailText(item: ActivityItem): string | null {
  const d = item.details ?? {};
  const parts: string[] = [];
  if (typeof d.attempts === "number" && d.attempts > 1) parts.push(`${d.attempts} attempts`);
  if (d.more_addresses === true) parts.push("from more than one address");
  if (typeof d.sessions_revoked === "number") {
    parts.push(`${d.sessions_revoked} sign-in${d.sessions_revoked === 1 ? "" : "s"} ended`);
  }
  if (typeof d.api_keys_revoked === "number" && d.api_keys_revoked > 0) {
    parts.push(`${d.api_keys_revoked} API key${d.api_keys_revoked === 1 ? "" : "s"} revoked`);
  }
  if (typeof d.sign_ins_ended === "number") {
    parts.push(`${d.sign_ins_ended} sign-in${d.sign_ins_ended === 1 ? "" : "s"} ended`);
  }
  if (typeof d.name === "string" && d.name) parts.push(`"${d.name}"`);
  if (typeof d.reason === "string" && d.reason) parts.push(`reason: ${d.reason}`);
  if (d.current === true) parts.push("this device");
  if (d.connector === true) parts.push("a connected assistant");
  return parts.length ? parts.join(" · ") : null;
}
