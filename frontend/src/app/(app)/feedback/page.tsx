"use client";

/** Where the one-month feedback email leads (docs/features/product-updates.md).
 *  An answer is stored as a support ticket, so it reaches the queue the team
 *  already reads. */
import { useState } from "react";
import { useMutation } from "@tanstack/react-query";

import { createSupportTicket } from "@/lib/api/support";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import { Label, Textarea } from "@/components/ui/input";

const RATINGS = [
  [1, "Very poor"], [2, "Poor"], [3, "Okay"], [4, "Good"], [5, "Very good"],
] as const;

export default function FeedbackPage() {
  const [rating, setRating] = useState<number | null>(null);
  const [message, setMessage] = useState("");
  const send = useMutation({
    mutationFn: () => createSupportTicket({
      subject: `Feedback: ${rating} of 5`,
      body: message.trim(),
    }),
  });

  if (send.isSuccess) {
    return (
      <div role="status">
        <h1 className="text-xl font-semibold">Thank you</h1>
        <p className="mt-1 text-sm">Your feedback is with the Vectorae team.</p>
      </div>
    );
  }
  return (
    <div className="max-w-xl space-y-4">
      <h1 className="text-xl font-semibold">How is Vectorae working for you?</h1>
      <Card><CardContent className="space-y-4 pt-gutter">
        <fieldset>
          <legend className="text-sm font-medium">Your rating</legend>
          <div className="mt-2 flex flex-wrap gap-4 text-sm">
            {RATINGS.map(([value, label]) => (
              <label key={value} className="flex items-center gap-1.5">
                <input type="radio" name="rating" checked={rating === value}
                       onChange={() => setRating(value)} />
                {label}
              </label>
            ))}
          </div>
        </fieldset>
        <div className="space-y-1">
          <Label htmlFor="feedback-message">What works, and what does not?</Label>
          <Textarea id="feedback-message" value={message} maxLength={4000}
                    aria-describedby="feedback-hint"
                    onChange={(e) => setMessage(e.target.value)} />
          <p id="feedback-hint" className="text-xs text-muted-foreground">
            At least 10 characters.
          </p>
        </div>
        <Button onClick={() => send.mutate()}
                disabled={send.isPending || rating === null || message.trim().length < 10}>
          {send.isPending ? "Sending…" : "Send feedback"}
        </Button>
        {send.isError && (
          <p role="alert" className="text-sm text-[rgb(var(--destructive))]">
            {send.error instanceof Error ? send.error.message : "Your feedback was not sent."}
          </p>
        )}
      </CardContent></Card>
    </div>
  );
}
