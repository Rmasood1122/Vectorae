"use client";

/** Settings > Security > 2-step verification
 *  (docs/features/two-step-verification.md).
 *
 *  One section of the Security tab. It shows which methods are on, switches
 *  each one on (authenticator app: QR code + manual key, then a code; email
 *  and text message: a code sent to the account), shows the recovery codes
 *  ONCE, and lets the person regenerate them, remove a method or turn 2-step
 *  off -- each of those behind the password and a current second factor.
 *
 *  ONLY THE FIRST METHOD IS PASSWORD-ONLY. Once 2-step verification is on,
 *  adding a method and changing the default one also need a current code:
 *  otherwise whoever knows the password and has a signed-in device could add
 *  an authenticator of their own. And switching the first method on SIGNS OUT
 *  every other device and connected app -- said on the screen before and
 *  after, with the fact that API keys are not signed out.
 *
 *  SECRETS. The authenticator key, the recovery codes, the password and every
 *  code live in this component's state only. They are never written to
 *  localStorage or sessionStorage and never logged, and they are dropped when
 *  the step that needed them ends or the session ends (SESSION_ENDED_EVENT,
 *  MEMORY M-105). The QR code is drawn in the browser by qrcode.react from
 *  the otpauth URI: the key is sent to no other service. */

import { useEffect, useState } from "react";
import Link from "next/link";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { KeyRound } from "lucide-react";
import { QRCodeSVG } from "qrcode.react";

import {
  METHOD_LABEL,
  TWO_STEP_METHODS,
  confirmSentMethod,
  confirmTotp,
  getTwoStepStatus,
  regenerateRecoveryCodes,
  removeTwoStepMethod,
  setPreferredMethod,
  startSentMethod,
  startTotp,
  turnOffTwoStep,
  twoStepErrorText,
  type CodeSent,
  type MethodEnabled,
  type TotpEnrolment,
  type TwoStepMethod,
  type TwoStepProof,
} from "@/lib/api/twoStep";
import { SESSION_ENDED_EVENT } from "@/lib/sessionEvents";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Input, Label } from "@/components/ui/input";
import { AsyncState } from "@/components/ui/skeleton";
import {
  TwoStepCodeFields,
  codeInputProps,
  type TwoStepCodeValue,
} from "@/components/settings/TwoStepCodeFields";

export const TWO_STEP_KEY = "two-step-status";
const ACTIVITY_KEY = "account-security-activity";

const METHOD_HELP: Record<TwoStepMethod, string> = {
  totp: "An app on your phone (Google Authenticator, 1Password, Authy and others) shows a new 6-digit code every 30 seconds. Works without signal.",
  email: "We email a 6-digit code to your account address each time you sign in. Only as safe as that mailbox.",
  sms: "We text a 6-digit code to your verified phone number. The weakest option: a number can be moved to another SIM.",
};

type ProofAction =
  | { kind: "regenerate" }
  | { kind: "remove"; method: TwoStepMethod }
  | { kind: "default"; method: TwoStepMethod }
  | { kind: "off" };

/** Where the API keys are listed (Settings > Integrations). */
const API_KEYS_HREF = "/settings?tab=integrations";

type Flow =
  | { step: "idle" }
  | { step: "password"; method: TwoStepMethod }
  | { step: "totp"; enrolment: TotpEnrolment }
  | { step: "sent"; method: "email" | "sms"; sent: CodeSent }
  | { step: "recovery"; codes: string[]; signedOut: number | null }
  | { step: "proof"; action: ProofAction };

const IDLE: Flow = { step: "idle" };

function proofTitle(action: ProofAction): string {
  if (action.kind === "regenerate") return "Create new recovery codes";
  if (action.kind === "off") return "Turn off 2-step verification";
  if (action.kind === "default") {
    return `Make ${METHOD_LABEL[action.method].toLowerCase()} the default`;
  }
  return `Remove ${METHOD_LABEL[action.method].toLowerCase()}`;
}

/** The recovery codes, shown once: copy, download, confirm, then gone. */
/** What switching 2-step verification on did to the other sign-ins. */
export function signedOutSentence(count: number): string {
  if (count <= 0) {
    return "No other device or connected app was signed in, so nothing else was signed out.";
  }
  const what = count === 1 ? "1 other device or connected app was" : `${count} other devices and connected apps were`;
  return `${what} signed out and must sign in again with a code.`;
}

