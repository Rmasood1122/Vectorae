import { api } from "./client";
import type { PostalAddress } from "../postalAddress";

export interface Me {
  id: string;
  email: string;
  full_name: string | null;
  plan: string;
  /** Migration 0121. Optional: a response cached from a backend that
   *  predates it will not carry them. */
  postal_address?: PostalAddress | null;
  timezone?: string | null;
  default_timezone?: string;
  /** "postal_address" and / or "timezone": what is still not on file. */
  profile_missing?: string[];
}

/** PATCH /auth/me is a partial update: only the keys sent are written, and
 *  an explicit null clears that field. */
export interface ProfilePatch {
  full_name?: string;
  postal_address?: PostalAddress | null;
  timezone?: string | null;
}

export const getMe = () => api<Me>("/auth/me");
export const saveProfile = (patch: ProfilePatch) =>
  api<Me>("/auth/me", { method: "PATCH", body: patch });
export const saveName = (fullName: string) =>
  api<Me>("/auth/me", { method: "PATCH", body: { full_name: fullName } });
/** `twoStep` is the fresh second factor an account with 2-step verification
 *  on must present to change its password (403 `two_step_required` without). */
export const changePassword = (
  currentPassword: string, newPassword: string, twoStep?: { method: string; code: string },
) =>
  api<{ status: string; signed_out_everywhere: boolean }>("/auth/change-password", {
    body: {
      current_password: currentPassword, new_password: newPassword,
      ...(twoStep ? { two_step_method: twoStep.method, two_step_code: twoStep.code } : {}),
    },
  });

/** GDPR: everything this account owns, as one JSON document. The password is
 *  re-checked server-side; the workspace header is ignored (/me is personal). */
export const exportMyData = (password: string) =>
  api<Record<string, unknown>>("/me/data-export", { method: "POST", body: { password } });

/** GDPR Art. 17: erase this account. Password re-checked and "DELETE" typed;
 *  the workspace header is ignored (/me is personal), so this only ever
 *  deletes the signed-in person's own account. */
export const deleteMyAccount = (password: string, confirm: string) =>
  api<{ deleted: boolean; deleted_at: string; kept: Record<string, string>;
        billing_retention_years: number }>("/me", {
    method: "DELETE", body: { password, confirm },
  });
