"use client";

import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { CreditCard, DollarSign } from "lucide-react";

import { billingApi } from "@/lib/api/billing";
import { formatPrice } from "@/lib/pricing";
import { AsyncState } from "@/components/ui/skeleton";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Badge } from "@/components/ui/badge";
import { useToast } from "@/components/ui/toast";

export default function UsagePage() {
  const { data, isLoading, error } = useQuery({
    queryKey: ["usage"],
    queryFn: () => billingApi.usage(),
  });
  const toast = useToast();
  const [portalLoading, setPortalLoading] = useState(false);

  async function handleChangeCard() {
    setPortalLoading(true);
    try {
      const result = await billingApi.portal();
      if (result.stub) {
        toast(result.message ?? "Billing portal not available in test mode.", "info");
      } else {
        window.open(result.url, "_blank");
      }
    } catch {
      toast("Could not open billing portal. Try again.", "error");
    } finally {
      setPortalLoading(false);
    }
  }

  return (
    <div className="space-y-6">
      <div className="flex items-start justify-between gap-4">
        <div>
          <h1 className="flex items-center gap-2 text-xl font-semibold">
            <DollarSign size={20} aria-hidden="true" /> Usage & Credits
          </h1>
          <p className="text-sm text-muted-foreground mt-1">
            Track your credits used and meetings booked this month.
          </p>
        </div>
        <Button variant="outline" size="sm" onClick={handleChangeCard} disabled={portalLoading}
                className="shrink-0 gap-2">
          <CreditCard className="h-4 w-4" />
          {portalLoading ? "Opening…" : "Change payment card"}
        </Button>
      </div>

      <AsyncState isLoading={isLoading} error={error}>
        {data && (
          <>
            {/* Summary Stats */}
            <div className="grid grid-cols-1 md:grid-cols-4 gap-4">
              <StatCard
                label="Meetings Booked"
                value={String(data.meetings_booked)}
              />
              <StatCard
                label="Cost This Month"
                value={formatPrice(data.amount_cents, data.currency)}
              />
              <StatCard
                label="Price Per Meeting"
                value={formatPrice(data.price_per_meeting_cents, data.currency)}
              />
              <StatCard
                label="Status Breakdown"
                value={Object.entries(data.by_status)
                  .map(([status, count]) => `${count} ${status}`)
                  .join(", ")}
              />
            </div>

            {/* Meetings Table */}
            {data.meetings.length > 0 && (
              <Card>
                <CardHeader>
                  <CardTitle className="text-base">Recent Meetings</CardTitle>
                </CardHeader>
                <CardContent>
                  <div className="overflow-x-auto">
                    <table className="w-full text-sm">
                      <thead>
                        <tr className="border-b border-border">
                          <th className="text-left py-2 px-3 font-medium">Date</th>
                          <th className="text-left py-2 px-3 font-medium">Source</th>
                          <th className="text-left py-2 px-3 font-medium">Amount</th>
                          <th className="text-left py-2 px-3 font-medium">Status</th>
                        </tr>
                      </thead>
                      <tbody>
                        {data.meetings.map((meeting) => (
                          <tr key={meeting.id} className="border-b border-border">
                            <td className="py-2 px-3">
                              {new Date(meeting.occurred_at).toLocaleDateString()}
                            </td>
                            <td className="py-2 px-3">{meeting.source}</td>
                            <td className="py-2 px-3 font-mono">
                              {formatPrice(meeting.amount_cents, meeting.currency)}
                            </td>
                            <td className="py-2 px-3">
                              <Badge tone={getStatusTone(meeting.status)}>
                                {meeting.status}
                              </Badge>
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                </CardContent>
              </Card>
            )}

            {data.meetings.length === 0 && (
              <Card>
                <CardContent className="py-8 text-center text-muted-foreground">
                  No meetings booked yet this month.
                </CardContent>
              </Card>
            )}
          </>
        )}
      </AsyncState>
    </div>
  );
}

function StatCard({ label, value }: { label: string; value: string }) {
  return (
    <Card>
      <CardContent className="pt-6">
        <p className="text-xs text-muted-foreground mb-1">{label}</p>
        <p className="text-lg font-semibold truncate">{value}</p>
      </CardContent>
    </Card>
  );
}

function getStatusTone(status: string): "default" | "success" | "warn" | "error" | "info" {
  switch (status) {
    case "charged":
      return "success";
    case "pending":
      return "warn";
    case "waived":
    case "disputed":
      return "info";
    case "failed":
    case "blocked_by_credit_limit":
      return "error";
    default:
      return "default";
  }
}
