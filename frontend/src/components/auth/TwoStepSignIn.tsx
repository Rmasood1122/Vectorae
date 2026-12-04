"use client";

/** The second step of signing in (docs/features/two-step-verification.md).
 *
 *  Shown by the login page when POST /auth/login answers
 *  `two_factor_required`. The person picks any method that is on for the
 *  account, or a recovery code; for email and text message a code has to be
 *  asked for first, with the server's cool-down shown on the button.
 *
 *  The challenge and the code are held in component state only. When the
 *  server says the challenge is finished (expired, used, too many wrong
 *  codes) the page goes back to the password step with the server's sentence.
 *  The same component serves the web app and the native (Capacitor) app: how
 *  the session is delivered is decided in lib/api/client.ts. */

import { useState } from "react";

import {
  METHOD_LABEL,
  completeTwoStepLogin,
  ACCOUNT_SUSPENDED_MESSAGE,
  isAccountSuspended,
  isChallengeDead,
  sendLoginCode,
  twoStepErrorText,
  waitWords,
  type TwoStepChallenge,
  type TwoStepFactor,
} from "@/lib/api/twoStep";
import type { UserOut } from "@/lib/api/types";
import { codeInputProps, codeLabel, useCountdown } from "@/components/settings/TwoStepCodeFields";
import { Button } from "@/components/ui/button";
import { Input, Label } from "@/components/ui/input";

export function TwoStepSignIn({
  challenge, onSignedIn, onRestart,
}: {
  challenge: TwoStepChallenge;
  onSignedIn: (user: UserOut) => void;
  /** The challenge is dead: back to the password step, with why. */
  onRestart: (message: string) => void;
}) {
  const first: TwoStepFactor = challenge.preferred ?? challenge.methods[0] ?? "recovery";
  const [factor, setFactor] = useState<TwoStepFactor>(first);
  const [code, setCode] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [sending, setSending] = useState(false);
  const [resendAt, setResendAt] = useState<string | null>(null);
  const wait = useCountdown(resendAt);
  const sendable = factor === "email" || factor === "sms";
  const others = ([...challenge.methods, "recovery"] as TwoStepFactor[]).filter((m) => m !== factor);

  function choose(next: TwoStepFactor) {
    setFactor(next);
    setCode("");
    setError(null);
    setNotice(null);
    setResendAt(null);
  }

  function failed(err: unknown, fallback: string) {
    if (isAccountSuspended(err)) {
      // Suspended after the password step: this sign-in cannot be finished.
      onRestart(ACCOUNT_SUSPENDED_MESSAGE);
      return;
    }
    if (isChallengeDead(err)) {
      onRestart(twoStepErrorText(err, "This sign-in has expired. Sign in again."));
      return;
    }
    setError(twoStepErrorText(err, fallback));
  }

  async function send() {
    if (factor !== "email" && factor !== "sms") return;
    setSending(true);
    setError(null);
    setNotice(null);
    try {
      const sent = await sendLoginCode(challenge.challenge, factor);
      setResendAt(sent.resend_available_at);
      setNotice(`A code was sent to ${sent.destination ?? "your account"}. It works for 10 minutes.`);
    } catch (err) {
      failed(err, "Could not send a code.");
    } finally {
      setSending(false);
    }
  }

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      onSignedIn(await completeTwoStepLogin(challenge.challenge, factor, code));
    } catch (err) {
      setCode("");
      setBusy(false);
      failed(err, "Could not sign in");
    }
  }

  return (
    <form onSubmit={submit} className="space-y-4" aria-labelledby="two-step-heading">
      <div className="space-y-1">
        <h2 id="two-step-heading" className="text-base font-semibold">2-step verification</h2>
        <p className="text-sm text-muted-foreground">
          Your password was right. Now enter a code to finish signing in.
        </p>
      </div>
      <p className="text-sm">
        Using: <strong>{METHOD_LABEL[factor]}</strong>
      </p>
      {sendable && (
        <Button type="button" variant="outline" className="w-full"
                disabled={sending || busy || wait > 0} onClick={() => void send()}>
          {wait > 0 ? `Send again (${waitWords(wait)})` : sending ? "Sending…" : "Send code"}
        </Button>
      )}
      <div className="space-y-1">
        <Label htmlFor="two-step-code">{codeLabel(factor)}</Label>
        <Input id="two-step-code" autoComplete="one-time-code" required autoFocus
               value={code} onChange={(e) => setCode(e.target.value)}
               aria-describedby={error ? "two-step-error" : undefined}
               aria-invalid={error ? true : undefined}
               {...codeInputProps(factor)} />
      </div>
      {notice && <p role="status" className="text-sm text-[rgb(var(--primary))]">{notice}</p>}
      {error && <p role="alert" id="two-step-error" className="text-sm text-destructive">{error}</p>}
      <Button type="submit" className="w-full" disabled={busy || !code.trim()}>
        {busy ? "Checking…" : "Verify and sign in"}
      </Button>
      <div className="space-y-1 text-sm">
        <p className="text-muted-foreground">Use something else:</p>
        <ul className="space-y-1">
          {others.map((m) => (
            <li key={m}>
              <button type="button" className="text-[rgb(var(--primary))] underline"
                      disabled={busy} onClick={() => choose(m)}>
                {m === "recovery" ? "Use a recovery code" : `Use ${METHOD_LABEL[m].toLowerCase()}`}
              </button>
            </li>
          ))}
          <li>
            <button type="button" className="text-muted-foreground underline" disabled={busy}
                    onClick={() => onRestart("")}>
              Back to the password step
            </button>
          </li>
        </ul>
      </div>
    </form>
  );
}
