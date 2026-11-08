"use client";

import { useState } from "react";
import { Upload } from "lucide-react";
import { useQueryClient } from "@tanstack/react-query";
import { BulkImportDialog } from "@/components/bulk-import/BulkImportDialog";
import { ImportHistoryTable } from "@/components/bulk-import/ImportHistoryTable";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { useImportHistory } from "@/lib/api/hooks/useImportHistory";

interface BulkImportPanelProps {
  /** The strategy the imported leads go to. */
  strategyId?: string;
  onImportSuccess?: () => void;
}

export function BulkImportPanel({ strategyId, onImportSuccess }: BulkImportPanelProps) {
  const [dialogOpen, setDialogOpen] = useState(false);
  const queryClient = useQueryClient();
  const { data: history, isLoading } = useImportHistory();

  const handleImportSuccess = () => {
    queryClient.invalidateQueries({ queryKey: ["bulk-import-history"] });
    onImportSuccess?.();
  };

  return (
    <>
      <Card>
        <CardHeader className="flex-row items-center justify-between">
          <CardTitle className="text-sm">Import History</CardTitle>
          <Button
            onClick={() => setDialogOpen(true)}
            size="sm"
            className="gap-2"
          >
            <Upload size={16} />
            Bulk Import
          </Button>
        </CardHeader>
        <CardContent>
          <ImportHistoryTable
            items={history?.items ?? []}
            isLoading={isLoading}
          />
        </CardContent>
      </Card>

      <BulkImportDialog
        open={dialogOpen}
        onOpenChange={setDialogOpen}
        onSuccess={handleImportSuccess}
        strategyId={strategyId}
      />
    </>
  );
}
