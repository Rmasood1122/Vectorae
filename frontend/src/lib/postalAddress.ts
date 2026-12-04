/** The account's (or a client's) postal address — pure helpers.
 *
 *  The SERVER is authoritative (app/services/account_profile.py
 *  clean_address); these exist so a form can say "State is required" before a
 *  round trip, not instead of the server. */

export interface PostalAddress {
  line1: string;
  line2: string | null;
  city: string;
  region: string | null;
  postal_code: string;
  country: string;
}

/** What a form holds while it is being typed: every field a string. */
export interface AddressDraft {
  line1: string;
  line2: string;
  city: string;
  region: string;
  postal_code: string;
  country: string;
}

/** Countries whose addresses need a state / province (mirrors the server). */
export const REGION_REQUIRED = ["US", "CA"];

/** Caps per field (mirror the server's LIMITS and the column lengths). */
export const ADDRESS_LIMITS = {
  line1: 120, line2: 120, city: 80, region: 80, postal_code: 20,
} as const;

export const PROFILE_MISSING_ADDRESS = "postal_address";
export const PROFILE_MISSING_TIMEZONE = "timezone";

/** Shown wherever an account has no postal address on file. */
export const MISSING_ADDRESS_NOTICE =
  "Add your postal address — until you do, your emails carry the deployment's default address.";

export function draftFrom(address: PostalAddress | null | undefined,
                          country = ""): AddressDraft {
  return {
    line1: address?.line1 ?? "",
    line2: address?.line2 ?? "",
    city: address?.city ?? "",
    region: address?.region ?? "",
    postal_code: address?.postal_code ?? "",
    country: address?.country ?? country,
  };
}

export function regionRequired(country: string): boolean {
  return REGION_REQUIRED.includes((country ?? "").toUpperCase());
}

/** The first thing wrong with a draft, as a sentence, or null. */
export function addressProblem(draft: AddressDraft): string | null {
  if (!draft.line1.trim()) return "Enter the first line of your postal address.";
  if (!draft.city.trim()) return "Enter the city of your postal address.";
  if (regionRequired(draft.country) && !draft.region.trim()) {
    return "Enter the state or province of your postal address.";
  }
  if (!draft.postal_code.trim()) return "Enter the postal code of your postal address.";
  if (!draft.country.trim()) return "Choose the country of your postal address.";
  return null;
}

/** The request body for a complete draft. */
export function addressBody(draft: AddressDraft): PostalAddress {
  return {
    line1: draft.line1.trim(),
    line2: draft.line2.trim() || null,
    city: draft.city.trim(),
    region: draft.region.trim() || null,
    postal_code: draft.postal_code.trim(),
    country: draft.country.trim().toUpperCase(),
  };
}
