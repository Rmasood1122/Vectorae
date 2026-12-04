"use client";

/** The "prove your second factor" fields, shared by everything that needs a
 *  fresh 2-step code while signed in: changing the 2-step settings, creating
 *  an API key, approving a connected assistant
 *  (docs/features/two-step-verification.md, "Step-up").
 *
 *  The person picks which factor to use (any method that is on, or a recovery
 *  code), asks for a code when the factor is email or text message, and types
 *  it. The code lives in the caller's state only. */

import { useEffect, useId, useState } from "react";

import {
  METHOD_LABEL,
  TWO_STEP_METHODS,
  getTwoStepStatus,
  secondsUntil,
  sendActionCode,
  twoStepErrorText,
  waitWords,
  type TwoStepFactor,
  type TwoStepMethod,
} from "@/lib/api/twoStep";
import { Button } from "@/components/ui/button";
import { Input, Label } from "@/components/ui/input";

export interface TwoStepCodeValue {
  method: TwoStepFactor;
  code: string;
}

/** Re-render once a second while `until` (an ISO time) is in the future. */
export function useCountdown(until: string | null): number {
  const [now, setNow] = useState(() => Date.now());
  const left = secondsUntil(until, now);
  useEffect(() => {
    // One tick at once (the stored `now` may be older than `until`), then one
    // a second for as long as there is something to count down.
    const first = window.setTimeout(() => setNow(Date.now()), 0);
    if (!until || secondsUntil(until) <= 0) return () => window.clearTimeout(first);
    const timer = window.setInterval(() => setNow(Date.now()), 1000);
    return () => {
      window.clearTimeout(first);
      window.clearInterval(timer);
    };
  }, [until]);
  return left;
}

export function codeInputProps(method: TwoStepFactor) {
  return method === "recovery"
    ? { inputMode: "text" as const, maxLength: 32, autoCapitalize: "none", spellCheck: false }
    : { inputMode: "numeric" as const, maxLength: 12, pattern: "[0-9 ]*" };
}

export function codeLabel(method: TwoStepFactor): string {
  if (method === "recovery") return "Recovery code";
  if (method === "totp") return "6-digit code from your authenticator app";
  return method === "email" ? "6-digit code from the email" : "6-digit code from the text message";
}

export function TwoStepCodeFields({
  methods, value, onChange, disabled = false,
}: {
  /** The methods that are switched on for this account. */
  methods: readonly TwoStepMethod[];
  value: TwoStepCodeValue;
  onChange: (value: TwoStepCodeValue) => void;
  disabled?: boolean;
}) {
  const id = useId();
  const [sentUntil, setSentUntil] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [failure, setFailure] = useState<string | null>(null);
  const [sending, setSending] = useState(false);
  const wait = useCountdown(sentUntil);
  const sendable = value.method === "email" || value.method === "sms";

  async function send() {
    if (value.method !== "email" && value.method !== "sms") return;
    setSending(true);
    setFailure(null);
    setNotice(null);
    try {
      const sent = await sendActionCode(value.method);
      setSentUntil(sent.resend_available_at);
      setNotice(`A code was sent to ${sent.destination ?? "your account"}.`);
    } catch (err) {
      setFailure(twoStepErrorText(err, "Could not send a code."));
    } finally {
      setSending(false);
    }
  }

  return (
    <div className="space-y-3">
      <div className="space-y-1">
        <Label htmlFor={`${id}-method`}>Verify with</Label>
        <select id={`${id}-method`} value={value.method} disabled={disabled}
                className="flex h-10 w-full rounded border border-border bg-card px-3 text-sm"
                onChange={(e) => {
                  setNotice(null);
                  setFailure(null);
                  onChange({ method: e.target.value as TwoStepFactor, code: "" });
                }}>
          {methods.map((m) => <option key={m} value={m}>{METHOD_LABEL[m]}</option>)}
          <option value="recovery">{METHOD_LABEL.recovery}</option>
        </select>
      </div>
      {sendable && (
        <Button type="button" size="sm" variant="outline"
                disabled={disabled || sending || wait > 0} onClick={() => void send()}>
          {wait > 0 ? `Send again (${waitWords(wait)})` : sending ? "Sending…" : "Send code"}
        </Button>
      )}
      {notice && <p role="status" className="text-xs text-muted-foreground">{notice}</p>}
      {failure && <p role="alert" className="text-xs text-destructive">{failure}</p>}
      <div className="space-y-1">
        <Label htmlFor={`${id}-code`}>{codeLabel(value.method)}</Label>
        <Input id={`${id}-code`} autoComplete="one-time-code" required disabled={disabled}
               value={value.code} {...codeInputProps(value.method)}
               onChange={(e) => onChange({ method: value.method, code: e.target.value })} />
      </div>
    </div>
  );
}

/** The same fields for a screen that does not already know which methods the
 *  account has (the API keys card, the connector consent page). Rendered only
 *  after the server refused an action with `two_step_required`, so an account
 *  without 2-step verification never loads anything here. */
export function TwoStepStepUp({
  value, onChange, disabled = false,
}: {
  value: TwoStepCodeValue;
  onChange: (value: TwoStepCodeValue) => void;
  disabled?: boolean;
}) {
  const [methods, setMethods] = useState<TwoStepMethod[] | null>(null);
  const [failure, setFailure] = useState<string | null>(null);

  useEffect(() => {
    let mounted = true;
    getTwoStepStatus()
      .then((status) => {
        if (!mounted) return;
        const enabled = TWO_STEP_METHODS.filter((m) => status.methods[m].enabled);
        setMethods(enabled);
        const first = status.preferred ?? enabled[0];
        if (first) onChange({ method: first, code: "" });
      })
      .catch((err) => {
        if (mounted) setFailure(twoStepErrorText(err, "Could not load your 2-step verification methods."));
      });
    return () => {
      mounted = false;
    };
    // Loaded once when the fields appear; `onChange` is the caller's setter.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  return (
    <div className="space-y-2 rounded border border-border p-3" role="group"
         aria-label="2-step verification">
      <p className="text-xs text-muted-foreground">
        Your account has 2-step verification on, so this needs a current code.
      </p>
      {failure && <p role="alert" className="text-xs text-destructive">{failure}</p>}
      {methods === null && !failure && (
        <p role="status" className="text-xs text-muted-foreground">Loading…</p>
      )}
      {methods !== null && (
        <TwoStepCodeFields methods={methods} value={value} onChange={onChange} disabled={disabled} />
      )}
    </div>
  );
}
