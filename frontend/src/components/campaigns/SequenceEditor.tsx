"use client";

import { useId, useState } from "react";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import {
  appendSteps,
  isShapeLocked,
  removeStep,
  reorderSteps,
  SEQUENCE_EDIT_FALLBACK,
  sequenceEditErrorMessage,
  STEP_BRIEF_MAX_CHARS,
  type StepPatch,
  updateSequenceDetails,
  updateStep,
} from "@/lib/api/outreach";
import type { SequenceOut, SequenceStepOut } from "@/lib/api/types";
import { parseBookingUrl } from "@/components/campaigns/CreateSequenceModal";
import { Button } from "@/components/ui/button";
import { Modal } from "@/components/ui/dialog";
import { Input, Label, Textarea } from "@/components/ui/input";
import { useToast } from "@/components/ui/toast";

/** Edit an outreach sequence that already exists: its name, its booking link
 *  and every step's words, delay and follow-up settings; add a step at the
 *  end; and remove or move steps while the server still allows it.
 *
 *  THE RULE THIS SCREEN HAS TO TEACH, because it is the whole point of the
 *  feature and it is not obvious:
 *
 *    CONTENT (a step's brief, its delay, its follow-up settings, the
 *    sequence's name and booking link) is editable on a LIVE sequence. The
 *    email body is written at SEND time from the brief, so an edit reaches
 *    every message that has not gone out yet and cannot touch one already
 *    delivered. Adding a step at the end is allowed too -- it renumbers
 *    nothing, and running enrolments pick it up.
 *
 *    SHAPE (removing a step, moving one) RENUMBERS the steps, and a message
 *    that is already queued was placed against a step NUMBER. So the server
 *    refuses both once the sequence has sent anything or has anything queued,
 *    with 409 `sequence_shape_locked` and a sentence that names how many were
 *    sent and how many are pending.
 *
 *  We cannot know which of the two a sequence is in before trying: nothing in
 *  `SequenceOut` carries the sent/pending counts. So Remove and Move start
 *  enabled, and the FIRST shape refusal disables them for the rest of the
 *  session with the server's own sentence shown beside them. They are never
 *  hidden: a hidden control reads as a missing feature, which this repo has
 *  shipped twice (GAP-UI-01, GAP-UI-03).
 *
 *  Saving is per step, one PATCH for the one step the person changed -- never
 *  a whole-sequence PUT, which would reset fields nobody touched (M-75). */

/** One step as this form holds it. `stepNo` is the step's identity for every
 *  request; the position in the array is the order the person has arranged,
 *  which is a different thing until the order is saved. */
interface Row {
  stepNo: number;
  template: string;
  delayDays: string;
  followupEnabled: boolean;
  followupHours: string;
}

const FOLLOWUP_HOURS_DEFAULT = 72;
const DELAY_MAX = 60;
const FOLLOWUP_HOURS_MAX = 2160;

function toRow(step: SequenceStepOut): Row {
  return {
    stepNo: step.step_no,
    template: step.template,
    delayDays: String(step.delay_days),
    followupEnabled: step.followup_enabled ?? true,
    followupHours: String(step.followup_delay_hours ?? FOLLOWUP_HOURS_DEFAULT),
  };
}

/** A number field's value as a whole number, or null when it does not hold
 *  one yet.
 *
 *  `Number("")` is 0 and `Number.isInteger(0)` is true, so reading a cleared
 *  field straight made a half-typed delay look like a deliberate 0: the step
 *  was marked dirty with `{delay_days: 0}`, its own Save was disabled because
 *  the field is invalid, and "Save new order" was disabled telling the person
 *  to save or undo their step edits first -- advice they could not follow
 *  (M-76: a refusal that names an escape hatch unreachable in that state).
 *  An empty or unparseable field is "not typed yet", never a value. */
function wholeNumberOrNull(value: string): number | null {
  if (value.trim() === "") return null;
  const n = Number(value);
  return Number.isInteger(n) ? n : null;
}

/** What changed between the server's step and the row on screen, as the
 *  partial body to PATCH. Empty object = nothing to send. */
