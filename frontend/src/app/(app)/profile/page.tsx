"use client";

/** Profile: display name, postal address and time zone, plan (with the online
 *  Cancel plan button), password, download your data and delete the account
 *  (GDPR Art. 15/20 and 17). */
import { useEffect, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  changePassword, deleteMyAccount, exportMyData, getMe, saveName, saveProfile,
} from "@/lib/api/profile";
import { ApiError } from "@/lib/api/client";
import { identityApi } from "@/lib/api/identity";
import {
  MISSING_ADDRESS_NOTICE, PROFILE_MISSING_ADDRESS, addressBody, addressProblem, draftFrom,
} from "@/lib/postalAddress";
import { DEFAULT_TIMEZONE } from "@/lib/timezones";
import { AddressFields, TimezoneField } from "@/components/profile/AddressTimezoneFields";
import { clearSession } from "@/lib/api/client";
import { hardNavigate } from "@/lib/hardNavigate";
import { resetAuthStore } from "@/lib/stores/authStore";
import {
  DELETE_ACCOUNT_COPY, DELETE_CONFIRMATION, accountExportFilename, canDeleteAccount,
  deleteAccountErrorMessage, exportErrorMessage, passwordErrorMessage, validateName,
  validatePasswordChange,
} from "@/lib/profile";
import { PlanCard } from "@/components/billing/PlanCard";
import { needsTwoStepCode } from "@/lib/api/twoStep";
import { TwoStepStepUp, type TwoStepCodeValue } from "@/components/settings/TwoStepCodeFields";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Input, Label } from "@/components/ui/input";

