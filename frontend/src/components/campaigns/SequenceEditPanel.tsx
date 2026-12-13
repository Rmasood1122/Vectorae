"use client";

/** sequence-editing: owner/manager, or a member an owner or manager has
 *  granted `can_manage_sequences`, may rename a sequence, change its
 *  booking link, or edit a step's messaging brief and delay
 *  (sequence-permissions). Both are content, read when a message renders
 *  rather than when one is scheduled, so they stay editable at any status,
 *  launched or not (GAP-OUT-14, GAP-OUT-05/06).
 *
 *  `useCanManageSequences` fails OPEN while the workspace role hasn't
 *  loaded yet -- the same convention as AutoEnroll's
 *  `useAutoEnrollForbidden` -- because the server is the real gate (403
 *  `sequence_permission_required`). */

import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { getCurrentWorkspace } from "@/lib/api/workspaces";
import { atLeast } from "@/lib/workspace";
import { updateSequenceDetails, updateStepContent } from "@/lib/api/outreach";
import type { SequenceOut, SequenceStepOut } from "@/lib/api/types";
import { Button } from "@/components/ui/button";
import { Input, Label, Textarea } from "@/components/ui/input";
import { useToast } from "@/components/ui/toast";

export function useCanManageSequences(): boolean {
  const { data } = useQuery({ queryKey: ["workspace-current"], queryFn: getCurrentWorkspace });
  if (!data) return true;
  return atLeast(data.role, "manager") || data.can_manage_sequences;
}

/** Inline rename + booking-link editor, shown as an "Edit" button that
 *  opens a small form in place. */
export function SequenceNameEdit({ sequence }: { sequence: SequenceOut }) {
  const toast = useToast();
  const qc = useQueryClient();
  const canEdit = useCanManageSequences();
  const [editing, setEditing] = useState(false);
  const [name, setName] = useState(sequence.name);
  const [bookingUrl, setBookingUrl] = useState(sequence.booking_url ?? "");

  const save = useMutation({
    mutationFn: () => updateSequenceDetails(sequence.id, { name, bookingUrl }),
    onSuccess: () => {
      setEditing(false);
      qc.invalidateQueries({ queryKey: ["sequences"] });
      toast("Sequence updated", "success");
    },
    onError: (e) => toast((e as Error).message, "error"),
  });

  if (!canEdit) return null;
  if (!editing) {
    return (
      <Button variant="outline" size="sm" onClick={() => setEditing(true)}
              aria-label={`Edit ${sequence.name}`}>
        Edit
      </Button>
    );
  }
  return (
    <form className="mt-2 w-full space-y-2 rounded border border-border/60 bg-muted/30 p-2"
          aria-label={`Edit sequence ${sequence.name}`}
          onSubmit={(e) => { e.preventDefault(); save.mutate(); }}>
      <div>
        <Label htmlFor={`seq-name-${sequence.id}`}>Sequence name</Label>
        <Input id={`seq-name-${sequence.id}`} value={name} maxLength={200} required
               onChange={(e) => setName(e.target.value)} />
      </div>
      <div>
        <Label htmlFor={`seq-booking-${sequence.id}`}>Meeting link (booking URL)</Label>
        <Input id={`seq-booking-${sequence.id}`} value={bookingUrl}
               placeholder="https://calendly.com/you/intro"
               onChange={(e) => setBookingUrl(e.target.value)} />
      </div>
      <div className="flex gap-2">
        <Button type="submit" size="sm" disabled={save.isPending || !name.trim()}>
          Save
        </Button>
        <Button type="button" size="sm" variant="outline" onClick={() => {
          setEditing(false);
          setName(sequence.name);
          setBookingUrl(sequence.booking_url ?? "");
        }}>
          Cancel
        </Button>
      </div>
    </form>
  );
}

/** Inline editor for one step's messaging brief and delay, shown as a small
 *  "Edit" link beside the step. Channel/kind are shape, not content, and
 *  are not offered here (the server locks them once launched). */
export function StepContentEdit({ sequenceId, step }: {
  sequenceId: string;
  step: SequenceStepOut;
}) {
  const toast = useToast();
  const qc = useQueryClient();
  const canEdit = useCanManageSequences();
  const [editing, setEditing] = useState(false);
  const [template, setTemplate] = useState(step.template);
  const [delayDays, setDelayDays] = useState(String(step.delay_days));

  const save = useMutation({
    mutationFn: () => {
      const parsed = Number(delayDays);
      return updateStepContent(sequenceId, step.step_no, {
        template,
        delayDays: Number.isFinite(parsed) ? Math.max(0, Math.round(parsed)) : step.delay_days,
      });
    },
    onSuccess: () => {
      setEditing(false);
      qc.invalidateQueries({ queryKey: ["sequences"] });
      toast(`Step ${step.step_no} updated`, "success");
    },
    onError: (e) => toast((e as Error).message, "error"),
  });

  if (!canEdit) return null;
  if (!editing) {
    return (
      <button type="button" onClick={() => setEditing(true)}
              aria-label={`Edit step ${step.step_no}`}
              className="text-[11px] text-[rgb(var(--primary))] hover:underline">
        Edit
      </button>
    );
  }
  return (
    <form className="mt-1 space-y-1.5 rounded border border-border/60 bg-muted/30 p-2"
          aria-label={`Edit step ${step.step_no}`}
          onSubmit={(e) => { e.preventDefault(); save.mutate(); }}>
      <Textarea value={template} rows={3} required minLength={1}
                aria-label={`Messaging brief for step ${step.step_no}`}
                onChange={(e) => setTemplate(e.target.value)} />
      <label className="flex items-center gap-1.5 text-xs text-muted-foreground">
        Delay (days)
        <input type="number" min={0} max={60} value={delayDays}
               aria-label={`Delay in days for step ${step.step_no}`}
               onChange={(e) => setDelayDays(e.target.value)}
               className="h-7 w-16 rounded border border-border bg-card px-2 text-xs tabular-nums" />
      </label>
      <div className="flex gap-2">
        <Button type="submit" size="sm" disabled={save.isPending || !template.trim()}>
          Save
        </Button>
        <Button type="button" size="sm" variant="outline" onClick={() => {
          setEditing(false);
          setTemplate(step.template);
          setDelayDays(String(step.delay_days));
        }}>
          Cancel
        </Button>
      </div>
    </form>
  );
}
