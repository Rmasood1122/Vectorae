"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { api } from "@/lib/api/client";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { useToast } from "@/components/ui/toast";

interface AutomationSettings {
  monthly_send_approval_mode: boolean;
  phone_calling_enabled: boolean;
}

export function AutomationCard() {
  const qc = useQueryClient();
  const toast = useToast();

  const { data, isLoading } = useQuery({
    queryKey: ["automation-settings"],
    queryFn: () => api<AutomationSettings>("/settings/automation"),
  });

  const toggle = useMutation({
    mutationFn: (body: Partial<AutomationSettings>) =>
      api<AutomationSettings>("/settings/automation", { method: "PATCH", body }),
    onSuccess: (next) => {
      qc.setQueryData(["automation-settings"], next);
      toast("Automation settings saved.", "success");
    },
    onError: () => toast("Could not save settings. Try again.", "error"),
  });

  if (isLoading || !data) return null;

  return (
    <Card>
      <CardHeader>
        <CardTitle className="text-base">Automation</CardTitle>
      </CardHeader>
      <CardContent className="space-y-5">
        <ToggleRow
          label="Monthly send approval"
          description="Approve outreach once per 30 days instead of every day. Vectorae calls you when approval is due."
          checked={data.monthly_send_approval_mode}
          onChange={(v) => toggle.mutate({ monthly_send_approval_mode: v })}
          disabled={toggle.isPending}
        />
        <ToggleRow
          label="Phone call alerts"
          description="Vectorae calls your verified phone number when it needs you to take action (approval, pipeline issues)."
          checked={data.phone_calling_enabled}
          onChange={(v) => toggle.mutate({ phone_calling_enabled: v })}
          disabled={toggle.isPending}
        />
      </CardContent>
    </Card>
  );
}

function ToggleRow({
  label, description, checked, onChange, disabled,
}: {
  label: string;
  description: string;
  checked: boolean;
  onChange: (v: boolean) => void;
  disabled: boolean;
}) {
  return (
    <div className="flex items-start justify-between gap-4">
      <div className="flex-1 min-w-0">
        <p className="text-sm font-medium">{label}</p>
        <p className="text-xs text-muted-foreground mt-0.5">{description}</p>
      </div>
      <button
        type="button"
        role="switch"
        aria-checked={checked}
        aria-label={label}
        disabled={disabled}
        onClick={() => onChange(!checked)}
        className={`relative inline-flex h-6 w-11 shrink-0 cursor-pointer rounded-full border-2 border-transparent transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-offset-2 disabled:cursor-not-allowed disabled:opacity-50 ${
          checked ? "bg-primary" : "bg-input"
        }`}
      >
        <span
          className={`pointer-events-none block h-5 w-5 rounded-full bg-background shadow-lg ring-0 transition-transform ${
            checked ? "translate-x-5" : "translate-x-0"
          }`}
        />
      </button>
    </div>
  );
}
