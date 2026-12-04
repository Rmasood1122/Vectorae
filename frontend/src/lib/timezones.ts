/** The time zones an account can choose (sign-up identity form and the
 *  profile page). One list, shared, so the two forms cannot drift.
 *
 *  Every `value` is an IANA zone name the server accepts
 *  (app/services/account_profile.py clean_timezone); the backend test
 *  tests/test_account_address_timezone.py reads this file and checks each one
 *  against Python's zoneinfo, so a typo here fails a test rather than a
 *  sign-up.
 *
 *  Eastern time is FIRST and is the preselected default (founder decision
 *  2026-12-03: "set the default time to EST"). The browser's own zone is
 *  never selected silently: it is offered as a one-click suggestion. */

export const DEFAULT_TIMEZONE = "America/New_York";

export interface TimezoneOption {
  value: string;
  label: string;
}

export const TIMEZONES: TimezoneOption[] = [
  { value: "America/New_York", label: "Eastern Time — New York (ET)" },
  { value: "America/Chicago", label: "Central Time — Chicago (CT)" },
  { value: "America/Denver", label: "Mountain Time — Denver (MT)" },
  { value: "America/Phoenix", label: "Mountain Time, no DST — Phoenix" },
  { value: "America/Los_Angeles", label: "Pacific Time — Los Angeles (PT)" },
  { value: "America/Anchorage", label: "Alaska — Anchorage" },
  { value: "Pacific/Honolulu", label: "Hawaii — Honolulu" },
  { value: "America/Toronto", label: "Eastern Time — Toronto" },
  { value: "America/Winnipeg", label: "Central Time — Winnipeg" },
  { value: "America/Edmonton", label: "Mountain Time — Edmonton" },
  { value: "America/Vancouver", label: "Pacific Time — Vancouver" },
  { value: "America/Halifax", label: "Atlantic Time — Halifax" },
  { value: "America/St_Johns", label: "Newfoundland — St. John's" },
  { value: "America/Mexico_City", label: "Mexico City" },
  { value: "America/Bogota", label: "Bogotá" },
  { value: "America/Lima", label: "Lima" },
  { value: "America/Santiago", label: "Santiago" },
  { value: "America/Sao_Paulo", label: "São Paulo" },
  { value: "America/Argentina/Buenos_Aires", label: "Buenos Aires" },
  { value: "UTC", label: "UTC" },
  { value: "Europe/London", label: "London" },
  { value: "Europe/Dublin", label: "Dublin" },
  { value: "Europe/Lisbon", label: "Lisbon" },
  { value: "Europe/Madrid", label: "Madrid" },
  { value: "Europe/Paris", label: "Paris" },
  { value: "Europe/Brussels", label: "Brussels" },
  { value: "Europe/Amsterdam", label: "Amsterdam" },
  { value: "Europe/Berlin", label: "Berlin" },
  { value: "Europe/Zurich", label: "Zurich" },
  { value: "Europe/Rome", label: "Rome" },
  { value: "Europe/Vienna", label: "Vienna" },
  { value: "Europe/Prague", label: "Prague" },
  { value: "Europe/Warsaw", label: "Warsaw" },
  { value: "Europe/Stockholm", label: "Stockholm" },
  { value: "Europe/Oslo", label: "Oslo" },
  { value: "Europe/Copenhagen", label: "Copenhagen" },
  { value: "Europe/Helsinki", label: "Helsinki" },
  { value: "Europe/Athens", label: "Athens" },
  { value: "Europe/Bucharest", label: "Bucharest" },
  { value: "Europe/Kyiv", label: "Kyiv" },
  { value: "Europe/Istanbul", label: "Istanbul" },
  { value: "Africa/Cairo", label: "Cairo" },
  { value: "Africa/Lagos", label: "Lagos" },
  { value: "Africa/Nairobi", label: "Nairobi" },
  { value: "Africa/Johannesburg", label: "Johannesburg" },
  { value: "Asia/Jerusalem", label: "Jerusalem" },
  { value: "Asia/Riyadh", label: "Riyadh" },
  { value: "Asia/Dubai", label: "Dubai" },
  { value: "Asia/Karachi", label: "Karachi" },
  { value: "Asia/Kolkata", label: "India — Kolkata" },
  { value: "Asia/Dhaka", label: "Dhaka" },
  { value: "Asia/Bangkok", label: "Bangkok" },
  { value: "Asia/Jakarta", label: "Jakarta" },
  { value: "Asia/Singapore", label: "Singapore" },
  { value: "Asia/Kuala_Lumpur", label: "Kuala Lumpur" },
  { value: "Asia/Manila", label: "Manila" },
  { value: "Asia/Hong_Kong", label: "Hong Kong" },
  { value: "Asia/Shanghai", label: "Shanghai" },
  { value: "Asia/Taipei", label: "Taipei" },
  { value: "Asia/Seoul", label: "Seoul" },
  { value: "Asia/Tokyo", label: "Tokyo" },
  { value: "Australia/Perth", label: "Perth" },
  { value: "Australia/Adelaide", label: "Adelaide" },
  { value: "Australia/Brisbane", label: "Brisbane" },
  { value: "Australia/Sydney", label: "Sydney" },
  { value: "Pacific/Auckland", label: "Auckland" },
];

const KNOWN = new Set(TIMEZONES.map((zone) => zone.value));

/** The options for a select. A zone that is not in the list (an account that
 *  stored one earlier, or an accepted browser suggestion) is appended so the
 *  select can show it instead of silently falling back to another value. */
export function timezoneOptions(...extra: (string | null | undefined)[]): TimezoneOption[] {
  const added = extra
    .filter((zone): zone is string => !!zone && !KNOWN.has(zone))
    .filter((zone, index, all) => all.indexOf(zone) === index)
    .map((zone) => ({ value: zone, label: zone.replace(/_/g, " ") }));
  return [...TIMEZONES, ...added];
}

/** The zone this browser reports, or null when it reports none. */
export function browserTimezone(): string | null {
  try {
    const zone = Intl.DateTimeFormat().resolvedOptions().timeZone;
    return typeof zone === "string" && /^[A-Za-z][\w+-]*(\/[\w+-]+)*$/.test(zone) ? zone : null;
  } catch {
    return null;
  }
}

/** The browser's zone when it differs from what is selected — what the
 *  "use my browser's time zone" button offers. Null: nothing to offer. */
export function timezoneSuggestion(selected: string): string | null {
  const zone = browserTimezone();
  return zone && zone !== selected ? zone : null;
}
