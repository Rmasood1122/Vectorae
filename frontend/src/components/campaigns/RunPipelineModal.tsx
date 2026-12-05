"use client";

import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { getPipelineRunPreview } from "@/lib/api/pipelineRun";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Checkbox } from "@/components/ui/checkbox";

type LeadSource = "apollo" | "hunter" | "dataset" | "auto";

/** "Run pipeline now" with the "Verified leads first" option and lead source selection
 *  (docs/features/run-pipeline.md, "Verified leads first").
 *
 *  The count is the server's (GET /strategies/{id}/run-outbound/preview), and
 *  the server decides again when the run starts: the preview only explains
 *  what the click will do. With the option on and leads waiting, no new lead
 *  search starts; the new-search section is shown disabled to say so. */
export function RunPipelineModal({
  strategyId,
  onRun,
  onClose,
}: {
  strategyId: string;
  onRun: (verifiedLeadsFirst: boolean, source?: string) => void;
  onClose: () => void;
}) {
  const [verifiedFirst, setVerifiedFirst] = useState(true);
  const [source, setSource] = useState<LeadSource>("auto");
  const preview = useQuery({
    queryKey: ["run-pipeline-preview", strategyId],
    queryFn: () => getPipelineRunPreview(strategyId),
  });
  const waiting = preview.data?.verified_waiting ?? 0;
  const searchSkipped = verifiedFirst && waiting > 0;

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/50 p-4">
      <Card role="dialog" aria-modal="true" aria-labelledby="run-pipeline-title"
            className="w-full max-w-lg">
        <CardHeader>
          <CardTitle id="run-pipeline-title">Run pipeline now</CardTitle>
        </CardHeader>
        <CardContent className="space-y-4 text-sm">
          <section aria-label="Verified leads">
            {preview.isLoading && <p>Counting verified leads…</p>}
            {preview.error && (
              <p role="alert" className="text-destructive">
                Could not count the verified leads waiting. The run still checks them.
              </p>
            )}
            {preview.data && (
              <p data-testid="verified-waiting">
                {waiting > 0
                  ? `${waiting} verified lead(s) ready to contact`
                  : "No verified lead is waiting to be contacted."}
              </p>
            )}
            {preview.data && waiting > 0 && !preview.data.standing_sequence && (
              <p className="text-xs text-muted-foreground">
                Automatic enrolment is off, so this run does not enrol them. Use Enroll
                leads on a sequence to contact them.
              </p>
            )}
          </section>

          <label className="flex items-start gap-2">
            <Checkbox checked={verifiedFirst} onCheckedChange={setVerifiedFirst}
                      aria-label="Verified leads first" />
            <span>
              Verified leads first: while verified leads are waiting, contact them and
              do not start a new lead search.
            </span>
          </label>

          <section aria-label="Lead source selection">
            <p className="font-medium mb-2">Lead source for new search</p>
            <fieldset className="space-y-2">
              {(["apollo", "hunter", "dataset", "auto"] as LeadSource[]).map((s) => (
                <label key={s} className="flex items-center gap-2 cursor-pointer">
                  <input
                    type="radio"
                    name="lead-source"
                    value={s}
                    checked={source === s}
                    onChange={() => setSource(s)}
                    className="cursor-pointer"
                  />
                  <span className="capitalize">
                    {s === "auto" ? "Auto-select" : s}
                  </span>
                </label>
              ))}
            </fieldset>
          </section>

          <section aria-label="New lead search" aria-disabled={searchSkipped}
                   className={searchSkipped ? "opacity-50" : undefined}>
            <p className="font-medium">New lead search</p>
            <p className="text-muted-foreground" data-testid="new-search-note">
              {searchSkipped
                ? "Skipped: verified leads are waiting to be contacted first."
                : "Starts a search for new leads if none is running (this can spend "
                  + "provider credits)."}
            </p>
          </section>

          <div className="flex justify-end gap-2 pt-2">
            <Button variant="outline" onClick={onClose}>Cancel</Button>
            <Button onClick={() => onRun(verifiedFirst, source)}>Run</Button>
          </div>
        </CardContent>
      </Card>
    </div>
  );
}
