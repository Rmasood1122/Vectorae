"use client";

import { useState } from "react";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { updateFollowupSettings } from "@/lib/api/campaigns";
import type { SequenceOut, SequenceStepOut } from "@/lib/api/types";
import { Badge, statusTone } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { useToast } from "@/components/ui/toast";
import { AutoEnrollStatus, AutoEnrollSwitch } from "@/components/campaigns/AutoEnroll";
import { SequenceEditor } from "@/components/campaigns/SequenceEditor";
import { SequenceReviewPanel } from "@/components/campaigns/SequenceReviewPanel";

/** One sequence's card on the Campaigns page: its status and controls, its
 *  standing-enrolment switch, its steps, and the editor.
 *
 *  Extracted from app/(app)/campaigns/page.tsx when the Edit button was added
 *  (the page was already 568 lines). Behaviour is unchanged apart from that
 *  button and the editor it opens. */

/** The toggle and delay for ONE step's automatic follow-up.
 *
 *  WHY THE COPY LABOURS THE DIFFERENCE FROM delay_days: they are two timers on
 *  the same row, and confusing them produces exactly the wrong behaviour.
 *  `delay_days` is "wait this long after this step sends, then send the next
 *  one", and it runs whatever the lead does. This is "the lead never replied
 *  to this step - now what", and it is the only one of the two that can fire
 *  on a sequence that has otherwise stalled.
 *
 *  Saved on toggle and on blur rather than behind a Save button: two controls
 *  with their own Save is more chrome than the setting deserves, and the
 *  failure case is visible - a toast, and the values revert. */
function FollowupSettings({
  sequenceId,
  step,
}: {
  sequenceId: string;
  step: SequenceStepOut;
}) {
  const toast = useToast();
  const qc = useQueryClient();
  const [enabled, setEnabled] = useState(step.followup_enabled ?? true);
  const [hours, setHours] = useState(String(step.followup_delay_hours ?? 72));

  const save = useMutation({
    mutationFn: (settings: { enabled?: boolean; delay_hours?: number }) =>
      updateFollowupSettings(sequenceId, step.step_no, settings),
    onSuccess: (result) => {
      // Trust the server's echo rather than the local state: it applies the
      // 1..2160 clamp, so a value the input allowed and the API rejected does
      // not stay on screen looking saved.
      setEnabled(result.followup_enabled);
      setHours(String(result.followup_delay_hours));
      qc.invalidateQueries({ queryKey: ["sequences"] });
    },
    onError: (e) => {
      setEnabled(step.followup_enabled ?? true);
      setHours(String(step.followup_delay_hours ?? 72));
      toast((e as Error).message, "error");
    },
  });

  const commitHours = () => {
    const parsed = Number(hours);
    if (!Number.isFinite(parsed) || parsed < 1) {
      setHours(String(step.followup_delay_hours ?? 72));
      return;
    }
    if (parsed === (step.followup_delay_hours ?? 72)) return;
    save.mutate({ delay_hours: Math.round(parsed) });
  };

  return (
    <div className="mt-1 flex flex-wrap items-center gap-3 rounded border border-border/60 bg-muted/30 px-2 py-1.5">
      <label className="flex items-center gap-1.5 text-xs">
        <input
          type="checkbox"
          checked={enabled}
          disabled={save.isPending}
          onChange={(e) => {
            setEnabled(e.target.checked);
            save.mutate({ enabled: e.target.checked });
          }}
          aria-label={"Automatic follow-up for step " + step.step_no}
          className="h-3.5 w-3.5 accent-[rgb(var(--primary))]"
        />
        Auto follow-up
      </label>

      <label className="flex items-center gap-1.5 text-xs text-muted-foreground">
        after
        <input
          type="number"
          min={1}
          max={2160}
          value={hours}
          disabled={!enabled || save.isPending}
          onChange={(e) => setHours(e.target.value)}
          onBlur={commitHours}
          onKeyDown={(e) => {
            if (e.key === "Enter") e.currentTarget.blur();
          }}
          aria-label={"Follow-up delay in hours for step " + step.step_no}
          className="h-7 w-16 rounded border border-border bg-card px-2 text-xs tabular-nums disabled:opacity-50"
        />
        hours of silence
      </label>
    </div>
  );
}

const PRE_LAUNCH = new Set(["draft", "pending_approval"]);

