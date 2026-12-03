import { api } from "./client";

export interface IntegrationStatus {
  gmail: {
    connected: boolean;
    email: string | null;
    healthy: boolean | null;
    /** Feature 7: whether the stored grant includes calendar.events (needed
     *  for Google Meet links). "unknown" = no scopes recorded. */
    calendar_access?: "granted" | "missing" | "unknown" | "not_connected";
  };
  microsoft365: {
    connected: boolean;
    email: string | null;
    healthy: boolean | null;
  };
  whatsapp: {
    configured: boolean;
    phone_number_id: string | null;
    webhook_ok: boolean | null;
  };
  apollo: { key_set: boolean; masked: string | null };
  hunter: { key_set: boolean; masked: string | null };
  calendly: { token_set: boolean };
}

export function getIntegrations(): Promise<IntegrationStatus> {
  return api("/integrations/status");
}

// The backend returns { auth_url, state } (app/api/integrations.py). This was
// typed as { url }, so the Connect Gmail button navigated to "undefined".
export function gmailAuthUrl(): Promise<{ auth_url: string }> {
  return api("/integrations/gmail/auth-url");
}

// Connect-only (docs/features/microsoft365-connect.md): same { auth_url,
// state } contract as gmailAuthUrl above.
export function microsoft365AuthUrl(): Promise<{ auth_url: string }> {
  return api("/integrations/microsoft365/auth-url");
}

export function testConnection(
  provider: string,
): Promise<{ healthy: boolean }> {
  return api(`/integrations/${provider}/test`, { method: "POST" });
}

export function listSuppression(): Promise<{
  entries: { email: string | null; phone: string | null; reason: string; ts: string }[];
}> {
  return api("/suppression");
}

export function addSuppression(input: {
  email?: string;
  phone?: string;
  reason: string;
}) {
  return api("/suppression", { body: input });
}
