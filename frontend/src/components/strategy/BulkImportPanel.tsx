"use client";

import { useState } from "react";
import { Upload, Trash2 } from "lucide-react";
import { useQueryClient } from "@tanstack/react-query";
import { BulkImportDialog } from "@/components/bulk-import/BulkImportDialog";
import { DeleteLeadsDialog } from "@/components/bulk-import/DeleteLeadsDialog";
import { ImportHistoryTable } from "@/components/bulk-import/ImportHistoryTable";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { useImportHistory } from "@/lib/api/hooks/useImportHistory";

interface BulkImportPanelProps {
  /** The strategy the imported leads go to. */
  strategyId?: string;
  onImportSuccess?: () => void;
  totalLeads?: number;
}

export function BulkImportPanel({ strategyId, onImportSuccess, totalLeads = 0 }: BulkImportPanelProps) {
  const [importDialogOpen, setImportDialogOpen] = useState(false);
  const [deleteDialogOpen, setDeleteDialogOpen] = useState(false);
  const queryClient = useQueryClient();
  const { data: history, isLoading } = useImportHistory();

  const handleImportSuccess = () => {
    queryClient.invalidateQueries({ queryKey: ["bulk-import-history"] });
    onImportSuccess?.();
  };

  const handleDeleteSuccess = () => {
    queryClient.invalidateQueries({ queryKey: ["bulk-import-history"] });
    onImportSuccess?.();
  };

  return (
    <>
      <Card>
        <CardHeader className="flex-row items-center justify-between">
          <CardTitle className="text-sm">Import History</CardTitle>
          <div className="flex gap-2">
            <Button
              onClick={() => setImportDialogOpen(true)}
              size="sm"
              className="gap-2"
            >
              <Upload size={16} />
              Bulk Import
            </Button>
            {totalLeads > 0 && (
              <Button
                onClick={() => setDeleteDialogOpen(true)}
                size="sm"
                variant="destructive"
                className="gap-2"
              >
                <Trash2 size={16} />
                Delete Leads
              </Button>
            )}
          </div>
        </CardHeader>
        <CardContent>
          <ImportHistoryTable
            items={history?.items ?? []}
            isLoading={isLoading}
          />
        </CardContent>
      </Card>

      <BulkImportDialog
        open={importDialogOpen}
        onOpenChange={setImportDialogOpen}
        onSuccess={handleImportSuccess}
        strategyId={strategyId}
      />

      {strategyId && (
        <DeleteLeadsDialog
          open={deleteDialogOpen}
          onOpenChange={setDeleteDialogOpen}
          strategyId={strategyId}
          onSuccess={handleDeleteSuccess}
          totalLeads={totalLeads}
        />
      )}
    </>
  );
}
