/** Links in outgoing mail on the sender's own domain (app/api/link_domains.py). */
import { apiClient } from "./client";

export interface LinkDomain {
  /** null: this sending domain has no link address yet. */
  id: string | null;
  sending_domain: string;
  link_host: string | null;
  status: "not_set" | "pending" | "verified" | "failed";
  /** The host this domain's links are on today. */
  links_use: string;
  /** links_use is outside sending_domain. */
  mismatch: boolean;
  mailboxes: number;
  verified_at: string | null;
  last_checked_at: string | null;
  last_error: string | null;
  /** The last check asked for the TXT record that shows whose domain it is. */
  proof_needed: boolean;
  txt_name: string;
  txt_value: string;
}

export interface LinkDomains {
  cname_target: string | null;
  items: LinkDomain[];
}

export const linkDomainsApi = {
  list: () => apiClient.get<LinkDomains>("/link-domains"),
  save: (sending_domain: string, link_host: string) =>
    apiClient.put<LinkDomain>("/link-domains", { sending_domain, link_host }),
  /** A failed check is an answer (`last_error`), not a rejected request. */
  verify: (id: string) => apiClient.post<LinkDomain>(`/link-domains/${id}/verify`),
  remove: (id: string) => apiClient.delete(`/link-domains/${id}`),
};
