"use client";

/** "Do not call": a person who was phoned asked not to be called again.
 *  One press lists the lead's phone for good, for every account, and stops
 *  outreach to this lead (POST /leads/{id}/do-not-call,
 *  docs/features/do-not-call.md).
 *
 *  Shown only when the lead has a phone. There is no undo in the product, so
 *  the button opens a dialog that says so and asks for confirmation. */
import { useState } from "react";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { PhoneOff } from "lucide-react";

import { ApiError } from "@/lib/api/client";
import { markDoNotCall } from "@/lib/api/leads";
import type { LeadOut } from "@/lib/api/types";
import { useToast } from "@/components/ui/toast";
import { Button } from "@/components/ui/button";
import { Modal } from "@/components/ui/dialog";

export const DO_NOT_CALL_WARNING =
  "This is permanent. This number will never be called or messaged again, and outreach to this lead stops.";

/** What each refusal means. Never the server's text for a 404: it must read
 *  the same for a lead that is missing and one that is not yours. */
export function doNotCallErrorMessage(e: unknown): string {
  if (e instanceof ApiError) {
    if (e.code === "lead_has_no_phone" || e.status === 422) return "This lead has no phone number.";
    if (e.status === 404) return "This lead was not found.";
    if (e.status === 403) return "Your role cannot do this.";
    return e.detail || e.message;
  }
  return (e as Error)?.message || "Could not mark this lead as do not call.";
}

export function DoNotCallButton({ lead }: { lead: LeadOut }) {
  const toast = useToast();
  const queryClient = useQueryClient();
  const [open, setOpen] = useState(false);

  const mark = useMutation({
    mutationFn: () => markDoNotCall(lead.id),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["lead", lead.id] });
      toast("Marked do not call", "success");
      setOpen(false);
    },
    onError: (e) => {
      toast(doNotCallErrorMessage(e), "error");
      setOpen(false);
    },
  });

  if (!lead.phone || !lead.phone.trim()) return null;

  return (
    <>
      <Button variant="outline" onClick={() => setOpen(true)}>
        <PhoneOff size={16} aria-hidden="true" /> Do not call
      </Button>
      {open && (
        <Modal
          open
          onClose={() => setOpen(false)}
          title="Mark this lead do not call"
          locked={mark.isPending}
        >
          <p className="text-sm text-muted-foreground">{DO_NOT_CALL_WARNING}</p>
          <div className="mt-4 flex justify-end gap-2">
            <Button variant="ghost" onClick={() => setOpen(false)} disabled={mark.isPending}>
              Cancel
            </Button>
            <Button
              variant="destructive"
              disabled={mark.isPending}
              onClick={() => {
                if (!mark.isPending) mark.mutate();
              }}
            >
              {mark.isPending ? "Saving…" : "Mark do not call"}
            </Button>
          </div>
        </Modal>
      )}
    </>
  );
}
