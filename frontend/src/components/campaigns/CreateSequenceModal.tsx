"use client";

import { useState } from "react";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { createSequence } from "@/lib/api/outreach";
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
  const [channel, setChannel] = useState<"email" | "whatsapp" | "linkedin">("email");
  const [steps, setSteps] = useState<Step[]>([
    {
      step_no: 1,
      template: "Hi [name],\n\nI noticed you are at [company] in [industry]. Most companies like yours struggle to generate quality leads and measure marketing ROI.\n\nWe help mid-market [industry] companies generate qualified leads through data-driven digital marketing — with transparent pricing, 100% in-house execution, and no long-term lock-ins.\n\nWould you be open to a quick 15-minute conversation about how we are helping similar companies book more meetings?\n\nBest,\nTopLine Media",
      delay_days: 0,
      followup_enabled: true,
      followup_delay_hours: 72,
    },
    {
      step_no: 2,
      template: "Hi [name],\n\nJust wanted to follow up.\n\nMost [industry] companies we work with were spending money on marketing with little visibility into results. After working with us, they see more qualified leads per month and better ROI on their marketing spend.\n\nWe work month-to-month, so you can pause anytime. Worth a conversation?\n\nBest,\nTopLine Media",
      delay_days: 3,
      followup_enabled: true,
      followup_delay_hours: 72,
    },
    {
      step_no: 3,
      template: "Hi [name],\n\nOne last thought — if you are open to improving your lead generation process, we would love to chat. No pressure if the timing is not right.\n\nFeel free to reach out anytime.\n\nBest,\nTopLine Media",
      delay_days: 6,
      followup_enabled: true,
      followup_delay_hours: 46,
    },
  ]);

  const create = useMutation({
    mutationFn: () =>
      createSequence(strategyId, {
        name,
        channel,
        steps: steps.map(({ step_no, template, delay_days, followup_enabled, followup_delay_hours, variant }) => ({
          step_no,
          template,
          delay_days,
          followup_enabled,
          followup_delay_hours,
          variant: variant || "A",
        })),
      }),
    onSuccess: () => {
      toast("Sequence created!", "success");
      qc.invalidateQueries({ queryKey: ["sequences"] });
      onSuccess();
    },
    onError: (e) => {
      toast((e as Error).message, "error");
    },
  });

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
            <Label htmlFor="channel">Channel</Label>
            <select
              id="channel"
              value={channel}
              onChange={(e) => setChannel(e.target.value as any)}
              className="w-full px-3 py-2 border rounded bg-background"
            >
              <option value="email">Email</option>
              <option value="whatsapp">WhatsApp</option>
              <option value="linkedin">LinkedIn</option>
            </select>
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

          <div className="flex justify-end gap-2 pt-4">
            <Button variant="outline" onClick={onClose} disabled={create.isPending}>
              Cancel
            </Button>
            <Button onClick={() => create.mutate()} disabled={create.isPending}>
              {create.isPending ? "Creating..." : "Create sequence"}
            </Button>
          </div>
        </CardContent>
      </Card>
    </div>
  );
}
