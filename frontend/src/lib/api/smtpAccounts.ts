import { apiClient } from "./client";

export interface SmtpAccount {
  id: string;
  email_address: string;
  display_name: string | null;
  /** What every email from this mailbox ends with. Null = the display name
   *  over the company name. */
  signature?: string | null;
  smtp_host: string;
  smtp_port: number;
  smtp_username: string;
  use_tls: boolean;
  daily_limit: number;
  is_active: boolean;
  /** Not sent by GET /smtp-accounts today (app/api/smtp_accounts.py
   *  SmtpAccountOut has no such field); do not rely on it. */
  created_at?: string;
}

export interface CreateSmtpAccountPayload {
  email_address: string;
  display_name?: string;
  smtp_host: string;
  smtp_port: number;
  smtp_username: string;
  smtp_password: string;
  use_tls?: boolean;
  daily_limit?: number;
  /** Where replies and bounces are read (IMAP). Optional; blank = not read. */
  imap_host?: string;
  imap_port?: number;
}

/** Active mailboxes only by default, which is what the send path picks from.
 *  `includeInactive` adds the switched-off ones, for the management card.
 *  A mailbox removed with `deleteSmtpAccount` is in neither list. */
export async function listSmtpAccounts(
  opts: { includeInactive?: boolean } = {},
): Promise<SmtpAccount[]> {
  return apiClient.get<SmtpAccount[]>(
    opts.includeInactive ? "/smtp-accounts?include_inactive=true" : "/smtp-accounts",
  );
}

export async function createSmtpAccount(payload: CreateSmtpAccountPayload): Promise<SmtpAccount> {
  return apiClient.post<SmtpAccount>("/smtp-accounts", payload);
}

/** REMOVES the mailbox: the server erases its stored password, stops listing
 *  it and refuses to switch it back on (409 `smtp_account_removed`). It can
 *  only be added again as a new mailbox. Past sends are kept. */
export async function deleteSmtpAccount(id: string): Promise<void> {
  await apiClient.delete(`/smtp-accounts/${id}`);
}

/** A partial update: the server touches only the fields sent. A password is
 *  re-encrypted and never returned; sending one does not switch the mailbox on. */
export interface SmtpAccountPatch {
  daily_limit?: number;
  is_active?: boolean;
  display_name?: string;
  /** "" goes back to the default signature. */
  signature?: string;
  smtp_username?: string;
  smtp_password?: string;
}

export async function patchSmtpAccount(
  id: string,
  patch: SmtpAccountPatch,
): Promise<SmtpAccount> {
  return apiClient.patch<SmtpAccount>(`/smtp-accounts/${id}`, patch);
}

export async function testSmtpAccount(id: string): Promise<{ ok: boolean; detail?: string }> {
  return apiClient.post<{ ok: boolean; detail?: string }>(`/smtp-accounts/${id}/test`);
}

export interface MailboxTestState {
  /** Null when the test ended before an email was sent. */
  run_id: string | null;
  status: "running" | "passed" | "failed";
  message: string;
  warning: string | null;
}

/** Starts the full test. It SENDS a real email from the mailbox to the Gmail
 *  connected in this workspace (docs/features/mailbox-round-trip-test.md). */
export async function startMailboxTest(id: string): Promise<MailboxTestState> {
  return apiClient.post<MailboxTestState>(`/smtp-accounts/${id}/round-trip`);
}

export async function advanceMailboxTest(id: string, runId: string): Promise<MailboxTestState> {
  return apiClient.post<MailboxTestState>(`/smtp-accounts/${id}/round-trip/${runId}`);
}

/** Every 5 seconds for the first minute, then every 15: most mail arrives in
 *  seconds, and slow mail should not use up the request limit. */
export function mailboxTestDelay(step: number): number {
  return step < 12 ? 5_000 : 15_000;
}

/** Drives one test to its end. The server waits for nothing, so the test only
 *  goes on while this runs; aborting it stops the test and sends no more. */
export async function runMailboxTest(
  id: string,
  opts: { onProgress: (state: MailboxTestState) => void; signal: AbortSignal },
): Promise<MailboxTestState> {
  let state = await startMailboxTest(id);
  for (let step = 0; state.status === "running" && state.run_id; step += 1) {
    opts.onProgress(state);
    await new Promise((resolve) => setTimeout(resolve, mailboxTestDelay(step)));
    if (opts.signal.aborted) break;
    state = await advanceMailboxTest(id, state.run_id);
  }
  return state;
}

export interface InactiveMailbox {
  account: SmtpAccount;
  /** Another row, active or not, has the same address. */
  duplicate: boolean;
  /** One of those other rows is ACTIVE: switching this one on as well would
   *  give one real mailbox two daily send limits. */
  blockedByActive: boolean;
}

function addressKey(account: SmtpAccount): string {
  return account.email_address.trim().toLowerCase();
}

/** Split the list for the card: what is sending, and what is switched off.
 *  The server stores no reason for `is_active = false` (a pause or a rejected
 *  login), so none is derived. Removed mailboxes never reach this list. */
export function groupMailboxes(accounts: SmtpAccount[]): {
  active: SmtpAccount[];
  inactive: InactiveMailbox[];
} {
  const total = new Map<string, number>();
  const activeAddresses = new Set<string>();
  for (const a of accounts) {
    const key = addressKey(a);
    total.set(key, (total.get(key) ?? 0) + 1);
    if (a.is_active) activeAddresses.add(key);
  }
  return {
    active: accounts.filter((a) => a.is_active),
    inactive: accounts
      .filter((a) => !a.is_active)
      .map((account) => {
        const key = addressKey(account);
        return {
          account,
          duplicate: (total.get(key) ?? 0) > 1,
          blockedByActive: activeAddresses.has(key),
        };
      }),
  };
}

/** Role mailboxes: a name derived from these is a wrong name on real mail,
 *  which is worse than no name at all. "Info" and "Sales" are not people. */
const ROLE_LOCAL_PARTS = new Set([
  "info", "sales", "hello", "support", "team", "admin", "noreply", "no-reply",
  "contact", "billing", "office", "help", "mail", "enquiries", "inquiries",
  "accounts", "marketing", "careers", "jobs", "press", "privacy", "security",
  "postmaster", "webmaster", "abuse",
]);

/** A SUGGESTED display name for a mailbox, from its local part.
 *
 *  Deliberately a suggestion, prefilled where a person can correct it and
 *  never written on their behalf: "Carla" is right for `carla@` and wrong for
 *  `info@`. Returns "" when it has nothing honest to offer, which leaves the
 *  field empty rather than proposing a name nobody owns.
 */
export function suggestedDisplayName(emailAddress: string): string {
  const local = (emailAddress || "").split("@")[0]?.trim().toLowerCase() ?? "";
  if (!local || !emailAddress.includes("@")) return "";
  if (ROLE_LOCAL_PARTS.has(local)) return "";
  const words = local
    .split(/[._-]+/)
    .filter((w) => w.length > 1 && /[a-z]/.test(w));
  if (words.length === 0) return "";
  return words
    .map((w) => w.charAt(0).toUpperCase() + w.slice(1))
    .join(" ");
}
