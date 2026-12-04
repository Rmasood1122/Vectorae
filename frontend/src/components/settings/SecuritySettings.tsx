"use client";

/** Settings > Security (docs/features/account-security-view.md).
 *
 *  The tab is a LIST OF SECTIONS, each its own component under one heading,
 *  so another security feature is one more <section> here:
 *    1. Where you're signed in   (SignedInDevices)
 *    2. 2-step verification      (TwoStepVerification, in TwoStepSection.tsx;
 *                                 docs/features/two-step-verification.md)
 *    3. Recent activity          (RecentActivity)
 *
 *  SESSION END (MEMORY M-105). Signing out THIS device from the list ends the
 *  session like the Log out button does: clearSession() fires
 *  SESSION_ENDED_EVENT, which empties the React Query cache and sends the
 *  shell to /login. The page state held here (which row is being confirmed,
 *  the page offsets, the last message) also listens for that event and
 *  resets, so nothing of one account is left on screen for the next. */

import { useEffect, useState } from "react";
import { keepPreviousData, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { MonitorSmartphone, ShieldCheck } from "lucide-react";

import { clearSession } from "@/lib/api/client";
import {
  ACTIVITY_PAGE_SIZE,
  ACTOR_LABEL,
  SIGN_INS_PAGE_SIZE,
  activityActor,
  activityDetailText,
  lifetimeWords,
  listActivity,
  listSignIns,
  revokeOtherSignIns,
  revokeSignIn,
  type SignIn,
} from "@/lib/api/accountSecurity";
import { SESSION_ENDED_EVENT } from "@/lib/sessionEvents";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { ConfirmDialog } from "@/components/ui/dialog";
import { AsyncState } from "@/components/ui/skeleton";
import { TwoStepVerification } from "@/components/settings/TwoStepSection";
// Lazy: recharts loads as its own chunk the first time this tab renders, not
// with the rest of Settings. signIns.ts itself imports no chart code.
import {
  LazySignInsByDeviceDonut,
  LazySignInsPerDayChart,
} from "@/components/analytics/signInCharts.lazy";
import { signInsByDevice, signInsPerDay } from "@/components/analytics/signIns";

export const SIGN_INS_KEY = "account-security-sign-ins";
export const ACTIVITY_KEY = "account-security-activity";

function when(iso: string | null): string {
  if (!iso) return "unknown";
  const date = new Date(iso);
  return Number.isNaN(date.getTime()) ? "unknown" : date.toLocaleString();
}

function errorText(err: unknown, fallback: string): string {
  return err instanceof Error && err.message ? err.message : fallback;
}

/** Run `reset` whenever this tab's session ends or is replaced. */
function useResetOnSessionEnd(reset: () => void) {
  useEffect(() => {
    window.addEventListener(SESSION_ENDED_EVENT, reset);
    return () => window.removeEventListener(SESSION_ENDED_EVENT, reset);
    // `reset` only calls state setters, which are stable.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);
}

function Pager({
  label, offset, limit, total, shown, onChange,
}: {
  label: string;
  offset: number;
  limit: number;
  total: number;
  shown: number;
  onChange: (offset: number) => void;
}) {
  if (total <= limit && offset === 0) {
    return <p className="text-xs text-muted-foreground">Showing all {total}.</p>;
  }
  const first = total === 0 ? 0 : offset + 1;
  const last = offset + shown;
  return (
    <nav aria-label={`${label} pages`} className="flex flex-wrap items-center gap-2 text-xs">
      <span className="text-muted-foreground">
        Showing {first}–{last} of {total}
      </span>
      <Button size="sm" variant="outline" disabled={offset === 0}
              onClick={() => onChange(Math.max(0, offset - limit))}>
        Previous
      </Button>
      <Button size="sm" variant="outline" disabled={last >= total}
              onClick={() => onChange(offset + limit)}>
        Next
      </Button>
    </nav>
  );
}

function browserTimeZone(): string {
  try {
    return Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC";
  } catch {
    return "UTC";
  }
}

/** Two charts built from the sign-ins ALREADY LISTED above -- the page that
 *  is loaded, with the same "show ended" filter -- and nothing else. They are
 *  one page of a longer list whenever `total` is larger, and both the caption
 *  here and each chart say so: a page is never shown as a total (M-97). */
export function SignInCharts({
  items, total, endedShown,
}: { items: SignIn[]; total: number; endedShown: boolean }) {
  if (items.length === 0) return null;
  const zone = browserTimeZone();
  const partial = { shown: items.length, total };
  const which = endedShown ? "sign-ins" : "active sign-ins";
  const scope = total > items.length
    ? `the ${items.length} ${which} listed above, out of ${total}. They are not a full history`
    : `the ${items.length} ${which} listed above`;
  return (
    <div className="space-y-3" role="group" aria-label="Sign-in charts">
      <p className="text-xs text-muted-foreground">
        These charts count only {scope}.
        {endedShown ? "" : " Tick \"Show ended sign-ins\" to include the ones that are over."}
        {" "}A sign-in is counted on the day it was first seen.
      </p>
      <div className="grid gap-3 md:grid-cols-2">
        <LazySignInsPerDayChart
          days={signInsPerDay(items.map((item) => item.first_seen_at), zone)}
          timezone={zone} partial={partial} />
        <LazySignInsByDeviceDonut
          devices={signInsByDevice(items.map((item) =>
            item.kind === "connector" ? (item.connector_name || "Connected assistant") : item.device))}
          partial={partial} />
      </div>
    </div>
  );
}

function deviceTitle(item: SignIn): string {
  if (item.kind === "connector") return item.connector_name || "Connected assistant";
  return item.device;
}

export function SignedInDevices() {
  const qc = useQueryClient();
  const [offset, setOffset] = useState(0);
  const [showEnded, setShowEnded] = useState(false);
  const [confirming, setConfirming] = useState<SignIn | null>(null);
  const [confirmingOthers, setConfirmingOthers] = useState(false);
  const [notice, setNotice] = useState<string | null>(null);
  const [failure, setFailure] = useState<string | null>(null);

  useResetOnSessionEnd(() => {
    setOffset(0);
    setShowEnded(false);
    setConfirming(null);
    setConfirmingOthers(false);
    setNotice(null);
    setFailure(null);
  });

  const page = useQuery({
    queryKey: [SIGN_INS_KEY, offset, showEnded],
    queryFn: () => listSignIns({
      limit: SIGN_INS_PAGE_SIZE, offset, activeOnly: !showEnded,
    }),
    placeholderData: keepPreviousData,
  });

  const refreshLists = () => {
    void qc.invalidateQueries({ queryKey: [SIGN_INS_KEY] });
    void qc.invalidateQueries({ queryKey: [ACTIVITY_KEY] });
  };

  const revoke = useMutation({
    mutationFn: (item: SignIn) => revokeSignIn(item.id),
    onMutate: () => { setFailure(null); setNotice(null); },
    onSuccess: (result) => {
      setConfirming(null);
      if (result.current) {
        // This device was signed out: end the session here as Log out does.
        clearSession();
        return;
      }
      setNotice(result.message);
      refreshLists();
    },
    onError: (err) => {
      setConfirming(null);
      setFailure(errorText(err, "Could not sign that device out."));
    },
  });

  const revokeOthers = useMutation({
    mutationFn: revokeOtherSignIns,
    onMutate: () => { setFailure(null); setNotice(null); },
    onSuccess: (result) => {
      setConfirmingOthers(false);
      setNotice(result.message);
      setOffset(0);
      refreshLists();
    },
    onError: (err) => {
      setConfirmingOthers(false);
      setFailure(errorText(err, "Could not sign out the other devices."));
    },
  });

  const data = page.data;
  const lag = data ? lifetimeWords(data.access_token_lifetime_seconds) : "a short while";
  const busy = revoke.isPending || revokeOthers.isPending;

  return (
    <section aria-labelledby="security-sign-ins-heading">
      <Card>
        <CardHeader>
          <CardTitle className="flex items-center gap-2 text-sm" id="security-sign-ins-heading">
            <MonitorSmartphone size={16} aria-hidden="true" /> Where you&apos;re signed in
          </CardTitle>
          <p className="text-xs text-muted-foreground">
            Each sign-in to your account, newest first. The address is the network (IP) address
            the sign-in came from; no city or country is looked up. The address is the one
            reported by the network path and can be inaccurate or forged. The device name is read
            from what the browser reports about itself. A device you sign out can keep working
            for up to {lag}, until its current access expires; it cannot renew it.
          </p>
        </CardHeader>
        <CardContent className="space-y-3">
          {notice && <p role="status" className="rounded border border-border bg-muted p-2 text-xs">{notice}</p>}
          {failure && (
            <p role="alert" className="rounded border border-destructive/40 p-2 text-xs text-destructive">
              {failure}
            </p>
          )}
          <div className="flex flex-wrap items-center justify-between gap-2">
            <label className="flex items-center gap-2 text-xs" htmlFor="security-show-ended">
              <input id="security-show-ended" type="checkbox" checked={showEnded}
                     onChange={(e) => { setShowEnded(e.target.checked); setOffset(0); }} />
              Show ended sign-ins
            </label>
            <Button size="sm" variant="outline" disabled={busy || !data}
                    onClick={() => setConfirmingOthers(true)}>
              Sign out everywhere else
            </Button>
          </div>
          {data && !data.current_known && (
            <p className="text-xs text-muted-foreground">
              We could not tell which of these is the device you are using now, so none is marked.
            </p>
          )}
          <AsyncState isLoading={page.isLoading} error={page.error}
                      empty={!data || data.items.length === 0}
                      emptyLabel={showEnded ? "No sign-ins on record." : "No active sign-ins."}>
            <ul aria-label="Sign-ins" className="divide-y divide-border text-sm">
              {data?.items.map((item) => (
                <li key={item.id} className="flex flex-wrap items-start justify-between gap-2 py-3">
                  <div className="min-w-0 space-y-0.5">
                    <p className="flex flex-wrap items-center gap-2 font-medium">
                      {deviceTitle(item)}
                      {item.current && <Badge tone="success">This device</Badge>}
                      {item.kind === "connector" && <Badge>Connected assistant</Badge>}
                      {!item.active && <Badge tone="default">{item.ended_label ?? "Ended"}</Badge>}
                    </p>
                    <p className="text-xs text-muted-foreground">
                      Address {item.ip ?? "not recorded"} · First seen {when(item.first_seen_at)} ·
                      Last active {when(item.last_active_at)}
                      {!item.active && item.ended_at ? ` · Ended ${when(item.ended_at)}` : ""}
                    </p>
                    {item.user_agent && (
                      <p className="break-all text-[11px] text-muted-foreground">{item.user_agent}</p>
                    )}
                  </div>
                  {item.active && (
                    <Button size="sm" variant="outline" disabled={busy}
                            aria-label={`Sign out ${deviceTitle(item)}${item.current ? " (this device)" : ""}, address ${item.ip ?? "not recorded"}`}
                            onClick={() => setConfirming(item)}>
                      Sign out
                    </Button>
                  )}
                </li>
              ))}
            </ul>
            {data && (
              <Pager label="Sign-in" offset={data.offset} limit={data.limit} total={data.total}
                     shown={data.items.length} onChange={setOffset} />
            )}
            {data && (
              <SignInCharts items={data.items} total={data.total} endedShown={showEnded} />
            )}
          </AsyncState>
        </CardContent>
      </Card>

      <ConfirmDialog
        open={confirming !== null}
        onClose={() => setConfirming(null)}
        onConfirm={() => { if (confirming) revoke.mutate(confirming); }}
        title={confirming?.current ? "Sign out this device?" : "Sign out this sign-in?"}
        body={confirming === null ? "" : confirming.current
          ? "You will be signed out here and taken to the sign-in page."
          : confirming.kind === "connector"
            ? `${deviceTitle(confirming)} will be disconnected from your account at once.`
            : `${deviceTitle(confirming)} (address ${confirming.ip ?? "not recorded"}) will be signed out. It can keep working for up to ${lag}, until its current access expires.`}
        confirmLabel="Sign out"
      />
      <ConfirmDialog
        open={confirmingOthers}
        onClose={() => setConfirmingOthers(false)}
        onConfirm={() => revokeOthers.mutate()}
        title="Sign out everywhere else?"
        body={`Every other sign-in to your account will be ended, connected assistants included. This device stays signed in. The others can keep working for up to ${lag}, until their current access expires.`}
        confirmLabel="Sign out everywhere else"
      />
    </section>
  );
}

export function RecentActivity() {
  const [offset, setOffset] = useState(0);
  useResetOnSessionEnd(() => setOffset(0));

  const page = useQuery({
    queryKey: [ACTIVITY_KEY, offset],
    queryFn: () => listActivity({ limit: ACTIVITY_PAGE_SIZE, offset }),
    placeholderData: keepPreviousData,
  });
  const data = page.data;

  return (
    <section aria-labelledby="security-activity-heading">
      <Card>
        <CardHeader>
          <CardTitle className="flex items-center gap-2 text-sm" id="security-activity-heading">
            <ShieldCheck size={16} aria-hidden="true" /> Recent activity
          </CardTitle>
          <p className="text-xs text-muted-foreground">
            Security events on your account, newest first: sign-ins, failed sign-ins, password
            changes, API keys, connected assistants, exports and deletions. For something you did,
            the address shown is the one reported by the network path and can be inaccurate or
            forged. For something done by someone else, you are told who it was in general terms
            (a member of your workspace, or a Vectorae administrator) and not their address or
            device.
          </p>
        </CardHeader>
        <CardContent className="space-y-3">
          <AsyncState isLoading={page.isLoading} error={page.error}
                      empty={!data || data.items.length === 0}
                      emptyLabel="No security events on record yet.">
            <ul aria-label="Security events" className="divide-y divide-border text-sm">
              {data?.items.map((item) => {
                const extra = activityDetailText(item);
                const actor = activityActor(item);
                return (
                  <li key={item.id} className="space-y-0.5 py-2">
                    <p className="font-medium">
                      {item.label}
                      {extra && <span className="font-normal text-muted-foreground"> ({extra})</span>}
                    </p>
                    <p className="text-xs text-muted-foreground">
                      {when(item.at)}
                      {actor === "you"
                        ? ` · Address ${item.ip ?? "not recorded"} · ${item.device ?? "Unknown device"}`
                        : ` · ${ACTOR_LABEL[actor]}`}
                    </p>
                  </li>
                );
              })}
            </ul>
            {data && (
              <Pager label="Activity" offset={data.offset} limit={data.limit} total={data.total}
                     shown={data.items.length} onChange={setOffset} />
            )}
          </AsyncState>
        </CardContent>
      </Card>
    </section>
  );
}

/** The Security tab: one section per security feature, in order. */
export function SecuritySettings() {
  return (
    <div className="space-y-6">
      <SignedInDevices />
      <TwoStepVerification />
      <RecentActivity />
    </div>
  );
}
