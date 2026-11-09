"use client";
/**
 * Admin > Datasets: import the shared business dataset ONCE; every pipeline
 * then filters it by its own ICP (docs/features/business-dataset.md).
 */
import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { toast } from "sonner";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import {
  Dialog, DialogContent, DialogFooter, DialogHeader, DialogTitle,
} from "@/components/ui/dialog";
import {
  Table, TableBody, TableCell, TableHead, TableHeader, TableRow,
} from "@/components/ui/table";
import { type Dataset, TDLR_URL, datasetsApi, describeStatus } from "@/lib/api/datasets";

const KEY = ["admin", "datasets"];

function errorText(err: unknown, fallback: string): string {
  const detail = (err as { detail?: unknown })?.detail;
  if (typeof detail === "string") return detail;
  if (detail && typeof (detail as { message?: unknown }).message === "string") {
    return (detail as { message: string }).message;
  }
  return err instanceof Error && err.message ? err.message : fallback;
}

const n = (v: number | null | undefined) => (v ?? 0).toLocaleString();

export default function DatasetsPage() {
  const qc = useQueryClient();
  const [name, setName] = useState("TDLR All Licenses");
  const [url, setUrl] = useState(TDLR_URL);
  const [file, setFile] = useState<File | null>(null);
  const [fileName, setFileName] = useState("");
  const [toDelete, setToDelete] = useState<Dataset | null>(null);

  const { data, isLoading } = useQuery({
    queryKey: KEY,
    queryFn: datasetsApi.list,
    // Poll while anything is importing, so the row counts move on screen.
    refetchInterval: (q) =>
      (q.state.data?.items ?? []).some((d) => d.status === "importing") ? 5_000 : false,
  });
  const items = data?.items ?? [];
  const refresh = () => qc.invalidateQueries({ queryKey: KEY });

  const importUrl = useMutation({
    mutationFn: () => datasetsApi.importFromUrl(name.trim(), url.trim()),
    onSuccess: (d) => {
      refresh();
      if (d.queued) toast.success("Import started. Progress shows below.");
      else toast.error("Import created, but the background worker could not be reached. Use Resume once it is running.");
    },
    onError: (e) => toast.error(errorText(e, "Could not start the import")),
  });

  const upload = useMutation({
    mutationFn: () => datasetsApi.upload(file as File, fileName.trim() || (file as File).name),
    onSuccess: (d) => {
      refresh();
      setFile(null);
      setFileName("");
      toast.success(`Imported ${n(d.rows_imported)} businesses`);
    },
    onError: (e) => {
      refresh();
      toast.error(errorText(e, "Upload failed"));
    },
  });

  const resume = useMutation({
    mutationFn: (id: string) => datasetsApi.resume(id),
    onSuccess: () => { refresh(); toast.success("Import resumed"); },
    onError: (e) => toast.error(errorText(e, "Could not resume")),
  });

  const toggle = useMutation({
    mutationFn: (d: Dataset) => datasetsApi.setActive(d.id, !d.active),
    onSuccess: refresh,
    onError: (e) => toast.error(errorText(e, "Could not change it")),
  });

  const remove = useMutation({
    mutationFn: (id: string) => datasetsApi.remove(id),
    onSuccess: () => { refresh(); setToDelete(null); toast.success("Dataset deleted"); },
    onError: (e) => toast.error(errorText(e, "Could not delete")),
  });

  return (
    <div className="space-y-6">
      <div>
        <h1 className="text-2xl font-bold">Datasets</h1>
        <p className="text-sm text-muted-foreground mt-1 max-w-3xl">
          Import a business dataset once. Every pipeline then finds its leads in it, filtered by
          its own industries and locations, and falls back to the data provider when nothing
          matches. Records with no email or website go through the email lookup step before
          verification.
        </p>
      </div>

      <div className="grid gap-4 lg:grid-cols-2">
        <Card>
          <CardHeader><CardTitle className="text-base">Import from a URL</CardTitle></CardHeader>
          <CardContent className="space-y-3">
            <Input aria-label="Dataset name" placeholder="Name" value={name}
                   onChange={(e) => setName(e.target.value)} />
            <Input aria-label="Dataset URL" placeholder="https://…/resource/xxxx-xxxx.json"
                   value={url} onChange={(e) => setUrl(e.target.value)} />
            <p className="text-xs text-muted-foreground">
              A Socrata (SODA) JSON endpoint is read page by page, past its 1,000-row default
              limit. Large datasets take a while; you can leave this page.
            </p>
            <Button
              disabled={!name.trim() || !url.trim() || importUrl.isPending}
              onClick={() => importUrl.mutate()}
            >
              {importUrl.isPending ? "Starting…" : "Import dataset"}
            </Button>
          </CardContent>
        </Card>

        <Card>
          <CardHeader><CardTitle className="text-base">Upload a file</CardTitle></CardHeader>
          <CardContent className="space-y-3">
            <Input aria-label="Upload name" placeholder="Name (optional)" value={fileName}
                   onChange={(e) => setFileName(e.target.value)} />
            <input
              aria-label="Dataset file"
              type="file"
              accept=".csv,.json,.jsonl,.ndjson"
              className="block w-full text-sm"
              onChange={(e) => setFile(e.target.files?.[0] ?? null)}
            />
            <p className="text-xs text-muted-foreground">
              CSV or JSON Lines up to 25 MB (a JSON array up to 10 MB). Larger datasets: import
              them from their URL above, which runs in the background.
            </p>
            <Button disabled={!file || upload.isPending} onClick={() => upload.mutate()}>
              {upload.isPending ? "Importing…" : "Upload and import"}
            </Button>
          </CardContent>
        </Card>
      </div>

      {isLoading ? (
        <div className="text-muted-foreground">Loading…</div>
      ) : items.length === 0 ? (
        <p className="text-sm text-muted-foreground">No dataset imported yet.</p>
      ) : (
        <Table>
          <TableHeader>
            <TableRow>
              <TableHead>Name</TableHead>
              <TableHead>Status</TableHead>
              <TableHead className="text-right">Businesses</TableHead>
              <TableHead className="text-right">Rows read</TableHead>
              <TableHead className="text-right">Skipped</TableHead>
              <TableHead />
            </TableRow>
          </TableHeader>
          <TableBody>
            {items.map((d) => {
              const { label, stalled } = describeStatus(d);
              return (
                <TableRow key={d.id}>
                  <TableCell>
                    <div className="font-medium">{d.name}</div>
                    <div className="text-xs text-muted-foreground break-all">{d.source_url}</div>
                    {d.error && <div className="text-xs text-destructive mt-1">{d.error}</div>}
                  </TableCell>
                  <TableCell>
                    <Badge variant={d.status === "ready" && d.active ? "success"
                      : d.status === "failed" || stalled ? "destructive" : "secondary"}>
                      {label}
                    </Badge>
                  </TableCell>
                  <TableCell className="text-right tabular-nums">{n(d.rows_imported)}</TableCell>
                  <TableCell className="text-right tabular-nums">{n(d.rows_seen)}</TableCell>
                  <TableCell className="text-right tabular-nums">{n(d.rows_skipped)}</TableCell>
                  <TableCell className="text-right space-x-1 whitespace-nowrap">
                    {d.resumable && (d.status === "failed" || stalled) && (
                      <Button size="sm" variant="outline" disabled={resume.isPending}
                              onClick={() => resume.mutate(d.id)}>
                        Resume
                      </Button>
                    )}
                    {d.status === "ready" && (
                      <Button size="sm" variant="outline" disabled={toggle.isPending}
                              onClick={() => toggle.mutate(d)}>
                        {d.active ? "Switch off" : "Switch on"}
                      </Button>
                    )}
                    <Button size="sm" variant="ghost"
                            className="text-destructive hover:text-destructive"
                            onClick={() => setToDelete(d)}>
                      Delete
                    </Button>
                  </TableCell>
                </TableRow>
              );
            })}
          </TableBody>
        </Table>
      )}

      <Dialog open={toDelete !== null} onOpenChange={(open) => !open && setToDelete(null)}>
        <DialogContent>
          <DialogHeader><DialogTitle>Delete {toDelete?.name}?</DialogTitle></DialogHeader>
          <p className="text-sm text-muted-foreground">
            This deletes the dataset and its {n(toDelete?.rows_imported)} businesses. Leads already
            found from it stay in their pipelines. To stop using it without deleting it, switch it
            off instead.
          </p>
          <DialogFooter>
            <Button variant="outline" onClick={() => setToDelete(null)}>Cancel</Button>
            <Button variant="destructive" disabled={remove.isPending}
                    onClick={() => toDelete && remove.mutate(toDelete.id)}>
              Delete
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </div>
  );
}
