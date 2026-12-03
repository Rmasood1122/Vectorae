"use client";

/** Standing sequence: "enrol new verified leads automatically"
 *  (docs/features/standing-sequence.md).
 *
 *  Three pieces, shared by sequence creation and the sequence card:
 *    - AutoEnrollConfirmation: the days field and the confirmation step;
 *    - AutoEnrollSwitch: the switch on an existing sequence (PATCH);
 *    - AutoEnrollStatus: until when it is on, the last run, and why a run
 *      enrolled nobody.
 *
 *  THE CONFIRMATION TEXT IS THE SERVER'S. It is legal wording, versioned, and
 *  stored with the confirmation (standing_enrollment.TEXT / VERSION). It is
 *  fetched and shown word for word, and the version served with it is the
 *  one sent back -- never a copy kept here, which would let a person confirm
 *  one text while the server records another. Until it has loaded, nothing
 *  can be switched on. */

import { useEffect, useId, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  AUTO_ENROLL_QUIET_REASONS,
  type AutoEnrollOn,
  type StandingLawfulBasis,
  autoEnrollReasonText,
  getStandingLawfulBasis,
  setAutoEnroll,
  standingErrorMessage,
} from "@/lib/api/outreach";
import { getCurrentWorkspace } from "@/lib/api/workspaces";
import type { SequenceOut } from "@/lib/api/types";
import { atLeast } from "@/lib/workspace";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Modal } from "@/components/ui/dialog";
import { Input, Label } from "@/components/ui/input";
import { useToast } from "@/components/ui/toast";
import { cn } from "@/lib/utils";

export const AUTO_ENROLL_LABEL = "Enrol new verified leads automatically";
export const AUTO_ENROLL_ROLE_HINT =
  "Only the account owner or a workspace manager can switch automatic enrolment on.";
export const AUTO_ENROLL_EMAIL_HINT =
  "Automatic enrolment is for email sequences only for now.";
/** Switching off, in the confirmation text's own terms (its last sentence). */
export const AUTO_ENROLL_OFF_TEXT =
  "Switching automatic enrolment off stops new enrolments only. People already " +
  "enrolled keep receiving the remaining steps of this sequence unless you remove " +
  "them or pause the campaign.";

export function useStandingLawfulBasis(enabled = true) {
  return useQuery({
    queryKey: ["standing-lawful-basis"],
    queryFn: getStandingLawfulBasis,
    enabled,
    // Not cached for the session: the version must be the server's current
    // one at the moment a person confirms.
    staleTime: 0,
  });
}

/** True when the signed-in person's role is KNOWN to be one the server
 *  refuses (403 standing_enrollment_forbidden: below manager). While the
 *  role is unknown the control stays usable and the server decides. */
export function useAutoEnrollForbidden(): boolean {
  const { data } = useQuery({ queryKey: ["workspace-current"], queryFn: getCurrentWorkspace });
  return data?.role !== undefined && !atLeast(data.role, "manager");
}

/** What the person has entered. `days: null` = untouched, so the server's
 *  default applies. `confirmedVersion` is the version of the text that was
 *  ON SCREEN when the box was ticked: a tick is a confirmation of that text
 *  and of no other. `textChanged` is set when a tick was withdrawn because
 *  the server's text changed under it, so the person is told why. */
export interface AutoEnrollDraft {
  days: string | null;
  confirmed: boolean;
  confirmedVersion: string | null;
  textChanged?: boolean;
}

export const EMPTY_AUTO_ENROLL_DRAFT: AutoEnrollDraft = {
  days: null, confirmed: false, confirmedVersion: null,
};

/** The draft with its tick withdrawn (switching off, or a changed text). */
export function withoutTick(draft: AutoEnrollDraft, textChanged = false): AutoEnrollDraft {
  return { ...draft, confirmed: false, confirmedVersion: null, textChanged };
}

function parseDays(draft: AutoEnrollDraft, basis: StandingLawfulBasis): number | null {
  if (draft.days === null) return basis.default_days;
  const text = draft.days.trim();
  if (!/^\d+$/.test(text)) return null;
  const days = Number(text);
  return days >= 1 && days <= basis.max_days ? days : null;
}

/** What to send, or null while it may not be sent: the text has not loaded,
 *  the days are out of range, the box is not ticked -- or it was ticked for
 *  a different version of the text than the one the server serves now (the
 *  text is refetched; a tick must not be sent with a version it was not
 *  given for). The version sent is the one that was ticked. */
