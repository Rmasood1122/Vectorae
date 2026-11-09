"use client";

import Link from "next/link";
import { Badge } from "@/components/ui/badge";
import {
  CATEGORY_LABELS,
  type DoctorCategory,
  type DoctorFinding,
  type DoctorReport,
  type DoctorSeverity,
} from "@/lib/api/doctor";

const SEVERITY_TONE: Record<DoctorSeverity, "destructive" | "warning" | "default"> = {
  critical: "destructive",
  warning: "warning",
  info: "default",
};

const STATUS_TEXT: Record<DoctorReport["status"], string> = {
  healthy: "Everything is working.",
  warning: "A few things need attention.",
  critical: "Something is stopping Vectorae from working.",
};

function Finding({ f }: { f: DoctorFinding }) {
  return (
    <li className="rounded border border-border p-3 space-y-1">
      <div className="flex items-start gap-2">
        <Badge tone={SEVERITY_TONE[f.severity]} className="capitalize shrink-0">
          {f.severity}
        </Badge>
        <span className="font-medium">{f.title}</span>
      </div>
      {f.detail && <p className="text-xs text-muted-foreground">{f.detail}</p>}
      {(f.fix || f.link) && (
        <p className="text-xs">
          {f.fix}{" "}
          {f.link && <Link className="underline" href={f.link}>Fix this</Link>}
        </p>
      )}
    </li>
  );
}

/** One Doctor report, grouped by category, worst first (the API sorts). */
export function DoctorReportView({ report }: { report: DoctorReport }) {
  const groups = (Object.keys(CATEGORY_LABELS) as DoctorCategory[])
    .map((c) => ({ c, items: report.findings.filter((f) => f.category === c) }))
    .filter((g) => g.items.length > 0);
  return (
    <div className="space-y-5">
      <p role="status" className="text-sm">
        <Badge tone={report.status === "healthy" ? "success" : SEVERITY_TONE[
          report.status === "critical" ? "critical" : "warning"]} className="mr-2 capitalize">
          {report.status}
        </Badge>
        {STATUS_TEXT[report.status]}{" "}
        <span className="text-xs text-muted-foreground">
          Checked {new Date(report.checked_at).toLocaleString()}
        </span>
      </p>
      {groups.map(({ c, items }) => (
        <section key={c} className="space-y-2" aria-label={CATEGORY_LABELS[c]}>
          <h2 className="font-semibold text-muted-foreground uppercase text-xs tracking-wider">
            {CATEGORY_LABELS[c]}
          </h2>
          <ul className="space-y-2 text-sm">
            {items.map((f, i) => <Finding key={`${f.code}-${f.strategy_id ?? i}`} f={f} />)}
          </ul>
        </section>
      ))}
      {report.checks_failed.length > 0 && (
        <p className="text-xs text-muted-foreground">
          Some checks could not run ({report.checks_failed.join(", ")}); try again shortly.
        </p>
      )}
    </div>
  );
}
