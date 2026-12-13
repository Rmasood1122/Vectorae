/** Feature Group 8 — workspaces, members, invitations, approvals, branding. */

import { api } from "./client";
import type { Role } from "../workspace";
import type { PublicBranding } from "../branding";

export interface Membership {
  id: string;
  name: string;
  slug: string;
  role: Role;
  is_personal: boolean;
  brand_name: string | null;
}

export interface CurrentWorkspace {
  id: string;
  name: string;
  slug: string;
  role: Role;
  /** Owner/manager: always true. SDR/viewer: true only once granted
   *  (sequence-permissions, sequence-editing). */
  can_manage_sequences: boolean;
  is_personal: boolean;
  approval_required: boolean;
  branding: PublicBranding;
}

export interface Member {
  user_id: string;
  email: string;
  role: Role;
  joined_at: string | null;
  /** Owner/manager: always true (their role already grants it). SDR/viewer:
   *  true only once an owner or manager has explicitly granted it
   *  (sequence-permissions). */
  can_manage_sequences: boolean;
}

export interface Invitation {
  id: string;
  email: string;
  role: Role;
  expires_at: string;
  expired: boolean;
}

export interface PrivateBranding extends PublicBranding {
  subdomain: string | null;
  custom_domain: string | null;
  /** OWNERSHIP only (the TXT token). A branded link loads on domain_live. */
  domain_verified: boolean;
  domain_routing_verified: boolean;
  domain_status:
    | "no_domain" | "not_configured" | "pending"
    | "ownership_only" | "routing_only" | "live";
  domain_live: boolean;
  domain_problem: string;
  domain_records: {
    purpose: "ownership" | "routing";
    type: string;
    name: string;
    value: string | null;
    why: string;
    ok: boolean;
  }[];
  verification_record: { type: string; name: string; value: string } | null;
  cname_target: string | null;
  approval_required: boolean;
}

export interface Approval {
  sequence_id: string;
  sequence_name: string;
  strategy_id: string;
  campaign: string;
  status: string;
  state: "pending" | "declined";
  requested_by: string | null;
  requested_at: string | null;
  note: string | null;
  lead_statuses: string[];
}

export const listMemberships = (): Promise<Membership[]> => api("/workspaces");
export const getCurrentWorkspace = (): Promise<CurrentWorkspace> => api("/workspaces/current");
export const updateWorkspace = (body: { name?: string; approval_required?: boolean }):
  Promise<CurrentWorkspace> => api("/workspaces/current", { method: "PATCH", body });

export const listMembers = (): Promise<Member[]> => api("/workspaces/current/members");
/** The fresh second factor an account with 2-step verification on must
 *  present to give someone access to the workspace or change what they may
 *  do (403 `two_step_required` without it). Sent once, never kept. */
export interface StepUpCode {
  method: string;
  code: string;
}

const withStepUp = (twoStep?: StepUpCode) =>
  twoStep ? { two_step_method: twoStep.method, two_step_code: twoStep.code } : {};

export const changeRole = (userId: string, role: Role, twoStep?: StepUpCode): Promise<Member[]> =>
  api(`/workspaces/current/members/${userId}`, {
    method: "PATCH", body: { role, ...withStepUp(twoStep) },
  });
/** Grant or revoke one sdr/viewer member's ability to handle sequences
 *  (create/edit/launch/enroll/delete), without changing their role
 *  (sequence-permissions). Owner/manager already have it; the backend
 *  refuses (409) if you try to set it for one of them. */
export const setSequencePermission = (userId: string, canManage: boolean, twoStep?: StepUpCode):
  Promise<Member[]> =>
  api(`/workspaces/current/members/${userId}`, {
    method: "PATCH", body: { can_manage_sequences: canManage, ...withStepUp(twoStep) },
  });
export const removeMember = (userId: string): Promise<void> =>
  api(`/workspaces/current/members/${userId}`, { method: "DELETE" });

export const listInvitations = (): Promise<Invitation[]> => api("/workspaces/current/invitations");
export const invite = (email: string, role: Role, twoStep?: StepUpCode):
  Promise<Invitation & { link: string }> =>
  api("/workspaces/current/invitations", {
    method: "POST", body: { email, role, ...withStepUp(twoStep) },
  });
export const revokeInvitation = (id: string): Promise<void> =>
  api(`/workspaces/current/invitations/${id}`, { method: "DELETE" });
export const acceptInvitation = (token: string):
  Promise<{ workspace_id: string; name: string; role: Role }> =>
  api("/workspaces/invitations/accept", { method: "POST", body: { token } });

export const getBranding = (): Promise<PrivateBranding> => api("/workspaces/current/branding");
export const updateBranding = (body: Partial<{
  white_label_enabled: boolean;
  brand_name: string | null;
  primary_color: string | null;
  support_email: string | null;
  custom_domain: string | null;
}>): Promise<PrivateBranding> => api("/workspaces/current/branding", { method: "PUT", body });
export function uploadLogo(file: File): Promise<PrivateBranding> {
  const formData = new FormData();
  formData.append("file", file);
  return api("/workspaces/current/branding/logo", { method: "POST", formData });
}
export const verifyDomain = (): Promise<PrivateBranding & { verified: boolean }> =>
  api("/workspaces/current/domain/verify", { method: "POST" });

export const listApprovals = (): Promise<Approval[]> => api("/approvals");
export const approveSequence = (id: string): Promise<{ status: string; enrolled: number }> =>
  api(`/sequences/${id}/approve`, { method: "POST" });
export const rejectSequence = (id: string, note: string): Promise<{ status: string }> =>
  api(`/sequences/${id}/reject`, { method: "POST", body: { note } });
