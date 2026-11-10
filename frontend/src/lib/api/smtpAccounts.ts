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
  created_at: string;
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

export async function listSmtpAccounts(): Promise<SmtpAccount[]> {
  return apiClient.get<SmtpAccount[]>("/smtp-accounts");
}

export async function createSmtpAccount(payload: CreateSmtpAccountPayload): Promise<SmtpAccount> {
  return apiClient.post<SmtpAccount>("/smtp-accounts", payload);
}

export async function deleteSmtpAccount(id: string): Promise<void> {
  await apiClient.delete(`/smtp-accounts/${id}`);
}

export async function patchSmtpAccount(
  id: string,
  patch: { daily_limit?: number; is_active?: boolean; display_name?: string },
): Promise<SmtpAccount> {
  return apiClient.patch<SmtpAccount>(`/smtp-accounts/${id}`, patch);
}

export async function testSmtpAccount(id: string): Promise<{ ok: boolean; detail?: string }> {
  return apiClient.post<{ ok: boolean; detail?: string }>(`/smtp-accounts/${id}/test`);
}