export function SequenceCard({
  strategyId,
  sequence,
  isRunning,
  onRun,
  onEnroll,
  onDelete,
}: {
  strategyId: string;
  sequence: SequenceOut;
  /** A pipeline run for this strategy is in flight. */
  isRunning: boolean;
  onRun: () => void;
  onEnroll: () => void;
  onDelete: () => void;
}) {
  // The editor fetches nothing until it is opened: it is rendered only while
  // `editing` is true and reads the sequence it was handed.
  const [editing, setEditing] = useState(false);
  const seq = sequence;

  return (
    <Card>
      {editing && (
        <SequenceEditor sequence={seq} onClose={() => setEditing(false)} />
      )}
      <CardHeader className="flex-row items-center justify-between">
        <CardTitle className="text-sm">{seq.name}</CardTitle>
        <div className="flex items-center gap-2">
          <Badge>{seq.channel}</Badge>
          <Badge tone={statusTone(seq.status)}>{seq.status}</Badge>
          {seq.status === "active" && (
            <Button
              size="sm"
              onClick={onRun}
              disabled={isRunning}
              aria-busy={isRunning}
              title="Runs the pipeline for this campaign: contacts waiting verified leads first if you choose, starts a lead search if one is due, enrols new verified leads and hands over the messages already due. It does not force a send."
            >
              {isRunning ? "Running…" : "Run pipeline now"}
            </Button>
          )}

          {seq.campaign_ends_at && (
            <Badge tone="accent" title={seq.campaign_ends_at}>
              Runs until {new Date(seq.campaign_ends_at).toLocaleDateString()}
            </Badge>
          )}
          {PRE_LAUNCH.has(seq.status) && (
            <Button
              size="sm"
              onClick={onEnroll}
              aria-label={`Activate sequence ${seq.name}`}
            >
              Activate
            </Button>
          )}
          <Button
            variant="outline"
            size="sm"
            onClick={onEnroll}
            aria-label={`Enroll leads into ${seq.name}`}
          >
            Enroll leads
          </Button>
          {/* Editing a step's words, its delay and its follow-up settings is
              allowed at any status: the email is written from the brief at
              send time (docs/features/sequence-step-editing.md). */}
          <Button
            variant="outline"
            size="sm"
            onClick={() => setEditing(true)}
            aria-label={`Edit sequence ${seq.name}`}
          >
            Edit
          </Button>
          <Button
            variant="outline"
            size="sm"
            onClick={onDelete}
            aria-label={`Delete sequence ${seq.name}`}
          >
            Delete
          </Button>
        </div>
      </CardHeader>
      <CardContent>
        {/* Standing sequence: the switch, until when it is on, and what
            the last automatic run did (docs/features/standing-sequence.md). */}
        <div className="mb-3 space-y-2 rounded border border-border/60 bg-muted/30 p-2">
          <AutoEnrollSwitch strategyId={strategyId} sequence={seq} />
          <AutoEnrollStatus sequence={seq} />
        </div>
        <ol className="space-y-2 text-xs text-muted-foreground">
          {seq.steps.map((s) => (
            <li key={s.step_no} className="flex items-start gap-2">
              <span className="w-5 shrink-0 font-medium text-foreground">
                {s.step_no}.
              </span>
              <div className="min-w-0 flex-1">
                <span>
                  {s.channel ?? seq.channel}
                  {s.whatsapp_kind ? " (" + s.whatsapp_kind + ")" : ""}
                  {s.linkedin_action ? " (" + s.linkedin_action + ")" : ""}
                  {s.delay_days > 0 ? " — +" + s.delay_days + "d" : " — day 0"}
                  {s.variant !== "A" ? " [" + s.variant + "]" : ""}
                </span>
                <FollowupSettings sequenceId={seq.id} step={s} />
              </div>
            </li>
          ))}
        </ol>
        <p className="mt-2 text-[11px] text-muted-foreground">
          The step delay above schedules the NEXT step once this one
          sends. Auto follow-up is separate: it fires when this step gets
          no reply and nothing else is queued for that lead.
        </p>
        {/* Feature A7: the red-team review that gates this sequence's launch. */}
        <div className="mt-3">
          <SequenceReviewPanel sequenceId={seq.id} />
        </div>
      </CardContent>
    </Card>
  );
}