export function resolveAutoEnroll(
  draft: AutoEnrollDraft,
  basis: StandingLawfulBasis | undefined,
): AutoEnrollOn | null {
  if (!basis || !draft.confirmed) return null;
  if (draft.confirmedVersion !== basis.version) return null;
  const days = parseDays(draft, basis);
  return days === null ? null : { days, confirmedVersion: draft.confirmedVersion };
}

/** The days field, the server's confirmation text and its checkbox. */
export function AutoEnrollConfirmation({
  draft,
  onChange,
  disabled = false,
}: {
  draft: AutoEnrollDraft;
  onChange: (next: AutoEnrollDraft) => void;
  disabled?: boolean;
}) {
  const id = useId();
  const basis = useStandingLawfulBasis();

  // The text is refetched (it is never cached for the session). If it comes
  // back as another version while the box is ticked, the tick was for words
  // that are no longer on screen: withdraw it and ask again.
  const currentVersion = basis.data?.version;
  const tickIsStale = draft.confirmed && currentVersion !== undefined
    && draft.confirmedVersion !== currentVersion;
  useEffect(() => {
    if (tickIsStale) onChange(withoutTick(draft, true));
  }, [tickIsStale, draft, onChange]);

  if (basis.isLoading) {
    return <p role="status" className="text-sm text-muted-foreground">Loading the confirmation text…</p>;
  }
  if (!basis.data) {
    return (
      <div role="alert" className="space-y-2 text-sm text-destructive">
        <p>
          Could not load the confirmation text, so automatic enrolment cannot be
          switched on right now.
        </p>
        <Button type="button" variant="outline" size="sm" onClick={() => basis.refetch()}>
          Try again
        </Button>
      </div>
    );
  }

  const { text, version, default_days: defaultDays, max_days: maxDays } = basis.data;
  const daysInvalid = parseDays(draft, basis.data) === null;

  return (
    <div className="space-y-3">
      <div>
        <Label htmlFor={`${id}-days`}>Enrol automatically for (days, 1 to {maxDays})</Label>
        <Input
          id={`${id}-days`}
          type="number"
          inputMode="numeric"
          min={1}
          max={maxDays}
          step={1}
          value={draft.days ?? String(defaultDays)}
          disabled={disabled}
          aria-invalid={daysInvalid}
          aria-describedby={`${id}-days-help`}
          onChange={(e) => onChange({ ...draft, days: e.target.value })}
          className="w-28"
        />
        <p id={`${id}-days-help`} className="text-xs text-muted-foreground">
          Counted from the moment you confirm. After that nobody new is enrolled.
        </p>
        {daysInvalid && (
          <p role="alert" className="text-xs text-destructive">
            Enter a whole number of days between 1 and {maxDays}.
          </p>
        )}
      </div>

      <p id={`${id}-text`} data-testid="standing-lawful-basis-text"
         className="rounded border border-border bg-muted/30 p-3 text-sm">
        {text}
      </p>
      {draft.textChanged && !draft.confirmed && (
        <p role="alert" className="text-sm text-destructive">
          The confirmation text has changed since you ticked the box. Read the
          text above again and confirm it.
        </p>
      )}
      <div className="flex items-start gap-2 text-sm">
        <Checkbox
          id={`${id}-confirm`}
          checked={draft.confirmed && !tickIsStale}
          disabled={disabled}
          onCheckedChange={(confirmed) => onChange(confirmed
            // Recorded with the version of the text shown at this moment.
            ? { ...draft, confirmed: true, confirmedVersion: version, textChanged: false }
            : withoutTick(draft))}
          aria-describedby={`${id}-text`}
          className="mt-0.5"
        />
        <label htmlFor={`${id}-confirm`}>I confirm the statement above</label>
      </div>
    </div>
  );
}

/** An on/off switch: a real button with role="switch", labelled by the text
 *  beside it, so it works with a keyboard and says its state to a screen
 *  reader in words ("on" / "off" is also written next to it). */
