"use client";

import { useRef, useState } from "react";
import { AlertCircle, CheckCircle2, Upload, Loader2 } from "lucide-react";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Button } from "@/components/ui/button";
import type { BulkImportJob, BulkImportPreview } from "@/lib/api/bulkImport";
import {
  uploadBulkImport,
  getPreview,
  confirmImport,
} from "@/lib/api/bulkImport";

type Step = "upload" | "preview" | "confirm" | "processing";

interface BulkImportDialogProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  onSuccess?: (jobId: string) => void;
  /** The strategy the imported leads go to. */
  strategyId?: string;
}

export function BulkImportDialog({
  open,
  onOpenChange,
  onSuccess,
  strategyId,
}: BulkImportDialogProps) {
  const fileInputRef = useRef<HTMLInputElement>(null);
  const [step, setStep] = useState<Step>("upload");
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [file, setFile] = useState<File | null>(null);
  const [job, setJob] = useState<BulkImportJob | null>(null);
  const [preview, setPreview] = useState<BulkImportPreview | null>(null);

  const resetDialog = () => {
    setStep("upload");
    setLoading(false);
    setError(null);
    setFile(null);
    setJob(null);
    setPreview(null);
  };

  const handleOpenChange = (newOpen: boolean) => {
    if (!newOpen) {
      resetDialog();
    }
    onOpenChange(newOpen);
  };

  const handleFileChange = (e: React.ChangeEvent<HTMLInputElement>) => {
    const selectedFile = e.target.files?.[0];
    if (selectedFile) {
      if (!selectedFile.name.toLowerCase().endsWith(".csv")) {
        setError("Please select a CSV file");
        return;
      }
      setFile(selectedFile);
      setError(null);
    }
  };

  const handleUpload = async () => {
    if (!file) {
      setError("Please select a file");
      return;
    }
    setLoading(true);
    setError(null);

    try {
      const uploadedJob = await uploadBulkImport(file, strategyId);
      setJob(uploadedJob);

      if (uploadedJob.validation_complete) {
        if (uploadedJob.status === "failed") {
          setError(
            uploadedJob.error ?? "Validation failed. Please check your CSV file.",
          );
          setStep("upload");
        } else {
          const previewData = await getPreview(uploadedJob.import_id);
          setPreview(previewData);
          setStep("preview");
        }
      } else {
        setStep("preview");
      }
    } catch (err) {
      setError(
        err instanceof Error ? err.message : "Failed to upload file"
      );
    } finally {
      setLoading(false);
    }
  };

  const handleConfirm = async () => {
    if (!job) return;

    setLoading(true);
    setError(null);

    try {
      const confirmedJob = await confirmImport(job.import_id);
      setJob(confirmedJob);
      setStep("processing");

      if (onSuccess) {
        onSuccess(confirmedJob.import_id);
      }

      setTimeout(() => {
        handleOpenChange(false);
        resetDialog();
      }, 2000);
    } catch (err) {
      setError(
        err instanceof Error ? err.message : "Failed to confirm import"
      );
      setStep("preview");
    } finally {
      setLoading(false);
    }
  };

  return (
    <Dialog open={open} onOpenChange={handleOpenChange}>
      <DialogContent className="max-w-lg">
        <DialogHeader>
          <DialogTitle>Bulk Import Leads</DialogTitle>
          <DialogDescription>
            Upload a CSV file to import leads into your strategy. Each email
            is then checked with Hunter, which uses Hunter credits within your
            spend limit. Only leads that pass can be added to a sequence, and
            Autopilot never contacts imported leads.
          </DialogDescription>
        </DialogHeader>

        <div className="space-y-4">
          {error && (
            <div className="flex gap-2 rounded-lg border border-red-200 bg-red-50 p-3">
              <AlertCircle className="h-5 w-5 flex-shrink-0 text-red-600 mt-0.5" />
              <p className="text-sm text-red-800">{error}</p>
            </div>
          )}

          {step === "upload" && (
            <div className="space-y-4">
              <div
                className="rounded-lg border-2 border-dashed border-border p-8 text-center hover:border-primary/50 transition-colors cursor-pointer"
                onClick={() => fileInputRef.current?.click()}
              >
                <Upload className="mx-auto h-8 w-8 text-muted-foreground mb-2" />
                <p className="text-sm font-medium mb-2">
                  Drag and drop your CSV file here
                </p>
                <p className="text-xs text-muted-foreground mb-4">
                  or click anywhere here to browse
                </p>
                <input
                  ref={fileInputRef}
                  id="file-input"
                  type="file"
                  accept=".csv"
                  onChange={handleFileChange}
                  className="hidden"
                />
                <Button
                  type="button"
                  variant="outline"
                  size="sm"
                  onClick={(e) => { e.stopPropagation(); fileInputRef.current?.click(); }}
                >
                  Select CSV File
                </Button>
              </div>

              {file && (
                <div className="rounded-lg bg-muted p-3">
                  <p className="text-sm font-medium">{file.name}</p>
                  <p className="text-xs text-muted-foreground">
                    {(file.size / 1024).toFixed(2)} KB
                  </p>
                </div>
              )}

              {!strategyId && (
                <div className="rounded-lg border border-yellow-200 bg-yellow-50 p-3 text-xs text-yellow-800">
                  No strategy selected — leads will be imported without a sequence assignment.
                  To assign to a strategy, import from the strategy page instead.
                </div>
              )}

              <div className="text-xs text-muted-foreground space-y-1">
                <p>
                  <strong>CSV Format:</strong> client_name, email, company, title, phone, etc.
                </p>
                <p>
                  Also accepts LinkedIn Connections exports (First Name, Last Name, Email Address, Company, Position).
                </p>
              </div>

              <Button
                onClick={handleUpload}
                disabled={!file || loading}
                className="w-full"
              >
                {loading && <Loader2 className="mr-2 h-4 w-4 animate-spin" />}
                Upload & Validate
              </Button>
            </div>
          )}

          {step === "preview" && preview && (
            <div className="space-y-4">
              <div className="grid grid-cols-3 gap-4">
                <div className="rounded-lg bg-muted p-3 text-center">
                  <p className="text-2xl font-bold">{preview.total_rows}</p>
                  <p className="text-xs text-muted-foreground">Total Rows</p>
                </div>
                <div className="rounded-lg bg-green-500/10 p-3 text-center">
                  <p className="text-2xl font-bold text-green-600">
                    {preview.valid_rows}
                  </p>
                  <p className="text-xs text-green-600">Valid Rows</p>
                </div>
                <div className="rounded-lg bg-red-500/10 p-3 text-center">
                  <p className="text-2xl font-bold text-red-600">
                    {preview.invalid_rows}
                  </p>
                  <p className="text-xs text-red-600">Invalid Rows</p>
                </div>
              </div>

              {preview.invalid_rows > 0 && (
                <div className="flex gap-2 rounded-lg border border-red-200 bg-red-50 p-3">
                  <AlertCircle className="h-5 w-5 flex-shrink-0 text-red-600 mt-0.5" />
                  <p className="text-sm text-red-800">
                    {preview.invalid_rows} row(s) have validation errors and
                    will be skipped
                  </p>
                </div>
              )}

              <div className="max-h-48 overflow-y-auto rounded-lg border">
                <div className="text-sm">
                  {preview.rows.slice(0, 5).map((row) => (
                    <div
                      key={row.row_number}
                      className="border-b p-3 last:border-b-0"
                    >
                      <div className="flex items-center justify-between mb-2">
                        <span className="font-medium">
                          Row {row.row_number}
                        </span>
                        {row.status === "valid" ? (
                          <CheckCircle2 className="h-4 w-4 text-green-600" />
                        ) : (
                          <AlertCircle className="h-4 w-4 text-red-600" />
                        )}
                      </div>
                      <p className="text-xs text-muted-foreground">
                        {(row.data.client_name as string) ||
                          (row.data.full_name as string) ||
                          "No name"}{" "}
                        • {(row.data.email as string) || "No email"}
                      </p>
                      {row.error && (
                        <p className="text-xs text-red-600 mt-1">{row.error}</p>
                      )}
                    </div>
                  ))}
                </div>
              </div>

              {preview.total_rows > 5 && (
                <p className="text-xs text-muted-foreground text-center">
                  ... and {preview.total_rows - 5} more rows
                </p>
              )}

              <div className="flex gap-2">
                <Button
                  variant="outline"
                  onClick={() => setStep("upload")}
                  disabled={loading}
                  className="flex-1"
                >
                  Back
                </Button>
                <Button
                  onClick={handleConfirm}
                  disabled={loading || preview.valid_rows === 0}
                  className="flex-1"
                >
                  {loading && <Loader2 className="mr-2 h-4 w-4 animate-spin" />}
                  Confirm & Import
                </Button>
              </div>
            </div>
          )}

          {step === "processing" && (
            <div className="text-center space-y-4 py-8">
              <Loader2 className="mx-auto h-8 w-8 animate-spin text-primary" />
              <div>
                <p className="font-medium">Processing your import...</p>
                <p className="text-sm text-muted-foreground">
                  This may take a few moments
                </p>
              </div>
            </div>
          )}
        </div>
      </DialogContent>
    </Dialog>
  );
}
