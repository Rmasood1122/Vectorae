"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { CheckCircle2 } from "lucide-react";
import { approveSendApproval } from "@/lib/api/sendApproval";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { useToast } from "@/components/ui/toast";
import { AsyncState } from "@/components/ui/skeleton";

export function BulkApproveMessagesPanel({ strategyId }: { strategyId: string }) {
  const qc = useQueryClient();
  const toast = useToast();

  // Approve all email messages for today
  const approveMutation = useMutation({
    mutationFn: async () => {
      const result = await approveSendApproval({
        channels: ["email"],
        linkedin_risk_acknowledged: false,
        linkedin_warning_version: undefined,
      });
      return result;
    },
    onSuccess: (result) => {
      qc.invalidateQueries({ queryKey: ["pipeline-health"] });
      qc.invalidateQueries({ queryKey: ["strategy", strategyId] });
      toast(
        `✓ Approved email sends for today. ${result.released || 0} message(s) released.`,
        "success"
      );
    },
    onError: (err: any) => {
      toast(
        err?.detail || "Could not approve sends. Try again.",
        "error"
      );
    },
  });

  return (
    <Card>
      <CardHeader>
        <CardTitle className="flex items-center gap-2 text-sm">
          <CheckCircle2 size={16} />
          Approve all email sends
        </CardTitle>
      </CardHeader>
      <CardContent className="space-y-3">
        <p className="text-sm text-muted-foreground">
          Approve all queued email messages for immediate sending. They will be sent
          within your best-send time window and pass all compliance checks.
        </p>
        <Button
          onClick={() => approveMutation.mutate()}
          disabled={approveMutation.isPending}
          className="w-full"
        >
          {approveMutation.isPending ? "Approving..." : "Approve all messages"}
        </Button>
      </CardContent>
    </Card>
  );
}