export function SwitchControl({
  checked,
  onToggle,
  disabled = false,
  label,
  describedBy,
}: {
  checked: boolean;
  onToggle: () => void;
  disabled?: boolean;
  label: string;
  describedBy?: string;
}) {
  const id = useId();
  return (
    <div className="flex items-center gap-2 text-sm">
      <button
        type="button"
        role="switch"
        aria-checked={checked}
        aria-labelledby={`${id}-label`}
        aria-describedby={describedBy}
        disabled={disabled}
        onClick={onToggle}
        className={cn(
          "relative inline-flex h-6 w-11 shrink-0 items-center rounded-full border border-border transition-colors motion-reduce:transition-none",
          "focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary focus-visible:ring-offset-2",
          "disabled:cursor-not-allowed disabled:opacity-50",
          checked ? "bg-primary" : "bg-muted",
        )}
      >
        <span
          aria-hidden="true"
          className={cn(
            "inline-block h-4 w-4 rounded-full bg-card shadow transition-transform motion-reduce:transition-none",
            checked ? "translate-x-6" : "translate-x-1",
          )}
        />
      </button>
      <span id={`${id}-label`} className="font-medium">{label}</span>
      <span aria-hidden="true" className="text-xs text-muted-foreground">
        {checked ? "On" : "Off"}
      </span>
    </div>
  );
}

function isEmailOnly(sequence: SequenceOut): boolean {
  return sequence.channel === "email"
    && sequence.steps.every((step) => !step.channel || step.channel === "email");
}

type Asking = "on" | "renew" | "off" | null;

/** The switch on an existing sequence. On asks for the confirmation; off is
 *  a plain confirm. A refusal shows the server's own sentence in the dialog. */
export function AutoEnrollSwitch({
  strategyId,
  sequence,
}: {
  strategyId: string;
  sequence: SequenceOut;
}) {
  const hintId = useId();
  const toast = useToast();
  const qc = useQueryClient();
  const [asking, setAsking] = useState<Asking>(null);
  const [draft, setDraft] = useState<AutoEnrollDraft>(EMPTY_AUTO_ENROLL_DRAFT);
  const [error, setError] = useState<string | null>(null);
  const basis = useStandingLawfulBasis(asking === "on" || asking === "renew");
  const forbidden = useAutoEnrollForbidden();

  const on = !!sequence.auto_enroll;
  const emailOnly = isEmailOnly(sequence);
  const maySwitchOn = emailOnly && !forbidden;
  const hint = !emailOnly ? AUTO_ENROLL_EMAIL_HINT : forbidden ? AUTO_ENROLL_ROLE_HINT : null;

  const change = useMutation({
    mutationFn: (next: AutoEnrollOn | false) => setAutoEnroll(sequence.id, next),
    onSuccess: (_updated, next) => {
      qc.invalidateQueries({ queryKey: ["sequences", strategyId] });
      toast(
        next === false
          ? `Automatic enrolment is off for “${sequence.name}”.`
          : `Automatic enrolment is on for “${sequence.name}” for ${next.days} day(s).`,
        "success",
      );
      close(true);
    },
    onError: (err) => setError(standingErrorMessage(err)),
  });

  function open(next: Exclude<Asking, null>) {
    setDraft(EMPTY_AUTO_ENROLL_DRAFT);
    setError(null);
    setAsking(next);
  }

  function close(force = false) {
    if (change.isPending && !force) return;
    setAsking(null);
    setError(null);
  }

  const ready = resolveAutoEnroll(draft, basis.data);

  return (
    <div className="space-y-1">
      <div className="flex flex-wrap items-center gap-3">
        <SwitchControl
          checked={on}
          label={AUTO_ENROLL_LABEL}
          describedBy={hint ? hintId : undefined}
          // Off is always allowed (anyone who can edit the sequence may stop
          // new enrolments); on only for an email sequence and a role the
          // server accepts.
          disabled={change.isPending || (!on && !maySwitchOn)}
          onToggle={() => open(on ? "off" : "on")}
        />
        {on && maySwitchOn && (
          <Button type="button" variant="outline" size="sm" onClick={() => open("renew")}
                  aria-label={`Change end date of automatic enrolment for ${sequence.name}`}>
            Change end date
          </Button>
        )}
      </div>
      {hint && (
        <p id={hintId} className="text-xs text-muted-foreground">
          {hint}{on ? " It can still be switched off." : ""}
        </p>
      )}

      {(asking === "on" || asking === "renew") && (
        <Modal
          open
          onClose={() => close()}
          // Escape must not close it mid-save: the answer (or the server's
          // refusal) would land in a dialog that is no longer shown.
          locked={change.isPending}
          title={asking === "on"
            ? `Enrol new verified leads automatically — ${sequence.name}`
            : `New end date for automatic enrolment — ${sequence.name}`}
        >
          <div className="space-y-4">
            {asking === "renew" && (
              <p className="text-sm text-muted-foreground">
                The new period is counted from now, and needs your confirmation again.
              </p>
            )}
            <AutoEnrollConfirmation draft={draft} onChange={setDraft}
                                    disabled={change.isPending} />
            {error && <p role="alert" className="text-sm text-destructive">{error}</p>}
            <div className="flex justify-end gap-2">
              <Button type="button" variant="outline" onClick={() => close()}
                      disabled={change.isPending}>
                Cancel
              </Button>
              <Button type="button" disabled={!ready || change.isPending}
                      onClick={() => { if (ready) { setError(null); change.mutate(ready); } }}>
                {change.isPending ? "Saving…" : asking === "on" ? "Switch on" : "Confirm new end date"}
              </Button>
            </div>
          </div>
        </Modal>
      )}

      {asking === "off" && (
        <Modal open onClose={() => close()} locked={change.isPending}
               title={`Switch automatic enrolment off — ${sequence.name}`}>
          <div className="space-y-4">
            <p className="text-sm">{AUTO_ENROLL_OFF_TEXT}</p>
            {error && <p role="alert" className="text-sm text-destructive">{error}</p>}
            <div className="flex justify-end gap-2">
              <Button type="button" variant="outline" onClick={() => close()}
                      disabled={change.isPending}>
                Cancel
              </Button>
              <Button type="button" disabled={change.isPending}
                      onClick={() => { setError(null); change.mutate(false); }}>
                {change.isPending ? "Saving…" : "Switch off"}
              </Button>
            </div>
          </div>
        </Modal>
      )}
    </div>
  );
}