function changedFields(row: Row, step: SequenceStepOut): StepPatch {
  const patch: StepPatch = {};
  if (row.template !== step.template) patch.template = row.template;
  const delay = wholeNumberOrNull(row.delayDays);
  if (delay !== null && delay !== step.delay_days) patch.delay_days = delay;
  if (row.followupEnabled !== (step.followup_enabled ?? true)) {
    patch.followup_enabled = row.followupEnabled;
  }
  const hours = wholeNumberOrNull(row.followupHours);
  if (hours !== null && hours !== (step.followup_delay_hours ?? FOLLOWUP_HOURS_DEFAULT)) {
    patch.followup_delay_hours = hours;
  }
  return patch;
}

function delayInvalid(value: string): boolean {
  const n = Number(value);
  return value.trim() === "" || !Number.isInteger(n) || n < 0 || n > DELAY_MAX;
}

function hoursInvalid(value: string): boolean {
  const n = Number(value);
  return value.trim() === "" || !Number.isInteger(n) || n < 1 || n > FOLLOWUP_HOURS_MAX;
}

/** A signature of the steps as the server holds them, so the form resets
 *  itself when a save, a removal or a reorder changed them underneath it --
 *  and only then, so typing is never thrown away by a background refetch
 *  that changed nothing. */
function stepSignature(steps: readonly SequenceStepOut[]): string {
  return steps
    .map((s) => [
      s.step_no, s.delay_days, s.followup_enabled ?? true,
      s.followup_delay_hours ?? FOLLOWUP_HOURS_DEFAULT, s.template,
    ].join("\u0000"))
    .join("\u0001");
}

/** Whether a row still holds exactly what it was built from, field for field
 *  and character for character -- not `changedFields`, which is deliberately
 *  blind to a half-typed number (`wholeNumberOrNull`). A row with the delay
 *  cleared IS touched, so a re-sync must not refill it. */
function rowIsUntouched(row: Row, builtFrom: SequenceStepOut): boolean {
  const fresh = toRow(builtFrom);
  return row.template === fresh.template
    && row.delayDays === fresh.delayDays
    && row.followupEnabled === fresh.followupEnabled
    && row.followupHours === fresh.followupHours;
}

/** The rows to hold once the server's steps have changed underneath the form.
 *
 *  THE RULE, and why it is this and not "rebuild everything":
 *
 *    Saving ONE step invalidates `["sequences"]`, so the parent's
 *    `useSequences` (key `["sequences", strategyId]`, a prefix match) refetches
 *    and hands down a changed sequence. Rebuilding every row then discarded an
 *    unsaved rewrite of a DIFFERENT step with no toast and no warning -- the
 *    one defect here that costs a person real work.
 *
 *    So a row is rebuilt from the server only when the person has not touched
 *    it since it was built; a row they have edited and not saved is kept as
 *    typed, whatever the server now says, because their words are the only
 *    copy of that work.
 *
 *    EXCEPT when the step NUMBERS moved -- a removal or a reorder. Those
 *    renumber the form, so a row's edits no longer belong to the step its
 *    number names, and the whole form re-syncs to the server's numbering.
 *    That is what the reset was for and it is kept exactly. A step ADDED is
 *    not that: a new step always goes last, so the rows already on screen
 *    still name the same steps and only the new ones are built. */
function resyncRows(
  rows: Row[],
  steps: readonly SequenceStepOut[],
  builtFrom: readonly SequenceStepOut[],
): Row[] {
  // The rows still name the same steps in the same order when the server's
  // step numbers START with the ones on screen: equal lists mean a content
  // change, a longer one means steps were appended after them. Anything else
  // is a renumbering.
  const localNos = rows.map((r) => r.stepNo);
  const serverNos = steps.map((s) => s.step_no);
  const sameStepsInOrder =
    serverNos.length >= localNos.length && localNos.every((no, i) => serverNos[i] === no);
  if (!sameStepsInOrder) return steps.map(toRow);

  const serverByNo = new Map(steps.map((s) => [s.step_no, s]));
  const builtByNo = new Map(builtFrom.map((s) => [s.step_no, s]));
  const kept = rows.map((row) => {
    const server = serverByNo.get(row.stepNo);
    const built = builtByNo.get(row.stepNo);
    if (!server || !built) return row;
    return rowIsUntouched(row, built) ? toRow(server) : row;
  });
  return [...kept, ...steps.slice(localNos.length).map(toRow)];
}

