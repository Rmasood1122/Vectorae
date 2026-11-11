"use client";

/** Opens the Stripe customer portal so the account owner can change their
 *  payment card, download invoices, or update billing details.
 *
 *  In stub mode (no Stripe configured) the backend returns a message instead
 *  of a URL; that message is shown as a toast.
 */

import { useState } from "react";
import { CreditCard } from "lucide-react";

import { billingApi } from "@/lib/api/billing";
import { Button } from "@/components/ui/button";
import { useToast } from "@/components/ui/toast";

interface Props {
  className?: string;
}

export function BillingPortalButton({ className }: Props) {
  const [loading, setLoading] = useState(false);
  const toast = useToast();

  async function handleClick() {
    setLoading(true);
    try {
      const result = await billingApi.portal();
      if (result.stub || !result.url) {
        toast(result.message ?? "Stripe is not configured for this account.", "info");
        return;
      }
      window.open(result.url, "_blank", "noopener,noreferrer");
    } catch {
      toast("Could not open billing portal. Please try again.", "error");
    } finally {
      setLoading(false);
    }
  }

  return (
    <Button
      variant="outline"
      size="sm"
      onClick={handleClick}
      disabled={loading}
      className={className}
    >
      <CreditCard className="h-4 w-4 mr-2" />
      {loading ? "Opening…" : "Change payment card"}
    </Button>
  );
}