function formatDate(iso: string): string {
  return new Date(iso).toLocaleDateString();
}

/** The headline: is it on, and until when. An end date that has passed is
 *  never called "on" -- the server enrols nobody after it. */
function headline(sequence: SequenceOut, now: number): string {
  const endsAt = sequence.auto_enroll_ends_at;
  if (!sequence.auto_enroll) return "Auto-enrol off";
  if (!endsAt) return "Auto-enrol is on with no end date on record, so nobody is enrolled";
  return new Date(endsAt).getTime() > now
    ? `Auto-enrol on until ${formatDate(endsAt)}`
    : `Auto-enrol period ended ${formatDate(endsAt)} — nobody new is enrolled`;
}

/** The status line on a sequence card. Renders nothing for a sequence that
 *  never had automatic enrolment. */
export function AutoEnrollStatus({ sequence }: { sequence: SequenceOut }) {
  // Read once per mount: a render must not depend on the clock.
  const [now] = useState(() => Date.now());
  const lastRunAt = sequence.auto_enroll_last_run_at;
  if (!sequence.auto_enroll && !sequence.auto_enroll_ends_at && !lastRunAt) return null;

  const reason = sequence.auto_enroll_last_reason ?? null;
  const reasonText = autoEnrollReasonText(reason);
  const enrolled = sequence.auto_enroll_last_enrolled ?? 0;
  const stopped = reason !== null && !AUTO_ENROLL_QUIET_REASONS.includes(reason);
  // Eligible leads the pacing caps left for the next run. They are not lost,
  // and without this line "enrolled 50 leads" reads as "that was all of them".
  const heldBack = lastRunAt ? (sequence.auto_enroll_last_held_back ?? 0) : 0;

  return (
    <div className="space-y-0.5 text-xs" data-testid="auto-enroll-status">
      <p className="font-medium">{headline(sequence, now)}</p>
      {lastRunAt ? (
        <p data-testid="auto-enroll-last-run"
           className={stopped ? "text-destructive" : "text-muted-foreground"}>
          Last run {new Date(lastRunAt).toLocaleString()}:{" "}
          {reasonText
            ? `enrolled nobody — ${reasonText}`
            : `enrolled ${enrolled} ${enrolled === 1 ? "lead" : "leads"}.`}
        </p>
      ) : sequence.auto_enroll ? (
        <p className="text-muted-foreground">
          No run yet. Leads are enrolled when a lead search finishes or when you run the pipeline.
        </p>
      ) : null}
      {heldBack > 0 && (
        <p data-testid="auto-enroll-held-back" className="text-muted-foreground">
          {heldBack} more {heldBack === 1 ? "is" : "are"} waiting for the next run.
        </p>
      )}
    </div>
  );
}
