"use client";

/** The Doctor: everything stopping this account -- leads not arriving,
 *  messages not sending, limits reached -- in plain words with the fix, plus
 *  the safe repairs it made on its own (app/services/doctor.py). Members
 *  below manager see the report but cannot run the repairs. */

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { DoctorReportView } from "@/components/doctor/DoctorReportView";
import { Button } from "@/components/ui/button";
import { getDoctor, runDoctorFixes, type DoctorReport } from "@/lib/api/doctor";

export default function DoctorPage() {
  const qc = useQueryClient();
  const { data, isLoading, error } = useQuery({
    queryKey: ["doctor"],
    queryFn: getDoctor,
    refetchInterval: 60_000,
  });
  const fix = useMutation({
    mutationFn: runDoctorFixes,
    onSuccess: (report: DoctorReport) => qc.setQueryData(["doctor"], report),
  });
  const fixable = data?.findings.some((f) => f.auto_fix) ?? false;

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="text-2xl font-bold">Doctor</h1>
          <p className="text-sm text-muted-foreground">
            Finds what is stopping leads, sending or research, and says how to fix it.
          </p>
        </div>
        {data?.can_fix && data.autofix_enabled && fixable && (
          <Button onClick={() => fix.mutate()} disabled={fix.isPending}>
            {fix.isPending ? "Fixing…" : "Fix what can be fixed"}
          </Button>
        )}
      </div>
      {isLoading && <p className="text-muted-foreground">Checking…</p>}
      {error && <p className="text-destructive">The Doctor could not run. Try again shortly.</p>}
      {fix.error && <p className="text-destructive">The repairs could not run.</p>}
      {data && <DoctorReportView report={data} />}
      {data?.actions && data.actions.length > 0 && (
        <section className="space-y-2" aria-label="What the Doctor did">
          <h2 className="font-semibold text-muted-foreground uppercase text-xs tracking-wider">
            What the Doctor did
          </h2>
          <ul className="space-y-1 text-sm">
            {data.actions.map((a) => (
              <li key={a.id}>
                <span className={a.outcome === "applied" ? "" : "text-muted-foreground"}>
                  {a.detail}
                </span>{" "}
                <span className="text-xs text-muted-foreground">
                  {a.created_at && new Date(a.created_at).toLocaleString()}
                </span>
              </li>
            ))}
          </ul>
        </section>
      )}
      <p className="text-xs text-muted-foreground">
        The Doctor never sends or resends a message, and never raises a limit.
      </p>
    </div>
  );
}
