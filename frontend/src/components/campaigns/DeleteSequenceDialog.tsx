"use client";

import { useState } from "react";
import { toast } from "sonner";
import { useDeleteSequence } from "@/lib/api/hooks";
import { deleteSequenceErrorMessage } from "@/lib/api/outreach";
import { Button } from "@/components/ui/button";
import { Modal } from "@/components/ui/dialog";

/** Permanent sequence deletion, confirmed (GAP-LV-06).
 *
 *  Why this exists: a strategy ended up with three `active` sequences all
 *  named "Outreach", all enrolling the same lead, and nothing in the product
 *  could remove one -- there was no DELETE route, no connector tool and no
 *  script. The only lever was pausing the whole campaign.
 *
 *  Why it asks first: deleting takes the sequence's steps, enrolments and
 *  QUEUED messages with it, and cannot be undone. The server refuses outright
 *  (409) a sequence that has already SENT anything, because those rows are the
 *  record of what was mailed; that refusal is shown here rather than hidden,
 *  with the server's own wording, so the person learns to pause instead.
 *
 *  While the request is in flight the dialog cannot be dismissed, so "did it
 *  delete or not?" never has an ambiguous answer. */
export function DeleteSequenceDialog({
  strategyId,
  sequenceId,
  sequenceName,
  open,
  onClose,
}: {
  strategyId: string;
  sequenceId: string;
  sequenceName: string;
  open: boolean;
  onClose: () => void;
}) {
  const [error, setError] = useState<string | null>(null);
  const deletion = useDeleteSequence(strategyId);

  function close() {
    if (deletion.isPending) return;
    setError(null);
    onClose();
  }

  function submit() {
    setError(null);
    deletion.mutate(sequenceId, {
      onSuccess: () => {
        toast.success(`Deleted "${sequenceName}".`);
        onClose();
      },
      onError: (err) => setError(deleteSequenceErrorMessage(err)),
    });
  }

  return (
    <Modal open={open} onClose={close} title={`Delete "${sequenceName}"?`}>
      <div className="space-y-4">
        <p className="text-sm text-muted-foreground">
          This permanently removes the email plan, its steps, everyone enrolled in
          it and any messages still queued. It cannot be undone.
        </p>
        <p className="text-sm text-muted-foreground">
          An email plan that has already sent messages cannot be deleted — pause it
          instead, so the record of what was sent is kept.
        </p>
        {error && (
          <p role="alert" className="text-sm text-destructive">
            {error}
          </p>
        )}
        <div className="flex justify-end gap-2">
          <Button variant="outline" onClick={close} disabled={deletion.isPending}>
            Cancel
          </Button>
          <Button
            variant="destructive"
            onClick={submit}
            disabled={deletion.isPending}
          >
            {deletion.isPending ? "Deleting…" : "Delete sequence"}
          </Button>
        </div>
      </div>
    </Modal>
  );
}