export function RecoveryCodes({
  codes, onDone, signedOut = null,
}: {
  codes: string[];
  onDone: () => void;
  /** How many other sign-ins switching 2-step on ended; null when this set
   *  of codes is a regenerated one (nobody was signed out). */
  signedOut?: number | null;
}) {
  const [saved, setSaved] = useState(false);
  const [copied, setCopied] = useState<string | null>(null);
  const text = codes.join("\n");

  async function copy() {
    try {
      await navigator.clipboard.writeText(text);
      setCopied("Copied.");
    } catch {
      setCopied("Copy failed. Select the codes and copy them.");
    }
  }

  function download() {
    const url = URL.createObjectURL(new Blob([
      `Vectorae 2-step verification recovery codes\nEach code works once.\n\n${text}\n`,
    ], { type: "text/plain" }));
    const link = document.createElement("a");
    link.href = url;
    link.download = "vectorae-recovery-codes.txt";
    link.click();
    URL.revokeObjectURL(url);
  }

  return (
    <div className="space-y-3 rounded border border-border p-3" role="group"
         aria-labelledby="two-step-recovery-heading">
      <h3 id="two-step-recovery-heading" className="text-sm font-semibold">
        Save your recovery codes
      </h3>
      {signedOut !== null && (
        <p role="status" className="rounded border border-border bg-muted p-2 text-xs">
          2-step verification is on. {signedOutSentence(signedOut)} API keys were not signed
          out: they are separate credentials.{" "}
          <Link href={API_KEYS_HREF} className="underline underline-offset-2">
            Review your API keys
          </Link>{" "}
          and revoke any you do not recognise.
        </p>
      )}
      <p className="text-xs text-muted-foreground">
        These {codes.length} codes are shown once and cannot be shown again. Each one signs you in
        a single time if you lose your phone or cannot receive a code. Keep them somewhere safe
        that is not this device.
      </p>
      <ul aria-label="Recovery codes" className="grid grid-cols-2 gap-1 font-mono text-sm">
        {codes.map((code) => <li key={code}>{code}</li>)}
      </ul>
      <div className="flex flex-wrap gap-2">
        <Button type="button" size="sm" variant="outline" onClick={() => void copy()}>Copy</Button>
        <Button type="button" size="sm" variant="outline" onClick={download}>Download</Button>
      </div>
      {copied && <p role="status" className="text-xs text-muted-foreground">{copied}</p>}
      <label htmlFor="two-step-recovery-saved" className="flex items-center gap-2 text-sm">
        <input id="two-step-recovery-saved" type="checkbox" checked={saved}
               onChange={(e) => setSaved(e.target.checked)} />
        I saved these codes
      </label>
      <Button type="button" size="sm" disabled={!saved} onClick={onDone}>Done</Button>
    </div>
  );
}

