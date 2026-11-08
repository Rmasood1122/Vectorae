"use client";

import { Loader2 } from "lucide-react";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { Badge, statusTone } from "@/components/ui/badge";
import type { ImportHistoryItem } from "@/lib/api/hooks/useImportHistory";

interface ImportHistoryTableProps {
  items: ImportHistoryItem[];
  isLoading?: boolean;
}

// date-fns is not a dependency of this app; Intl is sufficient.
function formatImportedAt(iso?: string): string {
  if (!iso) return "—";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return "—";
  return d.toLocaleString("en-US", {
    month: "short",
    day: "numeric",
    hour: "2-digit",
    minute: "2-digit",
    hour12: false,
  });
}

export function ImportHistoryTable({
  items,
  isLoading = false,
}: ImportHistoryTableProps) {
  if (isLoading) {
    return (
      <div className="flex justify-center p-8">
        <Loader2 className="h-6 w-6 animate-spin" />
      </div>
    );
  }

  if (items.length === 0) {
    return (
      <div className="text-center p-8 text-muted-foreground">
        No import history yet
      </div>
    );
  }

  return (
    <Table>
      <TableHeader>
        <TableRow>
          <TableHead>Filename</TableHead>
          <TableHead>Status</TableHead>
          <TableHead className="text-right">Total Rows</TableHead>
          <TableHead className="text-right">Valid</TableHead>
          <TableHead className="text-right">Failed</TableHead>
          <TableHead className="text-right">Leads Created</TableHead>
          <TableHead>Imported At</TableHead>
        </TableRow>
      </TableHeader>
      <TableBody>
        {items.map((item) => (
          <TableRow key={item.import_id}>
            <TableCell className="font-medium">{item.filename}</TableCell>
            <TableCell>
              <Badge tone={item.status === "completed" ? "success" : statusTone(item.status)}>
                {item.status}
              </Badge>
            </TableCell>
            <TableCell className="text-right">{item.total_rows}</TableCell>
            <TableCell className="text-right text-green-600">{item.valid_rows}</TableCell>
            <TableCell className="text-right text-red-600">{item.failed_rows}</TableCell>
            <TableCell className="text-right font-medium">{item.created_leads}</TableCell>
            <TableCell className="text-sm text-muted-foreground">
              {formatImportedAt(item.import_completed_at)}
            </TableCell>
          </TableRow>
        ))}
      </TableBody>
    </Table>
  );
}
