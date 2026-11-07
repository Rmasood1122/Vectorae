"use client";

import { CheckCircle2, AlertCircle, Loader2, FileText } from "lucide-react";
import { Badge } from "@/components/ui/badge";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";

interface ImportHistoryItem {
  import_id: string;
  filename: string;
  status: "completed" | "failed" | "processing" | "validating";
  created_at: string;
  created_leads?: number;
  skipped?: number;
  failed?: number;
  total_rows?: number;
}

interface BulkImportHistoryProps {
  imports: ImportHistoryItem[];
  isLoading?: boolean;
}

export function BulkImportHistory({
  imports,
  isLoading = false,
}: BulkImportHistoryProps) {
  const getStatusIcon = (status: string) => {
    switch (status) {
      case "completed":
        return <CheckCircle2 className="h-5 w-5 text-green-600" />;
      case "failed":
        return <AlertCircle className="h-5 w-5 text-red-600" />;
      case "processing":
      case "validating":
        return <Loader2 className="h-5 w-5 text-blue-600 animate-spin" />;
      default:
        return <FileText className="h-5 w-5 text-muted-foreground" />;
    }
  };

  const getStatusBadge = (status: string) => {
    switch (status) {
      case "completed":
        return <Badge variant="default">Completed</Badge>;
      case "failed":
        return <Badge variant="destructive">Failed</Badge>;
      case "processing":
        return <Badge variant="secondary">Processing</Badge>;
      case "validating":
        return <Badge variant="secondary">Validating</Badge>;
      default:
        return <Badge variant="outline">Unknown</Badge>;
    }
  };

  if (isLoading) {
    return (
      <Card>
        <CardHeader>
          <CardTitle className="text-base">Import History</CardTitle>
        </CardHeader>
        <CardContent>
          <div className="flex items-center justify-center py-8">
            <Loader2 className="h-5 w-5 animate-spin text-muted-foreground" />
          </div>
        </CardContent>
      </Card>
    );
  }

  if (imports.length === 0) {
    return (
      <Card>
        <CardHeader>
          <CardTitle className="text-base">Import History</CardTitle>
        </CardHeader>
        <CardContent>
          <p className="text-sm text-muted-foreground text-center py-8">
            No bulk imports yet. Start by uploading a CSV file.
          </p>
        </CardContent>
      </Card>
    );
  }

  return (
    <Card>
      <CardHeader>
        <CardTitle className="text-base">Import History</CardTitle>
      </CardHeader>
      <CardContent>
        <div className="space-y-3">
          {imports.map((item) => (
            <div
              key={item.import_id}
              className="flex items-start justify-between p-3 rounded-lg border hover:bg-muted/50 transition-colors"
            >
              <div className="flex items-start gap-3 flex-1">
                {getStatusIcon(item.status)}
                <div className="flex-1 min-w-0">
                  <p className="text-sm font-medium truncate">
                    {item.filename}
                  </p>
                  <p className="text-xs text-muted-foreground">
                    {new Date(item.created_at).toLocaleDateString()} at{" "}
                    {new Date(item.created_at).toLocaleTimeString([], {
                      hour: "2-digit",
                      minute: "2-digit",
                    })}
                  </p>
                  {item.status === "completed" && (
                    <p className="text-xs text-muted-foreground mt-1">
                      {item.created_leads} created •{" "}
                      {item.skipped || 0} skipped •{" "}
                      {item.failed || 0} failed out of {item.total_rows} total
                    </p>
                  )}
                </div>
              </div>
              <div className="ml-3">
                {getStatusBadge(item.status)}
              </div>
            </div>
          ))}
        </div>
      </CardContent>
    </Card>
  );
}
