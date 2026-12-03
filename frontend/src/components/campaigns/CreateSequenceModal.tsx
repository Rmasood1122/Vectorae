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
} from "@/components/campaigns/AutoEnroll";
import { useToast } from "@/components/ui/toast";
import { Button } from "@/components/ui/button";
import { Input, Label, Textarea } from "@/components/ui/input";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";

interface CreateSequenceModalProps {
  strategyId: string;
  onClose: () => void;
  onSuccess: () => void;
}

interface Step {
  step_no: number;
  template: string;
  delay_days: number;
  followup_enabled: boolean;
  followup_delay_hours: number;
  variant?: string;
}

export function CreateSequenceModal({
  strategyId,
  onClose,
  onSuccess,
}: CreateSequenceModalProps) {
  const toast = useToast();
  const qc = useQueryClient();
  const [name, setName] = useState("TopLine Outreach");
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
  // With the switch on, nothing is created until the server's text has been
  // confirmed: the route would answer 422 standing_confirmation_required.
  const canCreate = !autoEnroll || autoEnrollReady !== null;
  const [steps, setSteps] = useState<Step[]>([
    {
      step_no: 1,
      template: "Hi [name],\n\nI saw you work at [company] in [industry].\n\nWould you be open to a quick chat?\n\nBest,\nTopLine Media",
      delay_days: 0,
      followup_enabled: true,
      followup_delay_hours: 72,
    },
    {
      step_no: 2,
      template: "Hi [name],\n\nJust following up.\n\nOpen for a brief conversation?\n\nBest,\nTopLine Media",
      delay_days: 3,
      followup_enabled: true,
      followup_delay_hours: 72,
    },
    {
      step_no: 3,
      template: "Hi [name],\n\nOne more thing — if you'd like to chat, I'm here.\n\nBest,\nTopLine Media",
      delay_days: 6,
      followup_enabled: true,
      followup_delay_hours: 46,
    },
  ]);

  const parsedDays = Number(durationDays);
  const campaignDurationDays = durationDays.trim() && Number.isFinite(parsedDays)
    && parsedDays >= 1 && parsedDays <= 365
    ? Math.floor(parsedDays) : undefined;

  const create = useMutation({
    mutationFn: () =>
      createSequence(strategyId, {
        name,
        steps: steps.map(({ step_no, template, delay_days }) => ({
          step_no,
          template,
          delay_days,
        })),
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

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/50 p-4">
      <Card className="w-full max-w-2xl max-h-[90vh] overflow-y-auto">
        <CardHeader>
          <CardTitle>Create Sequence</CardTitle>
        </CardHeader>
        <CardContent className="space-y-4">
          <div>
            <Label htmlFor="name">Sequence Name</Label>
            <Input
              id="name"
              value={name}
              onChange={(e) => setName(e.target.value)}
              placeholder="e.g., TopLine Outreach"
            />
          </div>

          <div>
            <Label htmlFor="duration-days">
              Run this campaign for (days, optional — leave blank for no limit)
            </Label>
            <Input
              id="duration-days"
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
                setAutoEnrollDraft((d) => ({ ...d, confirmed: false }));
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
            <h3 className="font-semibold text-sm">Steps</h3>
            {steps.map((step, idx) => (
              <div key={idx} className="space-y-2 rounded border p-3 bg-muted/30">
                <div className="flex items-center justify-between">
                  <label className="text-sm font-medium">Step {step.step_no}</label>
                  <div className="flex gap-2">
                    <Input
                      type="number"
                      value={step.delay_days}
                      onChange={(e) => {
                        const newSteps = [...steps];
                        newSteps[idx].delay_days = Number(e.target.value);
                        setSteps(newSteps);
                      }}
                      placeholder="Delay days"
                      className="w-20"
                      min="0"
                      max="60"
                    />
                    <span className="text-xs text-muted-foreground">days delay</span>
                  </div>
                </div>
                <Textarea
                  value={step.template}
                  onChange={(e) => {
                    const newSteps = [...steps];
                    newSteps[idx].template = e.target.value;
                    setSteps(newSteps);
                  }}
                  placeholder="Email brief..."
                  className="text-xs"
                  rows={5}
                />
              </div>
            ))}
          </div>

          {error && (
            <p role="alert" className="text-sm text-destructive">{error}</p>
          )}

          <div className="flex justify-end gap-2 pt-4">
            <Button variant="outline" onClick={onClose} disabled={create.isPending}>
              Cancel
            </Button>
            <Button onClick={submit} disabled={!canCreate || create.isPending}>
              {create.isPending ? "Creating..." : "Create sequence"}
            </Button>
          </div>
        </CardContent>
      </Card>
    </div>
  );
}
