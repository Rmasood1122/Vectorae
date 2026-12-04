"use client";

/** The postal-address fields and the time-zone select, shared by the sign-up
 *  identity form (/onboarding/verify) and the profile page so the two cannot
 *  drift. Controlled: the parent owns the draft and the selected zone.
 *
 *  The time zone is whatever the parent passes (Eastern time by default at
 *  sign-up). The browser's own zone is OFFERED, never applied silently. */

import { ADDRESS_LIMITS, regionRequired, type AddressDraft } from "@/lib/postalAddress";
import { timezoneOptions, timezoneSuggestion } from "@/lib/timezones";
import { Input, Label } from "@/components/ui/input";
import { NativeSelect } from "@/components/ui/native-select";

export function AddressFields({
  idPrefix,
  draft,
  onChange,
  countries,
}: {
  idPrefix: string;
  draft: AddressDraft;
  onChange: (next: AddressDraft) => void;
  countries: { code: string; name: string }[];
}) {
  const set = (field: keyof AddressDraft) =>
    (e: { target: { value: string } }) => onChange({ ...draft, [field]: e.target.value });
  const needsRegion = regionRequired(draft.country);
  return (
    <fieldset className="space-y-3">
      <legend className="text-sm font-medium">Postal address</legend>
      <p className="text-xs text-muted-foreground">
        Shown in the footer of every email you send, as the law requires for
        commercial email. Use an address where you can receive mail.
      </p>
      <div className="space-y-1">
        <Label htmlFor={`${idPrefix}-line1`}>Address line 1</Label>
        <Input id={`${idPrefix}-line1`} required autoComplete="address-line1"
               maxLength={ADDRESS_LIMITS.line1} value={draft.line1} onChange={set("line1")} />
      </div>
      <div className="space-y-1">
        <Label htmlFor={`${idPrefix}-line2`}>Address line 2 (optional)</Label>
        <Input id={`${idPrefix}-line2`} autoComplete="address-line2"
               maxLength={ADDRESS_LIMITS.line2} value={draft.line2} onChange={set("line2")} />
      </div>
      <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
        <div className="space-y-1">
          <Label htmlFor={`${idPrefix}-city`}>City</Label>
          <Input id={`${idPrefix}-city`} required autoComplete="address-level2"
                 maxLength={ADDRESS_LIMITS.city} value={draft.city} onChange={set("city")} />
        </div>
        <div className="space-y-1">
          <Label htmlFor={`${idPrefix}-region`}>
            {needsRegion ? "State / province" : "State / province (optional)"}
          </Label>
          <Input id={`${idPrefix}-region`} required={needsRegion} autoComplete="address-level1"
                 maxLength={ADDRESS_LIMITS.region} value={draft.region} onChange={set("region")} />
        </div>
        <div className="space-y-1">
          <Label htmlFor={`${idPrefix}-postal-code`}>Postal code</Label>
          <Input id={`${idPrefix}-postal-code`} required autoComplete="postal-code"
                 maxLength={ADDRESS_LIMITS.postal_code} value={draft.postal_code}
                 onChange={set("postal_code")} />
        </div>
        <div className="space-y-1">
          <Label htmlFor={`${idPrefix}-address-country`}>Country</Label>
          <NativeSelect id={`${idPrefix}-address-country`} required autoComplete="country"
                        value={draft.country} onChange={set("country")}>
            <option value="" disabled>Choose a country</option>
            {countries.map((c) => <option key={c.code} value={c.code}>{c.name}</option>)}
          </NativeSelect>
        </div>
      </div>
    </fieldset>
  );
}

export function TimezoneField({
  idPrefix,
  value,
  onChange,
}: {
  idPrefix: string;
  value: string;
  onChange: (zone: string) => void;
}) {
  const suggestion = timezoneSuggestion(value);
  return (
    <div className="space-y-1">
      <Label htmlFor={`${idPrefix}-timezone`}>Time zone</Label>
      <NativeSelect id={`${idPrefix}-timezone`} required value={value}
                    onChange={(e) => onChange(e.target.value)}>
        {timezoneOptions(value).map((zone) => (
          <option key={zone.value} value={zone.value}>{zone.label}</option>
        ))}
      </NativeSelect>
      <p className="text-xs text-muted-foreground">
        Your sending day and daily send approval follow this time zone.
      </p>
      {suggestion && (
        <button type="button" className="text-xs underline"
                onClick={() => onChange(suggestion)}>
          Use my browser&apos;s time zone ({suggestion.replace(/_/g, " ")})
        </button>
      )}
    </div>
  );
}
