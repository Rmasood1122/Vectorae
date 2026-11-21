"use client";

import { CHANNEL_MODE_LABELS, type ChannelMode } from "@/lib/autopilot";

const HINTS: Record<ChannelMode, string> = {
  email: "No WhatsApp, LinkedIn or anything else to set up: a connected mailbox is enough.",
  all: "Email first; LinkedIn and WhatsApp join as each is set up.",
};

/** Which channels Autopilot may use. Changing it changes the text the person
 *  confirms, so the caller must clear the confirmation when it changes. */
export function ChannelModeChoice({ value, onChange, name, disabled }: {
  value: ChannelMode;
  onChange: (mode: ChannelMode) => void;
  /** Unique per page: two groups on one page must not share a radio name. */
  name: string;
  disabled?: boolean;
}) {
  return (
    <fieldset className="space-y-1" disabled={disabled}>
      <legend className="text-xs font-medium">Channels Autopilot uses</legend>
      {(["email", "all"] as const).map((mode) => (
        <label key={mode} className="flex items-start gap-2">
          <input type="radio" name={name} className="mt-1" checked={value === mode}
                 onChange={() => onChange(mode)} />
          <span>
            <span className="font-medium">{CHANNEL_MODE_LABELS[mode]}</span>
            <span className="block text-xs text-muted-foreground">{HINTS[mode]}</span>
          </span>
        </label>
      ))}
    </fieldset>
  );
}
