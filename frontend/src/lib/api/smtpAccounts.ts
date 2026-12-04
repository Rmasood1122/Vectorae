import { apiClient } from "./client";

export interface SmtpAccount {
  id: string;
  email_address: string;
  display_name: string | null;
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