export function SequenceEditor({
  sequence,
  onClose,
}: {
  sequence: SequenceOut;
  onClose: () => void;
}) {
  const toast = useToast();
  const qc = useQueryClient();
  const id = useId();

  const [name, setName] = useState(sequence.name);
  const [bookingUrl, setBookingUrl] = useState(sequence.booking_url ?? "");
  const [rows, setRows] = useState<Row[]>(() => sequence.steps.map(toRow));
  // The server's own sentence for the last refusal, kept on screen: a toast
  // alone is gone in a few seconds and a refusal changed nothing.
  const [error, setError] = useState<string | null>(null);
  // Set once the server has refused a shape change. Null = not refused yet.
  const [shapeLock, setShapeLock] = useState<string | null>(null);
  const [adding, setAdding] = useState<{ template: string; delayDays: string } | null>(null);
  const [confirmRemove, setConfirmRemove] = useState<number | null>(null);

  // React's own "adjusting state when a prop changes" pattern, during render
  // rather than in an effect: a save, a removal or a reorder changes the steps
  // underneath this form, and only then is the draft re-synced -- so a refetch
  // that changed nothing never throws away what someone is typing. The steps
  // the current rows were built from are kept beside the signature, because
  // `resyncRows` needs them to tell an edited row from an untouched one.
  const signature = stepSignature(sequence.steps);
  const [seen, setSeen] = useState<{ signature: string; steps: readonly SequenceStepOut[] }>(
    () => ({ signature, steps: sequence.steps }),
  );
  if (signature !== seen.signature) {
    setSeen({ signature, steps: sequence.steps });
    setRows((all) => resyncRows(all, sequence.steps, seen.steps));
    setConfirmRemove(null);
  }

  const byStepNo = new Map(sequence.steps.map((s) => [s.step_no, s]));
  const serverOrder = sequence.steps.map((s) => s.step_no);
  const localOrder = rows.map((r) => r.stepNo);
  const orderDirty = localOrder.join(",") !== serverOrder.join(",");
  const contentDirty = rows.some((row) => {
    const step = byStepNo.get(row.stepNo);
    return step ? Object.keys(changedFields(row, step)).length > 0 : false;
  });

  const trimmedName = name.trim();
  const bookingGiven = bookingUrl.trim() !== "";
  const parsedBookingUrl = parseBookingUrl(bookingUrl);
  const bookingInvalid = bookingGiven && parsedBookingUrl === null;

  /** The sequence's own fields as a PARTIAL body: only what differs from the
   *  server, for the same reason `changedFields` is partial. `PATCH
   *  /sequences/{id}` writes every key it is given, so sending both always
   *  made a rename re-write `booking_url` from whatever was on screen when
   *  the modal opened -- silently reverting a link changed meanwhile in
   *  another tab or through the connector (M-75).
   *
   *  An emptied field sends `booking_url: null`: clearing the link IS a
   *  change and the server needs the key to clear it. Omitting it would leave
   *  the old link in place while the field on screen looks cleared. */
  const detailsPatch: { name?: string; booking_url?: string | null } = {};
  if (trimmedName !== "" && trimmedName !== sequence.name) detailsPatch.name = trimmedName;
  if (!bookingInvalid) {
    const nextBooking = bookingGiven ? parsedBookingUrl : null;
    if (nextBooking !== (sequence.booking_url ?? null)) detailsPatch.booking_url = nextBooking;
  }
  const detailsDirty = Object.keys(detailsPatch).length > 0;

  function failed(e: unknown) {
    const message = sequenceEditErrorMessage(e);
    setError(message);
    toast(message, "error");
    if (isShapeLocked(e)) {
      setShapeLock(message);
      // The order on screen is not an order the server accepted, so it goes
      // back to the real one rather than sitting there looking applied. These
      // rows are built from the steps `seen` holds, so the next refetch reads
      // them as untouched and may re-sync them.
      setRows(sequence.steps.map(toRow));
      setConfirmRemove(null);
    }
  }

  function succeeded(message: string) {
    setError(null);
    toast(message, "success");
    qc.invalidateQueries({ queryKey: ["sequences"] });
  }

  const saveDetails = useMutation({
    mutationFn: () => updateSequenceDetails(sequence.id, detailsPatch),
    onSuccess: (updated) => {
      // The server's echo, not the local state: a value it normalised must
      // not stay on screen looking saved.
      setName(updated.name);
      setBookingUrl(updated.booking_url ?? "");
      succeeded("Sequence details saved.");
    },
    onError: failed,
  });

  const saveStep = useMutation({
    mutationFn: ({ stepNo, patch }: { stepNo: number; patch: StepPatch }) =>
      updateStep(sequence.id, stepNo, patch),
    onSuccess: (step) => {
      setRows((all) => all.map((r) => (r.stepNo === step.step_no ? toRow(step) : r)));
      succeeded(`Step ${step.step_no} saved.`);
    },
    onError: failed,
  });

  const addStep = useMutation({
    mutationFn: (step: { template: string; delayDays: string }) =>
      appendSteps(sequence.id, [{
        template: step.template.trim(),
        delay_days: Number(step.delayDays),
      }]),
    onSuccess: (result) => {
      setAdding(null);
      succeeded(
        `Step ${result.added_step_nos.join(", ")} added. `
        + `${result.enrollments.continuing} running enrolment(s) will receive it; `
        + `${result.enrollments.completed_not_resumed} already finished and will not.`,
      );
    },
    onError: failed,
  });

  const remove = useMutation({
    mutationFn: (stepNo: number) => removeStep(sequence.id, stepNo),
    onSuccess: (result) => {
      setConfirmRemove(null);
      succeeded(
        `Step ${result.removed_step_no} removed; ${result.step_count} step(s) left.`,
      );
    },
    onError: failed,
  });

  const saveOrder = useMutation({
    mutationFn: () => reorderSteps(sequence.id, localOrder),
    onSuccess: (result) => succeeded(`New step order saved (${result.step_count} steps).`),
    onError: failed,
  });

  const busy = saveDetails.isPending || saveStep.isPending || addStep.isPending
    || remove.isPending || saveOrder.isPending;

  function move(index: number, by: -1 | 1) {
    const to = index + by;
    if (to < 0 || to >= rows.length) return;
    setRows((all) => {
      const next = [...all];
      [next[index], next[to]] = [next[to], next[index]];
      return next;
    });
  }

  function close() {
    // Not while a request is in flight: its answer would land in a dialog
    // that is gone.
    if (busy) return;
    onClose();
  }

  const shapeReasonId = `${id}-shape`;
  const orderBlockedId = `${id}-order-blocked`;
  const lastStepReasonId = `${id}-last-step`;
  // A sequence must keep at least one step, so Remove is disabled on the last
  // one. The client knows that rule and the SERVER can never state it here --
  // the button is disabled before any request -- so the client states it, in
  // the server's own words, and the disabled button points at it exactly as
  // the shape-lock reason is wired. A control disabled with no reason on
  // screen reads as broken (GAP-UI-01, GAP-UI-03).
  const onlyOneStepLeft = rows.length === 1;
  // Saving the order renumbers the steps, so an unsaved edit on screen would
  // belong to a different step afterwards. One direction only: content saves
  // stay available while the order is unsaved, because until it is saved the
  // server's step numbers are still the true ones.
  const orderBlockedByEdits = contentDirty;

  return (
    <Modal
      open
      onClose={close}
      locked={busy}
      title={`Edit sequence — ${sequence.name}`}
      className="max-w-3xl"
    >
      <div className="space-y-4">
        <p className="rounded border border-border bg-muted/30 p-3 text-xs text-muted-foreground">
          A step&apos;s words, its delay and its follow-up settings can be changed at
          any time, this sequence included: each email is written from the brief
          when it is sent, so an edit reaches every message that has not gone out
          yet and nothing already delivered changes. A new step is always added at
          the end. Removing or moving a step renumbers them all, so the server
          refuses that once anything has been sent or queued.
        </p>

        {error && (
          <p role="alert" className="rounded border border-destructive p-3 text-sm text-destructive">
            {error}
          </p>
        )}

        {/* ---- the sequence itself ---------------------------------------- */}
        <section className="space-y-3 rounded border border-border p-3">
          <h3 className="text-sm font-semibold">Sequence</h3>
          <div>
            <Label htmlFor={`${id}-name`}>Name</Label>
            <Input
              id={`${id}-name`}
              value={name}
              maxLength={200}
              autoComplete="off"
              disabled={busy}
              aria-invalid={trimmedName === ""}
              onChange={(e) => setName(e.target.value)}
            />
            {trimmedName === "" && (
              <p role="alert" className="text-xs text-destructive">A name is required.</p>
            )}
          </div>
          <div>
            <Label htmlFor={`${id}-booking`}>Booking link</Label>
            <Input
              id={`${id}-booking`}
              type="url"
              inputMode="url"
              value={bookingUrl}
              maxLength={500}
              autoComplete="off"
              disabled={busy}
              aria-invalid={bookingInvalid}
              aria-describedby={`${id}-booking-help`}
              onChange={(e) => setBookingUrl(e.target.value)}
              placeholder="https://"
            />
            <p id={`${id}-booking-help`} className="text-xs text-muted-foreground">
              The link these emails may use to book a meeting. A link you type
              into a step can also be used by that step. Any other link is removed
              before sending, unless it points to your own business domain.
              Clearing this field removes it.
            </p>
            {bookingInvalid && (
              <p role="alert" className="text-xs text-destructive">
                Enter a full link starting with https:// (at most 500 characters).
              </p>
            )}
          </div>
          <div className="flex justify-end">
            <Button
              size="sm"
              disabled={busy || !detailsDirty || trimmedName === "" || bookingInvalid}
              onClick={() => saveDetails.mutate()}
            >
              {saveDetails.isPending ? "Saving…" : "Save sequence details"}
            </Button>
          </div>
        </section>

        {/* ---- the steps -------------------------------------------------- */}
        <section className="space-y-3">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <h3 className="text-sm font-semibold">Steps</h3>
            <div className="flex items-center gap-2">
              {orderDirty && (
                <Button
                  size="sm"
                  disabled={busy || !!shapeLock || orderBlockedByEdits}
                  aria-describedby={
                    shapeLock ? shapeReasonId : orderBlockedByEdits ? orderBlockedId : undefined
                  }
                  onClick={() => saveOrder.mutate()}
                >
                  {saveOrder.isPending ? "Saving order…" : "Save new order"}
                </Button>
              )}
              {orderDirty && (
                <Button
                  size="sm"
                  variant="outline"
                  disabled={busy}
                  onClick={() => setRows(sequence.steps.map(toRow))}
                >
                  Undo moves
                </Button>
              )}
            </div>
          </div>

          {shapeLock && (
            <p id={shapeReasonId} role="status"
               className="rounded border border-warning p-3 text-xs">
              {shapeLock}
            </p>
          )}
          {!shapeLock && onlyOneStepLeft && (
            <p id={lastStepReasonId} className="text-xs text-muted-foreground">
              {SEQUENCE_EDIT_FALLBACK.sequence_step_required}
            </p>
          )}
          {!shapeLock && orderBlockedByEdits && orderDirty && (
            <p id={orderBlockedId} className="text-xs text-muted-foreground">
              Save or undo your step edits first: saving a new order renumbers the
              steps, so an unsaved edit would end up on a different step.
            </p>
          )}

          <ol className="space-y-3">
            {rows.map((row, index) => {
              const step = byStepNo.get(row.stepNo);
              if (!step) return null;
              const patch = changedFields(row, step);
              const dirty = Object.keys(patch).length > 0;
              const badDelay = delayInvalid(row.delayDays);
              const badHours = row.followupEnabled && hoursInvalid(row.followupHours);
              const label = `step ${row.stepNo}`;
              return (
                <li key={row.stepNo} className="space-y-2 rounded border border-border bg-muted/20 p-3">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <p className="text-sm font-medium">
                      Position {index + 1}
                      <span className="ml-2 text-xs font-normal text-muted-foreground">
                        (step {row.stepNo}
                        {step.channel ? `, ${step.channel}` : ""}
                        {step.variant && step.variant !== "A" ? `, variant ${step.variant}` : ""})
                      </span>
                    </p>
                    <div className="flex items-center gap-1">
                      <Button
                        size="sm"
                        variant="outline"
                        aria-label={`Move ${label} up`}
                        aria-describedby={shapeLock ? shapeReasonId : undefined}
                        disabled={busy || !!shapeLock || index === 0}
                        onClick={() => move(index, -1)}
                      >
                        ↑
                      </Button>
                      <Button
                        size="sm"
                        variant="outline"
                        aria-label={`Move ${label} down`}
                        aria-describedby={shapeLock ? shapeReasonId : undefined}
                        disabled={busy || !!shapeLock || index === rows.length - 1}
                        onClick={() => move(index, 1)}
                      >
                        ↓
                      </Button>
                      <Button
                        size="sm"
                        variant="outline"
                        aria-label={`Remove ${label}`}
                        aria-describedby={
                          shapeLock
                            ? shapeReasonId
                            : onlyOneStepLeft ? lastStepReasonId : undefined
                        }
                        disabled={busy || !!shapeLock || onlyOneStepLeft}
                        onClick={() => setConfirmRemove(row.stepNo)}
                      >
                        Remove
                      </Button>
                    </div>
                  </div>

                  {confirmRemove === row.stepNo && (
                    // Not role="alert": the person opened this prompt by
                    // pressing Remove, so nothing needs announcing over what
                    // they are doing -- and while it was an alert,
                    // getByRole("alert") was ambiguous between it and the
                    // refusal banner above.
                    <div className="flex flex-wrap items-center justify-between gap-2 rounded border border-destructive p-2 text-xs">
                      <span>
                        Remove step {row.stepNo} permanently? The steps after it are
                        renumbered. Messages already queued are not changed by this
                        screen; the server refuses the removal if there are any.
                      </span>
                      <span className="flex gap-2">
                        <Button
                          size="sm"
                          variant="destructive"
                          disabled={busy}
                          onClick={() => remove.mutate(row.stepNo)}
                        >
                          {remove.isPending ? "Removing…" : "Confirm remove"}
                        </Button>
                        <Button size="sm" variant="outline" disabled={busy}
                                onClick={() => setConfirmRemove(null)}>
                          Keep it
                        </Button>
                      </span>
                    </div>
                  )}

                  <div>
                    <Label htmlFor={`${id}-brief-${row.stepNo}`}>Brief</Label>
                    <Textarea
                      id={`${id}-brief-${row.stepNo}`}
                      value={row.template}
                      rows={5}
                      maxLength={STEP_BRIEF_MAX_CHARS}
                      disabled={busy}
                      aria-invalid={row.template.trim() === ""}
                      aria-describedby={`${id}-brief-help-${row.stepNo}`}
                      onChange={(e) =>
                        setRows((all) => all.map((r) =>
                          r.stepNo === row.stepNo ? { ...r, template: e.target.value } : r))}
                      className="text-xs"
                    />
                    <p id={`${id}-brief-help-${row.stepNo}`} className="text-xs text-muted-foreground">
                      An instruction for writing this email, not the email itself:
                      leave out greetings, signatures, links and any claim about
                      the prospect.
                    </p>
                    {row.template.trim() === "" && (
                      <p role="alert" className="text-xs text-destructive">
                        A brief is required.
                      </p>
                    )}
                  </div>

                  <div className="flex flex-wrap items-end gap-4">
                    <div>
                      <Label htmlFor={`${id}-delay-${row.stepNo}`}>Delay (days)</Label>
                      <Input
                        id={`${id}-delay-${row.stepNo}`}
                        type="number"
                        min={0}
                        max={DELAY_MAX}
                        value={row.delayDays}
                        disabled={busy}
                        aria-invalid={badDelay}
                        onChange={(e) =>
                          setRows((all) => all.map((r) =>
                            r.stepNo === row.stepNo ? { ...r, delayDays: e.target.value } : r))}
                        className="w-24"
                      />
                    </div>
                    <label className="flex items-center gap-2 pb-2 text-xs">
                      <input
                        type="checkbox"
                        checked={row.followupEnabled}
                        disabled={busy}
                        aria-label={`Automatic follow-up for ${label}`}
                        className="h-3.5 w-3.5 accent-[rgb(var(--primary))]"
                        onChange={(e) =>
                          setRows((all) => all.map((r) =>
                            r.stepNo === row.stepNo
                              ? { ...r, followupEnabled: e.target.checked } : r))}
                      />
                      Auto follow-up
                    </label>
                    <div>
                      <Label htmlFor={`${id}-hours-${row.stepNo}`}>
                        After (hours of silence)
                      </Label>
                      <Input
                        id={`${id}-hours-${row.stepNo}`}
                        type="number"
                        min={1}
                        max={FOLLOWUP_HOURS_MAX}
                        value={row.followupHours}
                        disabled={busy || !row.followupEnabled}
                        aria-invalid={badHours}
                        onChange={(e) =>
                          setRows((all) => all.map((r) =>
                            r.stepNo === row.stepNo ? { ...r, followupHours: e.target.value } : r))}
                        className="w-24"
                      />
                    </div>
                    <div className="ml-auto pb-1">
                      <Button
                        size="sm"
                        disabled={
                          busy || !dirty || row.template.trim() === "" || badDelay || badHours
                        }
                        onClick={() => saveStep.mutate({ stepNo: row.stepNo, patch })}
                      >
                        {/* One mutation serves every step, so `isPending`
                            alone made all of them read "Saving…" at once;
                            react-query carries the variables of the call in
                            flight, which names the one step that is. */}
                        {saveStep.isPending && saveStep.variables?.stepNo === row.stepNo
                          ? "Saving…"
                          : `Save step ${row.stepNo}`}
                      </Button>
                    </div>
                  </div>
                  {badDelay && (
                    <p role="alert" className="text-xs text-destructive">
                      The delay is a whole number of days, 0 to {DELAY_MAX}.
                    </p>
                  )}
                  {badHours && (
                    <p role="alert" className="text-xs text-destructive">
                      The follow-up delay is a whole number of hours, 1 to{" "}
                      {FOLLOWUP_HOURS_MAX}.
                    </p>
                  )}
                </li>
              );
            })}
          </ol>

          {/* ---- add a step at the end ----------------------------------- */}
          {adding ? (
            <div className="space-y-2 rounded border border-border bg-muted/20 p-3">
              <h4 className="text-sm font-medium">New last step</h4>
              <Label htmlFor={`${id}-new-brief`}>Brief</Label>
              <Textarea
                id={`${id}-new-brief`}
                value={adding.template}
                rows={4}
                maxLength={STEP_BRIEF_MAX_CHARS}
                disabled={busy}
                aria-invalid={adding.template.trim() === ""}
                onChange={(e) => setAdding({ ...adding, template: e.target.value })}
                className="text-xs"
                placeholder="Email brief…"
              />
              <div className="flex flex-wrap items-end gap-3">
                <div>
                  <Label htmlFor={`${id}-new-delay`}>Delay (days)</Label>
                  <Input
                    id={`${id}-new-delay`}
                    type="number"
                    min={0}
                    max={DELAY_MAX}
                    value={adding.delayDays}
                    disabled={busy}
                    aria-invalid={delayInvalid(adding.delayDays)}
                    onChange={(e) => setAdding({ ...adding, delayDays: e.target.value })}
                    className="w-24"
                  />
                </div>
                <div className="ml-auto flex gap-2">
                  <Button
                    size="sm"
                    variant="outline"
                    disabled={busy}
                    onClick={() => setAdding(null)}
                  >
                    Cancel
                  </Button>
                  <Button
                    size="sm"
                    disabled={
                      busy || adding.template.trim() === "" || delayInvalid(adding.delayDays)
                    }
                    onClick={() => addStep.mutate(adding)}
                  >
                    {addStep.isPending ? "Adding…" : "Add step"}
                  </Button>
                </div>
              </div>
              <p className="text-xs text-muted-foreground">
                A new step always goes last. Leads still running this sequence
                receive it; anyone who already finished it does not.
              </p>
            </div>
          ) : (
            <Button
              size="sm"
              variant="outline"
              disabled={busy}
              onClick={() => setAdding({ template: "", delayDays: "3" })}
            >
              + Add step at the end
            </Button>
          )}
        </section>

        <div className="flex justify-end border-t border-border pt-3">
          <Button variant="outline" onClick={close} disabled={busy}>Close</Button>
        </div>
      </div>
    </Modal>
  );
}
