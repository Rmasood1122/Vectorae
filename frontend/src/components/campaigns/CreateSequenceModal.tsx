"use client";

import { useId, useState } from "react";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { createSequence, standingErrorMessage } from "@/lib/api/outreach";
import {
  AUTO_ENROLL_LABEL,
  AUTO_ENROLL_ROLE_HINT,
  AutoEnrollConfirmation,
  type AutoEnrollDraft,
  EMPTY_AUTO_ENROLL_DRAFT,
  SwitchControl,
  resolveAutoEnroll,
  useAutoEnrollForbidden,
  useStandingLawfulBasis,
  withoutTick,
} from "@/components/campaigns/AutoEnroll";
import { useToast } from "@/components/ui/toast";
import { Button } from "@/components/ui/button";
import { Modal } from "@/components/ui/dialog";
import { Input, Label, Textarea } from "@/components/ui/input";

interface CreateSequenceModalProps {
  strategyId: string;
  onClose: () => void;
  onSuccess: () => void;
}

interface Step {
  step_no: number;
  template: string;
  delay_days: number;
}

/** The steps a new sequence starts with.
 *
 *  A step's text is a BRIEF: the instruction the AI writes each lead's email
 *  from (the server personalises it per lead), not the email itself. So these
 *  are short, generic instructions and nothing else -- no company or person
 *  name, no greeting or signature, no link and no claim about the sender or
 *  the prospect. Every account starts from the same text, and whatever is
 *  here is what a client's prospects would be written to from. The delays
 *  are the cadence the form has always offered (day 0, +3, +6). */
export const DEFAULT_STEPS: readonly Step[] = [
  {
    step_no: 1,
    template:
      "Write a short first email that introduces what we offer and why it may be "
      + "relevant to this person's role and company. End with one simple question "
      + "asking whether a short conversation would be useful.",
    delay_days: 0,
  },
  {
    step_no: 2,
    template:
      "Write a brief follow-up to the first email. Add one new, useful point rather "
      + "than repeating the first message, and ask again whether a short conversation "
      + "would be useful.",
    delay_days: 3,
  },
  {
    step_no: 3,
    template:
      "Write a short, polite final note. Say this is the last message unless they "
      + "would like to talk, and make it easy to reply either way.",
    delay_days: 6,
  },
];

/** SequenceCreate.booking_url is `max_length=500` (app/api/sequences.py). */
const BOOKING_URL_MAX = 500;

/** A booking link as it will be sent, or null when it cannot be one: it must
 *  be a full web address (http or https) with a host, at most 500 characters.
 *  The server stores the string as given and the email renderer keeps only
 *  links that match it, so a value that is not a link would silently leave
 *  every email without one. */