export function TwoStepVerification() {
  const qc = useQueryClient();
  const [flow, setFlow] = useState<Flow>(IDLE);
  const [password, setPassword] = useState("");
  const [code, setCode] = useState("");
  const [proof, setProof] = useState<TwoStepCodeValue>({ method: "totp", code: "" });
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState<string | null>(null);
  const [failure, setFailure] = useState<string | null>(null);

  const status = useQuery({ queryKey: [TWO_STEP_KEY], queryFn: getTwoStepStatus });
  const data = status.data;
  const enabledMethods = data
    ? TWO_STEP_METHODS.filter((m) => data.methods[m].enabled) : [];

  function reset() {
    setFlow(IDLE);
    setPassword("");
    setCode("");
    setProof({ method: "totp", code: "" });
    setBusy(false);
  }

  // Nothing of one account stays on screen for the next (M-105).
  useEffect(() => {
    const clear = () => { reset(); setNotice(null); setFailure(null); };
    window.addEventListener(SESSION_ENDED_EVENT, clear);
    return () => window.removeEventListener(SESSION_ENDED_EVENT, clear);
    // `clear` only calls state setters, which are stable.
  }, []);

  const refresh = () => {
    void qc.invalidateQueries({ queryKey: [TWO_STEP_KEY] });
    void qc.invalidateQueries({ queryKey: [ACTIVITY_KEY] });
  };

  async function run(work: () => Promise<void>, fallback: string) {
    setBusy(true);
    setFailure(null);
    setNotice(null);
    try {
      await work();
    } catch (err) {
      setFailure(twoStepErrorText(err, fallback));
    } finally {
      setBusy(false);
    }
  }

  function begin(method: TwoStepMethod) {
    setFailure(null);
    setNotice(null);
    setPassword("");
    setCode("");
    setProof({ method: data?.preferred ?? enabledMethods[0] ?? "recovery", code: "" });
    setFlow({ step: "password", method });
  }

  function beginProof(action: ProofAction) {
    setFailure(null);
    setNotice(null);
    setPassword("");
    setProof({ method: data?.preferred ?? enabledMethods[0] ?? "recovery", code: "" });
    setFlow({ step: "proof", action });
  }

  function enabled(result: MethodEnabled) {
    setPassword("");
    setCode("");
    refresh();
    setProof({ method: proof.method, code: "" });
    if (result.recovery_codes && result.recovery_codes.length > 0) {
      setFlow({ step: "recovery", codes: result.recovery_codes,
                signedOut: result.other_sign_ins_ended ?? 0 });
    } else {
      setFlow(IDLE);
      setNotice(`${METHOD_LABEL[result.method]} is now on.`);
    }
  }

  // Adding a method to an account that already has 2-step on needs a current
  // code as well as the password; the very first method needs the password only.
  const adding = Boolean(data?.enabled);

  const submitPassword = (method: TwoStepMethod) => run(async () => {
    const factor = adding ? { method: proof.method, code: proof.code } : undefined;
    if (method === "totp") {
      const enrolment = factor ? await startTotp(password, factor) : await startTotp(password);
      setPassword("");
      setProof({ method: proof.method, code: "" });
      setFlow({ step: "totp", enrolment });
    } else {
      const sent = factor
        ? await startSentMethod(method, password, factor)
        : await startSentMethod(method, password);
      setPassword("");
      setProof({ method: proof.method, code: "" });
      setFlow({ step: "sent", method, sent });
    }
  }, "Could not start setting this up.");

  const submitCode = () => run(async () => {
    if (flow.step === "totp") enabled(await confirmTotp(code));
    else if (flow.step === "sent") enabled(await confirmSentMethod(flow.method, code));
  }, "Could not confirm that code.");

  const submitProof = (action: ProofAction) => run(async () => {
    const body: TwoStepProof = { password, method: proof.method, code: proof.code };
    if (action.kind === "regenerate") {
      const { recovery_codes } = await regenerateRecoveryCodes(body);
      setPassword("");
      setProof({ method: proof.method, code: "" });
      refresh();
      setFlow({ step: "recovery", codes: recovery_codes, signedOut: null });
      return;
    }
    if (action.kind === "default") {
      await setPreferredMethod(action.method, body);
      reset();
      refresh();
      setNotice(`${METHOD_LABEL[action.method]} is now offered first when you sign in.`);
      return;
    }
    const result = action.kind === "off"
      ? await turnOffTwoStep(body) : await removeTwoStepMethod(action.method, body);
    reset();
    refresh();
    setNotice(result.enabled
      ? "That method was removed. 2-step verification is still on."
      : "2-step verification is off. Signing in now needs only your password.");
  }, "Could not make that change.");

  return (
    <section aria-labelledby="security-two-step-heading">
      <Card>
        <CardHeader>
          <CardTitle className="flex items-center gap-2 text-sm" id="security-two-step-heading">
            <KeyRound size={16} aria-hidden="true" /> 2-step verification
            {data && (
              <Badge tone={data.enabled ? "success" : "default"}>{data.enabled ? "On" : "Off"}</Badge>
            )}
          </CardTitle>
          <p className="text-xs text-muted-foreground">
            With 2-step verification on, signing in needs your password and a code. You can switch
            on any of the methods below, and use whichever you like each time. Switching it on
            signs out every other device and connected app: only this device stays signed in, and
            the others have to sign in again with a code. API keys are separate credentials and
            are not signed out; they keep working without a code, so{" "}
            <Link href={API_KEYS_HREF} className="underline underline-offset-2">
              review your API keys
            </Link>{" "}
            and revoke any you do not want.
          </p>
        </CardHeader>
        <CardContent className="space-y-3">
          {notice && <p role="status" className="rounded border border-border bg-muted p-2 text-xs">{notice}</p>}
          {failure && (
            <p role="alert" className="rounded border border-destructive/40 p-2 text-xs text-destructive">
              {failure}
            </p>
          )}
          <AsyncState isLoading={status.isLoading} error={status.error} empty={!data}
                      emptyLabel="2-step verification status is not available.">
            {data && (
              <>
                {data.locked_until && (
                  <p role="status" className="text-xs text-destructive">
                    Too many wrong codes were entered on a signed-in device. Changes that need a
                    code are paused until {new Date(data.locked_until).toLocaleTimeString()}.
                    Signing in is not affected.
                  </p>
                )}
                {data.sign_in_locked_until && (
                  <p role="status" className="text-xs text-destructive">
                    Someone entered your password and then too many wrong codes. Signing in with a
                    code is paused until{" "}
                    {new Date(data.sign_in_locked_until).toLocaleTimeString()}. If that was not
                    you, change your password.
                  </p>
                )}
                <ul aria-label="2-step verification methods" className="divide-y divide-border text-sm">
                  {TWO_STEP_METHODS.map((method) => {
                    const item = data.methods[method];
                    return (
                      <li key={method} className="flex flex-wrap items-start justify-between gap-2 py-3">
                        <div className="min-w-0 space-y-0.5">
                          <p className="flex flex-wrap items-center gap-2 font-medium">
                            {METHOD_LABEL[method]}
                            {item.enabled && <Badge tone="success">On</Badge>}
                            {item.enabled && data.preferred === method && <Badge>Default</Badge>}
                          </p>
                          <p className="text-xs text-muted-foreground">{METHOD_HELP[method]}</p>
                          {item.destination && (
                            <p className="text-xs text-muted-foreground">Codes go to {item.destination}.</p>
                          )}
                          {!item.enabled && !item.available && item.unavailable_reason && (
                            <p className="text-xs text-muted-foreground">{item.unavailable_reason}</p>
                          )}
                        </div>
                        <div className="flex flex-wrap gap-2">
                          {item.enabled && data.preferred !== method && (
                            <Button size="sm" variant="outline" disabled={busy}
                                    aria-label={`Make ${METHOD_LABEL[method].toLowerCase()} the default`}
                                    onClick={() => beginProof({ kind: "default", method })}>
                              Make default
                            </Button>
                          )}
                          {item.enabled ? (
                            <Button size="sm" variant="outline" disabled={busy}
                                    aria-label={`Remove ${METHOD_LABEL[method].toLowerCase()}`}
                                    onClick={() => beginProof({ kind: "remove", method })}>
                              Remove
                            </Button>
                          ) : (
                            <Button size="sm" variant="outline" disabled={busy || !item.available}
                                    aria-label={`Set up ${METHOD_LABEL[method].toLowerCase()}`}
                                    onClick={() => begin(method)}>
                              Set up
                            </Button>
                          )}
                        </div>
                      </li>
                    );
                  })}
                </ul>
                {data.enabled && flow.step === "idle" && (
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <p className="text-xs text-muted-foreground">
                      Recovery codes left: {data.recovery_codes_remaining}
                    </p>
                    <div className="flex flex-wrap gap-2">
                      <Button size="sm" variant="outline" disabled={busy}
                              onClick={() => beginProof({ kind: "regenerate" })}>
                        Create new recovery codes
                      </Button>
                      <Button size="sm" variant="outline" disabled={busy}
                              onClick={() => beginProof({ kind: "off" })}>
                        Turn off 2-step verification
                      </Button>
                    </div>
                  </div>
                )}
              </>
            )}
          </AsyncState>

          {flow.step === "password" && (
            <form className="space-y-3 rounded border border-border p-3"
                  aria-label={`Set up ${METHOD_LABEL[flow.method].toLowerCase()}`}
                  onSubmit={(e) => { e.preventDefault(); void submitPassword(flow.method); }}>
              <h3 className="text-sm font-semibold">Set up {METHOD_LABEL[flow.method].toLowerCase()}</h3>
              <p className="text-xs text-muted-foreground">
                {adding
                  ? "2-step verification is already on, so adding a method needs your password and a current code (or a recovery code)."
                  : "Switching this on signs out every other device and connected app. They will need your password and a code to sign in again. API keys are not signed out."}
              </p>
              <div className="space-y-1">
                <Label htmlFor="two-step-password">Confirm your password</Label>
                <Input id="two-step-password" type="password" autoComplete="current-password"
                       required value={password} onChange={(e) => setPassword(e.target.value)} />
              </div>
              {adding && (
                <TwoStepCodeFields methods={enabledMethods} value={proof} onChange={setProof}
                                   disabled={busy} />
              )}
              <div className="flex gap-2">
                <Button type="submit" size="sm"
                        disabled={busy || !password || (adding && !proof.code.trim())}>
                  {busy ? "Checking…" : "Continue"}
                </Button>
                <Button type="button" size="sm" variant="outline" onClick={reset}>Cancel</Button>
              </div>
            </form>
          )}

          {flow.step === "totp" && (
            <form className="space-y-3 rounded border border-border p-3"
                  aria-label="Confirm the authenticator app"
                  onSubmit={(e) => { e.preventDefault(); void submitCode(); }}>
              <h3 className="text-sm font-semibold">Scan this code with your authenticator app</h3>
              <QRCodeSVG value={flow.enrolment.otpauth_uri} size={176} marginSize={2}
                         title="QR code for your authenticator app" />
              <p className="text-xs text-muted-foreground">
                Cannot scan? Type this key into the app instead (account{" "}
                {flow.enrolment.account}, time based, {flow.enrolment.digits} digits):
              </p>
              <p className="break-all font-mono text-sm" aria-label="Authenticator key">
                {flow.enrolment.secret}
              </p>
              <p className="text-xs text-muted-foreground">
                This key is shown once. 2-step verification is not on until you enter a code
                from the app below, so a mistake here cannot lock you out.
              </p>
              <div className="space-y-1">
                <Label htmlFor="two-step-enrol-code">6-digit code from the app</Label>
                <Input id="two-step-enrol-code" autoComplete="one-time-code" required value={code}
                       onChange={(e) => setCode(e.target.value)} {...codeInputProps("totp")} />
              </div>
              <div className="flex gap-2">
                <Button type="submit" size="sm" disabled={busy || !code.trim()}>
                  {busy ? "Checking…" : "Switch on"}
                </Button>
                <Button type="button" size="sm" variant="outline" onClick={reset}>Cancel</Button>
              </div>
            </form>
          )}

          {flow.step === "sent" && (
            <form className="space-y-3 rounded border border-border p-3"
                  aria-label={`Confirm ${METHOD_LABEL[flow.method].toLowerCase()}`}
                  onSubmit={(e) => { e.preventDefault(); void submitCode(); }}>
              <h3 className="text-sm font-semibold">Enter the code we sent</h3>
              <p className="text-xs text-muted-foreground">
                A 6-digit code was sent to {flow.sent.destination ?? "your account"}. It works
                once, for 10 minutes.
              </p>
              <div className="space-y-1">
                <Label htmlFor="two-step-enrol-code">6-digit code</Label>
                <Input id="two-step-enrol-code" autoComplete="one-time-code" required value={code}
                       onChange={(e) => setCode(e.target.value)} {...codeInputProps(flow.method)} />
              </div>
              <div className="flex gap-2">
                <Button type="submit" size="sm" disabled={busy || !code.trim()}>
                  {busy ? "Checking…" : "Switch on"}
                </Button>
                <Button type="button" size="sm" variant="outline" onClick={reset}>Cancel</Button>
              </div>
            </form>
          )}

          {flow.step === "recovery" && (
            <RecoveryCodes codes={flow.codes} signedOut={flow.signedOut} onDone={() => {
              reset();
              setNotice("2-step verification is on. You will be asked for a code the next time you sign in.");
            }} />
          )}

          {flow.step === "proof" && (
            <form className="space-y-3 rounded border border-border p-3"
                  aria-label={proofTitle(flow.action)}
                  onSubmit={(e) => { e.preventDefault(); void submitProof(flow.action); }}>
              <h3 className="text-sm font-semibold">{proofTitle(flow.action)}</h3>
              <p className="text-xs text-muted-foreground">
                {flow.action.kind === "regenerate"
                  ? "The codes you saved before will stop working."
                  : flow.action.kind === "off"
                    ? "Your authenticator key, saved codes and recovery codes are deleted. Signing in will need only your password."
                    : flow.action.kind === "default"
                      ? "This method will be offered first when you sign in."
                      : "If this is your only method, 2-step verification is turned off."}
                {" "}Enter your password and a current code (or a recovery code).
              </p>
              <div className="space-y-1">
                <Label htmlFor="two-step-proof-password">Password</Label>
                <Input id="two-step-proof-password" type="password" autoComplete="current-password"
                       required value={password} onChange={(e) => setPassword(e.target.value)} />
              </div>
              <TwoStepCodeFields methods={enabledMethods} value={proof} onChange={setProof}
                                 disabled={busy} />
              <div className="flex gap-2">
                <Button type="submit" size="sm" disabled={busy || !password || !proof.code.trim()}>
                  {busy ? "Working…" : "Confirm"}
                </Button>
                <Button type="button" size="sm" variant="outline" onClick={reset}>Cancel</Button>
              </div>
            </form>
          )}
        </CardContent>
      </Card>
    </section>
  );
}
