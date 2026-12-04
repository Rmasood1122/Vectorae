import { api } from "./client";

/** Connector consent (app/api/oauth.py). */

export interface ConsentScope {
  scope: string;
  description: string;
}

export interface ConsentRequest {
  request_id: string;
  client_name: string | null;
  redirect_uri: string;
  redirect_host: string | null;
  scopes: ConsentScope[];
  expires_at: string;
}

export const getConsentRequest = (requestId: string) =>
  api<ConsentRequest>(`/oauth/requests/${encodeURIComponent(requestId)}`);

/** NOTE: `body` is passed as an OBJECT. api() stringifies it itself.
 *  `twoStep` is the fresh second factor an account with 2-step verification
 *  on must present to APPROVE (403 `two_step_required` without it). */
export const decideConsent = (
  requestId: string, approve: boolean, twoStep?: { method: string; code: string },
) =>
  api<{ redirect_to: string }>(`/oauth/requests/${encodeURIComponent(requestId)}/decision`, {
    method: "POST",
    body: twoStep
      ? { approve, two_step_method: twoStep.method, two_step_code: twoStep.code }
      : { approve },
  });
