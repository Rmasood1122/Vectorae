"use client";

/** Deployment-wide Doctor (GET /admin/doctor): workers, vendor pauses, task
 *  failures, config warnings, and stuck work counted across every account. */

import { useQuery } from "@tanstack/react-query";

import { DoctorReportView } from "@/components/doctor/DoctorReportView";
import { getAdminDoctor } from "@/lib/api/doctor";

export default function AdminDoctorPage() {
  const { data, isLoading, error } = useQuery({
    queryKey: ["admin", "doctor"],
    queryFn: getAdminDoctor,
    refetchInterval: 30_000,
  });
  return (
    <div className="space-y-6">
      <h1 className="text-2xl font-bold">Doctor</h1>
      {isLoading && <p className="text-muted-foreground">Checking…</p>}
      {error && <p className="text-destructive">The Doctor could not run.</p>}
      {data && <DoctorReportView report={data} />}
    </div>
  );
}
