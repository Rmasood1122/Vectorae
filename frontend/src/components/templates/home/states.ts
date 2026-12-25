import type { LeadOut } from "@/lib/api/types";
import { US_STATES } from "../usMap";

const BY_NAME = new Map(US_STATES.map((s) => [s.name.toLowerCase(), s.code]));
const CODES = new Set(US_STATES.map((s) => s.code));
const US = new Set(["us", "usa", "u.s.", "united states", "united states of america"]);

type Row = Record<string, unknown>;
const row = (v: unknown): Row | null => (v !== null && typeof v === "object" && !Array.isArray(v) ? (v as Row) : null);
const text = (v: unknown) => (typeof v === "string" ? v.trim() : "");

/** A two-letter code alone is ambiguous ("CA" is Canada, "IN" India), so it
 *  counts only beside the country; a full state name counts by itself. The
 *  same caution as app/services/lead_timezone.py. */
function stateIn(d: Row): string | null {
  const country = text(d.country || d.country_code || d.organization_country).toLowerCase();
  if (country && !US.has(country)) return null;
  const state = text(d.state || d.region);
  const named = BY_NAME.get(state.toLowerCase());
  if (named) return named;
  const code = state.toUpperCase();
  return country && CODES.has(code) ? code : null;
}

/** The US state on a lead's own record: the person first, then the company. */
export function leadState(lead: Pick<LeadOut, "enrichment_json">): string | null {
  const top = row(lead.enrichment_json);
  if (!top) return null;
  const people = [top];
  for (const v of [top.enrichment, top.raw, top.person]) {
    const d = row(v);
    if (!d) continue;
    const nested = row(d.person);
    if (nested) people.push(nested);
    people.push(d);
  }
  const companies = people.map((d) => row(d.organization)).filter((d): d is Row => d !== null);
  for (const d of [...people, ...companies]) {
    const found = stateIn(d);
    if (found) return found;
  }
  return null;
}