export default function ProfilePage() {
  const qc = useQueryClient();
  const me = useQuery({ queryKey: ["me"], queryFn: getMe });
  const [name, setName] = useState("");
  const [nameMsg, setNameMsg] = useState<{ ok: boolean; text: string } | null>(null);
  const [cur, setCur] = useState("");
  const [next, setNext] = useState("");
  const [again, setAgain] = useState("");
  const [pwError, setPwError] = useState<string | null>(null);
  // 2-step verification: set once the server says a current code is needed
  // to change the password. The code is held here only until it is sent.
  const [pwStepUp, setPwStepUp] = useState<TwoStepCodeValue | null>(null);
  const [exportPw, setExportPw] = useState("");
  const [exportMsg, setExportMsg] = useState<{ ok: boolean; text: string } | null>(null);
  const [deletePw, setDeletePw] = useState("");
  const [deleteTyped, setDeleteTyped] = useState("");
  const [deleteError, setDeleteError] = useState<string | null>(null);
  const [address, setAddress] = useState(() => draftFrom(null));
  const [zone, setZone] = useState(DEFAULT_TIMEZONE);
  const [addressMsg, setAddressMsg] = useState<{ ok: boolean; text: string } | null>(null);
  const countries = useQuery({
    queryKey: ["countries"], queryFn: identityApi.countries, staleTime: Infinity,
  });

  useEffect(() => { if (me.data) setName(me.data.full_name ?? ""); }, [me.data]);
  useEffect(() => {
    if (!me.data) return;
    setAddress(draftFrom(me.data.postal_address));
    // An account with no zone on file is offered Eastern time, not its
    // browser's: nothing is stored until it presses Save.
    setZone(me.data.timezone ?? me.data.default_timezone ?? DEFAULT_TIMEZONE);
  }, [me.data]);

  const addressMut = useMutation({
    mutationFn: () => saveProfile({ postal_address: addressBody(address), timezone: zone }),
    onSuccess: (u) => {
      resetAuthStore();
      qc.setQueryData(["me"], u);
      setAddressMsg({ ok: true, text: "Saved." });
    },
    // The server's own sentence ("State / province is required ..."), when
    // it sent one.
    onError: (e) => setAddressMsg({
      ok: false,
      text: e instanceof ApiError && e.status === 422 && e.detail
        ? e.detail : "Could not save. Try again.",
    }),
  });

  const saveMut = useMutation({
    mutationFn: saveName,
    onSuccess: (u) => {
      resetAuthStore();
      qc.setQueryData(["me"], u);
      setNameMsg({ ok: true, text: "Saved." });
    },
    onError: () => setNameMsg({ ok: false, text: "Could not save. Try again." }),
  });

  const pwMut = useMutation({
    mutationFn: () => changePassword(
      cur, next, pwStepUp && pwStepUp.code.trim() ? pwStepUp : undefined),
    // The server ended every session, including this one.
    onSuccess: () => {
      clearSession();
      resetAuthStore();
      // A full load, so nothing in memory outlives the session.
      hardNavigate("/login");
    },
    onError: (e) => {
      if (needsTwoStepCode(e) && pwStepUp === null) setPwStepUp({ method: "totp", code: "" });
      else if (pwStepUp !== null) setPwStepUp({ method: pwStepUp.method, code: "" });
      setPwError(passwordErrorMessage(e));
    },
  });

  const exportMut = useMutation({
    mutationFn: () => exportMyData(exportPw),
    onSuccess: (data) => {
      const blob = new Blob([JSON.stringify(data, null, 1)], { type: "application/json" });
      const url = URL.createObjectURL(blob);
      const link = document.createElement("a");
      link.href = url;
      link.download = accountExportFilename();
      link.click();
      URL.revokeObjectURL(url);
      setExportPw("");
      setExportMsg({ ok: true, text: "Your data has been downloaded." });
    },
    onError: (e) => setExportMsg({ ok: false, text: exportErrorMessage(e) }),
  });

  const deleteMut = useMutation({
    mutationFn: () => deleteMyAccount(deletePw, deleteTyped),
    // The account no longer exists: every session was ended server-side.
    onSuccess: () => {
      clearSession();
      resetAuthStore();
      qc.clear();
      // A full load, so nothing in memory outlives the session.
      hardNavigate("/login");
    },
    onError: (e) => setDeleteError(deleteAccountErrorMessage(e)),
  });

  if (me.isLoading) return <p className="p-6 text-sm">Loading…</p>;
  if (me.isError || !me.data) return <p className="p-6 text-sm">Could not load your profile.</p>;

  return (
    <div className="mx-auto max-w-2xl space-y-6 p-4 md:p-6">
      <h1 className="text-xl font-semibold">Profile</h1>

      <Card>
        <CardHeader><CardTitle>Your name</CardTitle></CardHeader>
        <CardContent className="space-y-3">
          <div>
            <Label htmlFor="profile-email">Email</Label>
            <Input id="profile-email" value={me.data.email} disabled readOnly />
          </div>
          <div>
            <Label htmlFor="profile-name">Name</Label>
            <Input id="profile-name" value={name} maxLength={120}
                   onChange={(e) => { setName(e.target.value); setNameMsg(null); }} />
          </div>
          {nameMsg && (
            <p role={nameMsg.ok ? "status" : "alert"}
               className={`text-sm ${nameMsg.ok ? "" : "text-red-600"}`}>{nameMsg.text}</p>
          )}
          <Button disabled={saveMut.isPending}
                  onClick={() => {
                    const problem = validateName(name);
                    if (problem) { setNameMsg({ ok: false, text: problem }); return; }
                    saveMut.mutate(name);
                  }}>
            Save name
          </Button>
        </CardContent>
      </Card>

      <Card>
        <CardHeader><CardTitle>Postal address and time zone</CardTitle></CardHeader>
        <CardContent className="space-y-4">
          {(me.data.profile_missing ?? []).includes(PROFILE_MISSING_ADDRESS) && (
            <p role="status" className="rounded border border-border bg-muted p-3 text-sm">
              {MISSING_ADDRESS_NOTICE}
            </p>
          )}
          <AddressFields idPrefix="profile" draft={address}
                         onChange={(next) => { setAddress(next); setAddressMsg(null); }}
                         countries={countries.data?.countries ?? []} />
          <TimezoneField idPrefix="profile" value={zone}
                         onChange={(next) => { setZone(next); setAddressMsg(null); }} />
          {addressMsg && (
            <p role={addressMsg.ok ? "status" : "alert"}
               className={`text-sm ${addressMsg.ok ? "" : "text-red-600"}`}>{addressMsg.text}</p>
          )}
          <Button disabled={addressMut.isPending}
                  onClick={() => {
                    const problem = addressProblem(address);
                    if (problem) { setAddressMsg({ ok: false, text: problem }); return; }
                    addressMut.mutate();
                  }}>
            Save address and time zone
          </Button>
        </CardContent>
      </Card>

      <PlanCard plan={me.data.plan} />

      <Card>
        <CardHeader><CardTitle>Change password</CardTitle></CardHeader>
        <CardContent className="space-y-3">
          <div>
            <Label htmlFor="pw-cur">Current password</Label>
            <Input id="pw-cur" type="password" autoComplete="current-password"
                   value={cur} onChange={(e) => setCur(e.target.value)} />
          </div>
          <div>
            <Label htmlFor="pw-new">New password</Label>
            <Input id="pw-new" type="password" autoComplete="new-password"
                   value={next} onChange={(e) => setNext(e.target.value)} />
          </div>
          <div>
            <Label htmlFor="pw-again">Repeat new password</Label>
            <Input id="pw-again" type="password" autoComplete="new-password"
                   value={again} onChange={(e) => setAgain(e.target.value)} />
          </div>
          <p className="text-xs text-muted-foreground">
            Changing your password signs you out on every device and revokes your
            personal API keys.
          </p>
          {pwStepUp !== null && (
            <TwoStepStepUp value={pwStepUp} onChange={setPwStepUp} disabled={pwMut.isPending} />
          )}
          {pwError && <p role="alert" className="text-sm text-red-600">{pwError}</p>}
          <Button disabled={pwMut.isPending || (pwStepUp !== null && !pwStepUp.code.trim())}
                  onClick={() => {
                    const problem = validatePasswordChange(cur, next, again);
                    if (problem) { setPwError(problem); return; }
                    setPwError(null);
                    pwMut.mutate();
                  }}>
            Change password
          </Button>
        </CardContent>
      </Card>

      <Card>
        <CardHeader><CardTitle>Download your data</CardTitle></CardHeader>
        <CardContent className="space-y-3">
          <p className="text-sm text-muted-foreground">
            One JSON file with everything this account holds: profile, products, strategies,
            leads, messages, meetings and settings. Passwords and connection secrets are
            left out.
          </p>
          <div>
            <Label htmlFor="export-pw">Confirm with your password</Label>
            <Input id="export-pw" type="password" autoComplete="current-password"
                   value={exportPw}
                   onChange={(e) => { setExportPw(e.target.value); setExportMsg(null); }} />
          </div>
          {exportMsg && (
            <p role={exportMsg.ok ? "status" : "alert"}
               className={`text-sm ${exportMsg.ok ? "" : "text-red-600"}`}>{exportMsg.text}</p>
          )}
          <Button disabled={exportMut.isPending || !exportPw}
                  onClick={() => { setExportMsg(null); exportMut.mutate(); }}>
            {exportMut.isPending ? "Preparing…" : "Download my data"}
          </Button>
        </CardContent>
      </Card>

      <Card className="border-red-600/60">
        <CardHeader><CardTitle className="text-red-600">Delete account</CardTitle></CardHeader>
        <CardContent className="space-y-3">
          <p className="text-sm">{DELETE_ACCOUNT_COPY.erased}</p>
          <div className="text-sm text-muted-foreground">
            <p>Kept after deletion:</p>
            <ul className="mt-1 list-disc space-y-1 pl-5">
              {DELETE_ACCOUNT_COPY.kept.map((line) => <li key={line}>{line}</li>)}
            </ul>
          </div>
          <div className="text-sm text-muted-foreground">
            <p>Outside Vectorae&apos;s database:</p>
            <ul className="mt-1 list-disc space-y-1 pl-5">
              {DELETE_ACCOUNT_COPY.outside.map((line) => <li key={line}>{line}</li>)}
            </ul>
          </div>
          <p className="text-sm text-muted-foreground">{DELETE_ACCOUNT_COPY.workspace}</p>
          <p className="text-sm text-muted-foreground">
            Want a copy first? Use Download your data above before deleting.
          </p>
          <div>
            <Label htmlFor="delete-pw">Confirm with your password</Label>
            <Input id="delete-pw" type="password" autoComplete="current-password"
                   value={deletePw}
                   onChange={(e) => { setDeletePw(e.target.value); setDeleteError(null); }} />
          </div>
          <div>
            <Label htmlFor="delete-typed">Type {DELETE_CONFIRMATION} to confirm</Label>
            <Input id="delete-typed" autoComplete="off" value={deleteTyped}
                   onChange={(e) => { setDeleteTyped(e.target.value); setDeleteError(null); }} />
          </div>
          {deleteError && <p role="alert" className="text-sm text-red-600">{deleteError}</p>}
          <Button variant="destructive"
                  disabled={deleteMut.isPending || !canDeleteAccount(deletePw, deleteTyped)}
                  onClick={() => { setDeleteError(null); deleteMut.mutate(); }}>
            {deleteMut.isPending ? "Deleting…" : "Delete my account permanently"}
          </Button>
        </CardContent>
      </Card>
    </div>
  );
}
