"use client";

import { useState } from "react";
import { AlertTriangle, Loader2, Trash2 } from "lucide-react";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";

interface DeleteLeadsDialogProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  strategyId: string;
  onSuccess?: () => void;
  totalLeads?: number;
}

export function DeleteLeadsDialog({
  open,
  onOpenChange,
  strategyId,
  onSuccess,
  totalLeads = 0,
}: DeleteLeadsDialogProps) {
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [confirmText, setConfirmText] = useState("");
  const [selectedStatuses, setSelectedStatuses] = useState<string[]>(["dropped"]);

  const statuses = [
    { value: "sourced", label: "Sourced" },
    { value: "enriched", label: "Enriched" },
    { value: "email_found", label: "Email Found" },
    { value: "flagged", label: "Flagged" },
    { value: "dropped", label: "Dropped" },
  ];

  const handleDeleteAll = async () => {
    if (confirmText !== "DELETE ALL LEADS") {
      setError("Please type 'DELETE ALL LEADS' to confirm");
      return;
    }

    setLoading(true);
    setError(null);

    try {
      const response = await fetch(
        `/api/strategies/${strategyId}/leads/bulk-delete`,
        {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            statuses: selectedStatuses,
            delete_all: true,
          }),
        }
      );

      if (!response.ok) {
        const data = await response.json();
        throw new Error(data.message || "Failed to delete leads");
      }

      if (onSuccess) onSuccess();
      onOpenChange(false);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to delete leads");
    } finally {
      setLoading(false);
    }
  };

  const handleDeleteByStatus = async (status: string) => {
    setLoading(true);
    setError(null);

    try {
      const response = await fetch(
        `/api/strategies/${strategyId}/leads/bulk-delete`,
        {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ statuses: [status] }),
        }
      );

      if (!response.ok) {
        const data = await response.json();
        throw new Error(data.message || "Failed to delete leads");
      }

      if (onSuccess) onSuccess();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to delete leads");
    } finally {
      setLoading(false);
    }
  };

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-w-lg">
        <DialogHeader>
          <DialogTitle>Delete Leads</DialogTitle>
          <DialogDescription>
            Remove leads from your strategy by status. This action cannot be undone.
          </DialogDescription>
        </DialogHeader>

        <div className="space-y-4">
          {error && (
            <div className="flex gap-2 rounded-lg border border-red-200 bg-red-50 p-3">
              <AlertTriangle className="h-5 w-5 flex-shrink-0 text-red-600 mt-0.5" />
              <p className="text-sm text-red-800">{error}</p>
            </div>
          )}

          <div className="rounded-lg border border-orange-200 bg-orange-50 p-4">
            <div className="flex gap-2">
              <AlertTriangle className="h-5 w-5 flex-shrink-0 text-orange-600 mt-0.5" />
              <div className="text-sm text-orange-800">
                <p className="font-medium mb-1">Warning</p>
                <p>Total leads in strategy: <strong>{totalLeads}</strong></p>
                <p>This will permanently delete selected leads.</p>
              </div>
            </div>
          </div>

          <div>
            <p className="text-sm font-medium mb-3">Delete by Status:</p>
            <div className="grid grid-cols-2 gap-2">
              {statuses.map((status) => (
                <Button
                  key={status.value}
                  variant="outline"
                  size="sm"
                  onClick={() => handleDeleteByStatus(status.value)}
                  disabled={loading}
                  className="justify-start"
                >
                  <Trash2 className="h-4 w-4 mr-2" />
                  {status.label}
                </Button>
              ))}
            </div>
          </div>

          <div className="border-t pt-4">
            <p className="text-sm font-medium mb-3">Delete All Leads:</p>
            <div className="space-y-3">
              <div className="rounded-lg bg-muted p-3">
                <label className="flex items-center gap-2">
                  <input
                    type="checkbox"
                    checked={selectedStatuses.length === statuses.length}
                    onChange={(e) => {
                      if (e.target.checked) {
                        setSelectedStatuses(statuses.map((s) => s.value));
                      } else {
                        setSelectedStatuses(["dropped"]);
                      }
                    }}
                    className="rounded"
                  />
                  <span className="text-sm">Select all statuses</span>
                </label>
              </div>

              <div>
                <label className="text-sm font-medium mb-1 block">
                  Type &quot;DELETE ALL LEADS&quot; to confirm:
                </label>
                <Input
                  placeholder="DELETE ALL LEADS"
                  value={confirmText}
                  onChange={(e) => setConfirmText(e.target.value)}
                  disabled={loading}
                />
              </div>

              <Button
                onClick={handleDeleteAll}
                disabled={
                  confirmText !== "DELETE ALL LEADS" || loading || selectedStatuses.length === 0
                }
                variant="destructive"
                className="w-full"
              >
                {loading && <Loader2 className="mr-2 h-4 w-4 animate-spin" />}
                Permanently Delete All Leads
              </Button>
            </div>
          </div>

          <div className="flex gap-2">
            <Button
              variant="outline"
              onClick={() => onOpenChange(false)}
              disabled={loading}
              className="flex-1"
            >
              Cancel
            </Button>
          </div>
        </div>
      </DialogContent>
    </Dialog>
  );
}
