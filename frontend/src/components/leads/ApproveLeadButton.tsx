"use client";

/** "Approve & Verify": moves a FLAGGED lead to VERIFIED so it can be mailed.
 *  Shown only for a flagged lead, and only when the lead carries its strategy
 *  id (the route is strategy-scoped; GET /leads/{id} supplies it).
 *
 *  The route requires a non-blank reason (it is recorded with the approval),
 *  so the button opens a dialog that asks for one. */
import { useState } from "react";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { CheckCircle2 } from "lucide-react";

import { ApiError } from "@/lib/api/client";
import { approveFlaggedLead } from "@/lib/api/leads";
import type { LeadOut } from "@/lib/api/types";
import { useToast } from "@/components/ui/toast";
import { Button } from "@/components/ui/button";
import { Modal } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";

const REASON_REQUIRED = "Please provide a reason";

/** What each refusal means, in the server's own words when it gave any. */
export function approveErrorMessage(e: unknown): string {
  if (e instanceof ApiError) {
    if (e.code === "approval_reason_required") return REASON_REQUIRED;
    if (e.status === 409) return e.detail || "This lead is no longer flagged, so there is nothing to approve.";
    if (e.status === 404) return "This lead could not be found.";
    if (e.status === 403) return "You are not allowed to approve this lead.";
    return e.detail || e.message;
  }
  return (e as Error)?.message || "Could not approve this lead.";
}

export function ApproveLeadButton({ lead }: { lead: LeadOut }) {
  const toast = useToast();
  const queryClient = useQueryClient();
  const [showApproveModal, setShowApproveModal] = useState(false);
  const [approveReason, setApproveReason] = useState("");
  const [reasonError, setReasonError] = useState<string | null>(null);
  const strategyId = lead.strategy_id;

  const close = () => {
    setShowApproveModal(false);
    setApproveReason("");
    setReasonError(null);
  };

  const approve = useMutation({
    mutationFn: () => approveFlaggedLead(strategyId as string, lead.id, approveReason.trim()),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["lead", lead.id] });
      toast("Lead approved and ready to send", "success");
      close();
    },
    onError: (e) => {
      // A missing reason is fixed in the dialog, so it stays open and says so;
      // every other refusal ends the attempt and is reported as a toast.
      if (e instanceof ApiError && e.code === "approval_reason_required") {
        setReasonError(REASON_REQUIRED);
        return;
      }
      toast(approveErrorMessage(e), "error");
      close();
    },
  });

  if (lead.status !== "flagged" || !strategyId) return null;
  const blank = approveReason.trim() === "";

  return (
    <>
      <Button onClick={() => setShowApproveModal(true)}>
        <CheckCircle2 size={16} aria-hidden="true" /> Approve &amp; Verify
      </Button>
      {showApproveModal && (
      <Modal
        open
        onClose={close}
        title="Approve this lead"
        locked={approve.isPending}
      >
        <form
          className="space-y-3 text-sm"
          onSubmit={(e) => {
            e.preventDefault();
            if (!blank && !approve.isPending) approve.mutate();
          }}
        >
          <Input
            type="text"
            aria-label="Reason for approving this lead"
            placeholder="Why are you approving this lead?"
            value={approveReason}
            onChange={(e) => {
              setApproveReason(e.target.value);
              setReasonError(null);
            }}
            autoFocus
          />
          {reasonError && <p role="alert" className="text-destructive">{reasonError}</p>}
          <div className="flex justify-end gap-2">
            <Button type="button" variant="ghost" onClick={close} disabled={approve.isPending}>
              Cancel
            </Button>
            <Button type="submit" disabled={blank || approve.isPending}>
              {approve.isPending ? "Approving…" : "Approve"}
            </Button>
          </div>
        </form>
      </Modal>
      )}
    </>
  );
}