export function parseBookingUrl(value: string): string | null {
  const text = value.trim();
  if (!text || text.length > BOOKING_URL_MAX || /\s/.test(text)) return null;
  if (!/^https?:\/\//i.test(text)) return null;
  try {
    const url = new URL(text);
    const isWeb = url.protocol === "https:" || url.protocol === "http:";
    return isWeb && url.hostname.includes(".") ? text : null;
  } catch {
    return null;
  }
}

export function CreateSequenceModal({
  strategyId,
  onClose,
  onSuccess,
}: CreateSequenceModalProps) {
  const toast = useToast();
  const qc = useQueryClient();
  const id = useId();
  // Empty on purpose: a prefilled name is a name somebody did not choose.
  const [name, setName] = useState("");
  const [bookingUrl, setBookingUrl] = useState("");
  const [durationDays, setDurationDays] = useState("");
  // Standing sequence (docs/features/standing-sequence.md). This modal only
  // creates EMAIL sequences (createSequence sends channel "email"), so the
  // switch is always offered here; the role is the only thing that hides it.
  const autoEnrollHintId = useId();
  const [autoEnroll, setAutoEnroll] = useState(false);
  const [autoEnrollDraft, setAutoEnrollDraft] =
    useState<AutoEnrollDraft>(EMPTY_AUTO_ENROLL_DRAFT);
  const [error, setError] = useState<string | null>(null);
  const autoEnrollForbidden = useAutoEnrollForbidden();
  const standingBasis = useStandingLawfulBasis(autoEnroll);
  const autoEnrollReady = resolveAutoEnroll(autoEnrollDraft, standingBasis.data);
  const [steps, setSteps] = useState<Step[]>(() => DEFAULT_STEPS.map((step) => ({ ...step })));

  const trimmedName = name.trim();
  const bookingGiven = bookingUrl.trim() !== "";
  const parsedBookingUrl = parseBookingUrl(bookingUrl);
  const bookingInvalid = bookingGiven && parsedBookingUrl === null;
  // With the switch on, nothing is created until the server's text has been
  // confirmed: the route would answer 422 standing_confirmation_required.
  const canCreate = trimmedName !== "" && !bookingInvalid
    && (!autoEnroll || autoEnrollReady !== null);

  const parsedDays = Number(durationDays);
  const campaignDurationDays = durationDays.trim() && Number.isFinite(parsedDays)
    && parsedDays >= 1 && parsedDays <= 365
    ? Math.floor(parsedDays) : undefined;

  const create = useMutation({
    mutationFn: () =>
      createSequence(strategyId, {
        name: trimmedName,
        steps: steps.map(({ step_no, template, delay_days }) => ({
          step_no,
          template,
          delay_days,
        })),
        bookingUrl: parsedBookingUrl ?? undefined,
        campaignDurationDays,
        autoEnroll: autoEnroll && autoEnrollReady ? autoEnrollReady : undefined,
      }),
    onSuccess: () => {
      toast("Sequence created!", "success");
      qc.invalidateQueries({ queryKey: ["sequences"] });
      onSuccess();
    },
    onError: (e) => {
      // The server's own sentence, kept on screen: a refusal here creates
      // nothing, and a toast alone is gone in a few seconds.
      const message = standingErrorMessage(e);
      setError(message);
      toast(message, "error");
    },
  });

  function submit() {
    if (!canCreate || create.isPending) return;
    setError(null);
    create.mutate();
  }

  function close() {
    // Not while the request is in flight: whether it was created would be
    // answered into a dialog that is gone.
    if (create.isPending) return;
    onClose();
  }

  return (
    // The app's one modal (native <dialog>): the dialog role, Escape, the
    // rest of the page inert, focus moved in and returned to the opener.
    <Modal open onClose={close} locked={create.isPending} title="Create sequence"
           className="max-w-2xl">
      <form
        noValidate
        className="space-y-4"
        onSubmit={(e) => { e.preventDefault(); submit(); }}
      >
        <div>
          <Label htmlFor={`${id}-name`}>Sequence name</Label>
          <Input
            id={`${id}-name`}
            value={name}
            required
            aria-required="true"
            maxLength={200}
            autoComplete="off"
            onChange={(e) => setName(e.target.value)}
            placeholder="e.g. Spring outreach"
          />
        </div>

        <div>
          <Label htmlFor={`${id}-booking`}>Booking link (optional)</Label>
          <Input
            id={`${id}-booking`}
            type="url"
            inputMode="url"
            value={bookingUrl}
            maxLength={BOOKING_URL_MAX}
            autoComplete="off"
            aria-invalid={bookingInvalid}
            aria-describedby={`${id}-booking-help`}
            onChange={(e) => setBookingUrl(e.target.value)}
            placeholder="https://"
          />
          <p id={`${id}-booking-help`} className="text-xs text-muted-foreground">
            The link these emails may use to book a meeting. Links typed into a
            step below are removed before an email is sent, unless they are this
            link or point to your own business domain. It can only be set here,
            when the sequence is created.
          </p>
          {bookingInvalid && (
            <p role="alert" className="text-xs text-destructive">
              Enter a full link starting with https:// (at most {BOOKING_URL_MAX} characters).
            </p>
          )}
        </div>

        <div>
          <Label htmlFor={`${id}-duration`}>
            Run this campaign for (days, optional — leave blank for no limit)
          </Label>
          <Input
            id={`${id}-duration`}
            type="number"
            min={1}
            max={365}
            value={durationDays}
            onChange={(e) => setDurationDays(e.target.value)}
            placeholder="e.g. 30"
            className="w-28"
          />
        </div>

        <div className="space-y-3 border-t pt-4">
          <SwitchControl
            checked={autoEnroll}
            label={AUTO_ENROLL_LABEL}
            describedBy={autoEnrollHintId}
            disabled={autoEnrollForbidden || create.isPending}
            onToggle={() => {
              // Switching off withdraws the tick: a confirmation is given
              // for the text on screen, not carried over.
              setAutoEnroll((was) => !was);
              setAutoEnrollDraft((d) => withoutTick(d));
            }}
          />
          <p id={autoEnrollHintId} className="text-xs text-muted-foreground">
            {autoEnrollForbidden
              ? AUTO_ENROLL_ROLE_HINT
              : "One sequence per strategy can do this. Leave it off to enrol leads yourself."}
          </p>
          {autoEnroll && !autoEnrollForbidden && (
            <AutoEnrollConfirmation
              draft={autoEnrollDraft}
              onChange={setAutoEnrollDraft}
              disabled={create.isPending}
            />
          )}
        </div>

        <div className="space-y-3 border-t pt-4">
          <h3 className="text-sm font-semibold">Steps</h3>
          <p className="text-xs text-muted-foreground">
            Each step is a brief: an instruction for writing that email, which is
            then written for each lead. It is not the email itself, so leave out
            greetings, signatures and links.
          </p>
          {steps.map((step, idx) => (
            <div key={step.step_no} className="space-y-2 rounded border bg-muted/30 p-3">
              <div className="flex items-center justify-between">
                <Label htmlFor={`${id}-brief-${step.step_no}`}>Step {step.step_no} brief</Label>
                <div className="flex items-center gap-2">
                  <Input
                    type="number"
                    aria-label={`Step ${step.step_no} delay in days`}
                    value={step.delay_days}
                    onChange={(e) => {
                      const next = Number(e.target.value);
                      setSteps((all) => all.map((s, i) => (i === idx ? { ...s, delay_days: next } : s)));
                    }}
                    className="w-20"
                    min="0"
                    max="60"
                  />
                  <span className="text-xs text-muted-foreground">days delay</span>
                </div>
              </div>
              <Textarea
                id={`${id}-brief-${step.step_no}`}
                value={step.template}
                onChange={(e) => {
                  const next = e.target.value;
                  setSteps((all) => all.map((s, i) => (i === idx ? { ...s, template: next } : s)));
                }}
                placeholder="Email brief..."
                className="text-xs"
                rows={4}
              />
            </div>
          ))}
        </div>

        {error && (
          <p role="alert" className="text-sm text-destructive">{error}</p>
        )}

        <div className="flex justify-end gap-2 pt-4">
          <Button type="button" variant="outline" onClick={close} disabled={create.isPending}>
            Cancel
          </Button>
          <Button type="submit" disabled={!canCreate || create.isPending}>
            {create.isPending ? "Creating..." : "Create sequence"}
          </Button>
        </div>
      </form>
    </Modal>
  );
}
