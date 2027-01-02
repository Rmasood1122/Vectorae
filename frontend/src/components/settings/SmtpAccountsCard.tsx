"use client";

import { useEffect, useRef, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { CheckCircle2, Loader2, Mail, Plus, Trash2, XCircle, Zap } from "lucide-react";
import {
  createSmtpAccount,
  deleteSmtpAccount,
  groupMailboxes,
  listSmtpAccounts,
  patchSmtpAccount,
  runMailboxTest,
  type SmtpAccountPatch,
  suggestedDisplayName,
  testSmtpAccount,
  type CreateSmtpAccountPayload,
  type InactiveMailbox,
  type SmtpAccount,
} from "@/lib/api/smtpAccounts";
import { AsyncState } from "@/components/ui/skeleton";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Input, Label, Textarea } from "@/components/ui/input";
import { useToast } from "@/components/ui/toast";

const MAX = 50;

/** `use_tls: false` = implicit TLS (SMTP_SSL, usually port 465); true = STARTTLS.
 *  Cloudflare Email Service needs implicit TLS on 465 and the username
 *  `api_token`, with the Cloudflare API token as the password
 *  (app/services/cloudflare_smtp.py). Other providers keep STARTTLS on 587. */
const SMTP_PRESETS: Record<
  string,
  { host: string; port: number; use_tls?: boolean; username?: string; imap_host?: string }
> = {
  "Gmail (App Password)": { host: "smtp.gmail.com", port: 587, imap_host: "imap.gmail.com" },
  "Outlook / Office 365": { host: "smtp.office365.com", port: 587 },
  "Yahoo Mail": { host: "smtp.mail.yahoo.com", port: 587, imap_host: "imap.mail.yahoo.com" },
  "Zoho Mail": { host: "smtp.zoho.com", port: 587, imap_host: "imap.zoho.com" },
  "Cloudflare Email (API token)": {
    host: "smtp.mx.cloudflare.net", port: 465, use_tls: false, username: "api_token",
  },
  "Custom": { host: "", port: 587 },
};

const FIXED_USERNAMES = Object.values(SMTP_PRESETS).flatMap((p) => p.username ?? []);

const BLANK: CreateSmtpAccountPayload = {
  email_address: "",
  display_name: "",
  smtp_host: "smtp.gmail.com",
  smtp_port: 587,
  smtp_username: "",
  smtp_password: "",
  use_tls: true,
  daily_limit: 25,
  imap_port: 993,
};

function AddAccountForm({ onDone }: { onDone: () => void }) {
  const toast = useToast();
  const qc = useQueryClient();
  const [form, setForm] = useState<CreateSmtpAccountPayload>(BLANK);
  const [preset, setPreset] = useState("Gmail (App Password)");

  const create = useMutation({
    mutationFn: createSmtpAccount,
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["smtp-accounts"] });
      toast("Email account connected", "success");
      onDone();
    },
    onError: (e) => toast((e as Error).message, "error"),
  });

  function applyPreset(name: string) {
    setPreset(name);
    const p = SMTP_PRESETS[name];
    if (p) {
      setForm((f) => ({
        ...f,
        smtp_host: p.host,
        smtp_port: p.port,
        use_tls: p.use_tls ?? true,
        // A fixed username (Cloudflare) must not stay behind for the next provider.
        smtp_username: p.username
          ?? (FIXED_USERNAMES.includes(f.smtp_username) ? f.email_address : f.smtp_username),
        imap_host: p.imap_host ?? "",
      }));
    }
  }

  function field(key: keyof CreateSmtpAccountPayload, value: string | number | boolean) {
    setForm((f) => ({ ...f, [key]: value }));
  }

  function submit(e: React.FormEvent) {
    e.preventDefault();
    if (!form.email_address || !form.smtp_host || !form.smtp_username || !form.smtp_password) {
      toast("Fill in all required fields", "error");
      return;
    }
    // A blank reply-inbox host is sent as absent, not as an empty string.
    const imap = (form.imap_host ?? "").trim();
    create.mutate({ ...form, imap_host: imap || undefined });
  }

  return (
    <form onSubmit={submit} className="space-y-4 rounded border border-border bg-muted/20 p-4">
      <p className="text-sm font-medium">Add email account</p>

      {/* Provider preset */}
      <div className="space-y-1">
        <Label>Provider</Label>
        <div className="flex flex-wrap gap-2">
          {Object.keys(SMTP_PRESETS).map((name) => (
            <button
              key={name}
              type="button"
              onClick={() => applyPreset(name)}
              className={`rounded border px-2.5 py-1 text-xs transition-colors ${
                preset === name
                  ? "border-primary bg-primary text-primary-foreground"
                  : "border-border bg-card hover:bg-muted"
              }`}
            >
              {name}
            </button>
          ))}
        </div>
      </div>

      <div className="grid gap-3 sm:grid-cols-2">
        <div className="space-y-1">
          <Label htmlFor="email_address">From address *</Label>
          <Input
            id="email_address"
            type="email"
            placeholder="you@yourdomain.com"
            value={form.email_address}
            onChange={(e) => {
              const email = e.target.value;
              // The username follows the address until it is set to something else.
              setForm((f) => ({
                ...f,
                email_address: email,
                smtp_username: !f.smtp_username || f.smtp_username === f.email_address
                  ? email : f.smtp_username,
              }));
            }}
          />
        </div>
        <div className="space-y-1">
          <Label htmlFor="display_name">Display name (optional)</Label>
          <Input
            id="display_name"
            placeholder="Rehan at LeadValet"
            value={form.display_name ?? ""}
            onChange={(e) => field("display_name", e.target.value)}
          />
        </div>
        <div className="space-y-1">
          <Label htmlFor="smtp_host">SMTP host *</Label>
          <Input
            id="smtp_host"
            placeholder="smtp.gmail.com"
            value={form.smtp_host}
            onChange={(e) => field("smtp_host", e.target.value)}
          />
        </div>
        <div className="space-y-1">
          <Label htmlFor="smtp_port">Port</Label>
          <Input
            id="smtp_port"
            type="number"
            value={form.smtp_port}
            onChange={(e) => field("smtp_port", parseInt(e.target.value, 10) || 587)}
          />
        </div>
        <div className="space-y-1">
          <Label htmlFor="imap_host">Reply inbox host (IMAP, optional)</Label>
          <Input
            id="imap_host"
            placeholder="imap.zoho.com"
            value={form.imap_host ?? ""}
            onChange={(e) => field("imap_host", e.target.value)}
          />
        </div>
        <div className="space-y-1">
          <Label htmlFor="imap_port">Reply inbox port</Label>
          <Input
            id="imap_port"
            type="number"
            value={form.imap_port ?? 993}
            onChange={(e) => field("imap_port", parseInt(e.target.value, 10) || 993)}
          />
        </div>
        <div className="space-y-1">
          <Label htmlFor="smtp_tls">Encryption</Label>
          <select
            id="smtp_tls"
            className="h-9 w-full rounded border border-border bg-background px-2 text-sm"
            value={form.use_tls ? "starttls" : "implicit"}
            onChange={(e) => field("use_tls", e.target.value === "starttls")}
          >
            <option value="starttls">STARTTLS (usually port 587)</option>
            <option value="implicit">Implicit TLS / SSL (usually port 465)</option>
          </select>
        </div>
        <div className="space-y-1">
          <Label htmlFor="smtp_username">SMTP username *</Label>
          <Input
            id="smtp_username"
            // A browser fills this pair with the Vectorae sign-in otherwise.
            autoComplete="off"
            placeholder="same as from address"
            value={form.smtp_username}
            onChange={(e) => field("smtp_username", e.target.value)}
          />
        </div>
        <div className="space-y-1">
          <Label htmlFor="smtp_password">
            {preset === "Gmail (App Password)" ? "App password *" : "Password *"}
          </Label>
          <Input
            id="smtp_password"
            type="password"
            autoComplete="new-password"
            placeholder={preset === "Gmail (App Password)" ? "16-char app password" : ""}
            value={form.smtp_password}
            onChange={(e) => field("smtp_password", e.target.value)}
          />
          {preset === "Gmail (App Password)" && (
            <p className="text-xs text-muted-foreground">
              Google account → Security → 2-Step Verification → App passwords
            </p>
          )}
        </div>
        <div className="space-y-1">
          <Label htmlFor="daily_limit">Sends per day (max 50)</Label>
          <Input
            id="daily_limit"
            type="number"
            min={1}
            max={50}
            value={form.daily_limit}
            onChange={(e) => field("daily_limit", Math.min(50, parseInt(e.target.value, 10) || 25))}
          />
        </div>
      </div>

      <div className="flex gap-2">
        <Button type="submit" size="sm" disabled={create.isPending}>
          {create.isPending && <Loader2 className="mr-1.5 h-3.5 w-3.5 animate-spin" />}
          Connect account
        </Button>
        <Button type="button" size="sm" variant="outline" onClick={onDone}>
          Cancel
        </Button>
      </div>
    </form>
  );
}

/** What a removal does, said before it happens: the server erases the
 *  stored password and the mailbox cannot be switched back on
 *  (docs/features/inactive-mailboxes.md). */
function removalQuestion(address: string): string {
  return (
    `Remove ${address}? Its stored password is erased and it cannot be switched back on. ` +
    "To use this mailbox again you add it again as a new one. Emails already sent from it " +
    "stay in your reports."
  );
}

const REMOVED_TOAST = "Mailbox removed. Its stored password was erased.";

type RowNote = { tone: "ok" | "error"; text: string };

/** The full mailbox test: the mailbox emails the connected Gmail, that Gmail
 *  replies, Vectorae reads the reply and answers it. The verdict stays on the
 *  row, because a toast is gone before a test of a minute or more is read. */
function useMailboxTest(id: string, setNote: (note: RowNote | null) => void) {
  const [testing, setTesting] = useState(false);
  const running = useRef<AbortController | null>(null);
  useEffect(() => () => running.current?.abort(), []);

  async function test() {
    const controller = new AbortController();
    running.current = controller;
    setTesting(true);
    setNote({ tone: "ok", text: "Checking the logins, then sending a test email…" });
    let note: RowNote;
    try {
      const end = await runMailboxTest(id, {
        signal: controller.signal,
        onProgress: (s) => {
          if (!controller.signal.aborted) {
            setNote({ tone: "ok", text: `${s.message} Keep this page open.` });
          }
        },
      });
      note = {
        tone: end.status === "passed" ? "ok" : "error",
        text: [end.message, end.warning].filter(Boolean).join(" "),
      };
    } catch (e) {
      note = { tone: "error", text: (e as Error).message || "The test failed." };
    }
    if (controller.signal.aborted) return;
    setNote(note);
    setTesting(false);
  }

  return { testing, test };
}

function NoteLine({ note }: { note: RowNote | null }) {
  return (
    <p
      role="status"
      className={`w-full text-xs empty:sr-only ${note?.tone === "error" ? "text-[rgb(var(--destructive))]" : "text-muted-foreground"}`}
    >
      {note?.text}
    </p>
  );
}

/** Correct the stored login. The username is shown because a wrong one looks
 *  exactly like a wrong password. Only what was changed is sent. */
function LoginForm({ account, disabled, onSave }: {
  account: SmtpAccount;
  disabled: boolean;
  onSave: (patch: SmtpAccountPatch) => void;
}) {
  const [username, setUsername] = useState(account.smtp_username);
  const [password, setPassword] = useState("");
  const name = username.trim();
  const renamed = name !== "" && name !== account.smtp_username;
  return (
    <form
      className="flex w-full flex-wrap items-end gap-2"
      onSubmit={(e) => {
        e.preventDefault();
        onSave({
          ...(renamed ? { smtp_username: name } : {}),
          ...(password ? { smtp_password: password } : {}),
        });
      }}
    >
      <div className="space-y-1">
        <Label htmlFor={`smtp-username-${account.id}`}>Username for {account.email_address}</Label>
        <Input
          id={`smtp-username-${account.id}`}
          autoComplete="off"
          value={username}
          onChange={(e) => setUsername(e.target.value)}
        />
      </div>
      <div className="space-y-1">
        <Label htmlFor={`smtp-password-${account.id}`}>New password for {account.email_address}</Label>
        <Input
          id={`smtp-password-${account.id}`}
          type="password"
          autoComplete="new-password"
          placeholder="Blank keeps the saved one"
          value={password}
          onChange={(e) => setPassword(e.target.value)}
        />
      </div>
      <Button type="submit" size="sm" disabled={disabled || (!password && !renamed)}>
        Save login
      </Button>
    </form>
  );
}

/** Said on the row when the username is not the address: right for a few
 *  providers, and otherwise the reason every login fails. */
function SignsInAs({ account }: { account: SmtpAccount }) {
  const { smtp_username: username, email_address: address } = account;
  if (!username || username.toLowerCase() === address.toLowerCase()) return null;
  return (
    <span className="ml-2">signs in as &quot;{username}&quot;</span>
  );
}

function AccountRow({ account }: { account: SmtpAccount }) {
  const toast = useToast();
  const qc = useQueryClient();
  const [note, setNote] = useState<RowNote | null>(null);
  const { testing, test } = useMailboxTest(account.id, setNote);

  const remove = useMutation({
    mutationFn: () => deleteSmtpAccount(account.id),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["smtp-accounts"] });
      // A removed mailbox is erased server-side and no longer listed at all.
      toast(REMOVED_TOAST, "success");
    },
    onError: (e) => toast((e as Error).message, "error"),
  });

  const toggleActive = useMutation({
    mutationFn: () => patchSmtpAccount(account.id, { is_active: !account.is_active }),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["smtp-accounts"] }),
    onError: (e) => toast((e as Error).message, "error"),
  });

  const [editingLogin, setEditingLogin] = useState(false);
  const saveLogin = useMutation({
    mutationFn: (patch: SmtpAccountPatch) => patchSmtpAccount(account.id, patch),
    onSuccess: () => {
      setEditingLogin(false);
      setNote({ tone: "ok", text: "Login saved. Press Test to check it." });
      qc.invalidateQueries({ queryKey: ["smtp-accounts"] });
    },
    onError: (e) => setNote({ tone: "error", text: `Login not saved: ${(e as Error).message}` }),
  });

  // Naming a mailbox. The field opens prefilled with the account's own name
  // when it has one, otherwise with a SUGGESTION from the address -- never
  // saved by itself, because "Carla" is right for carla@ and wrong for info@.
  const [naming, setNaming] = useState(false);
  const [nameDraft, setNameDraft] = useState("");
  const [signatureDraft, setSignatureDraft] = useState("");

  function openNaming() {
    setNameDraft(account.display_name ?? suggestedDisplayName(account.email_address));
    setSignatureDraft(account.signature ?? "");
    setNaming(true);
  }

  const saveName = useMutation({
    mutationFn: () => patchSmtpAccount(account.id, {
      display_name: nameDraft.trim(),
      ...(signatureDraft.trim() !== (account.signature ?? "")
        ? { signature: signatureDraft.trim() } : {}),
    }),
    onSuccess: () => {
      setNaming(false);
      qc.invalidateQueries({ queryKey: ["smtp-accounts"] });
      toast("Name and signature saved", "success");
    },
    onError: (e) => toast((e as Error).message, "error"),
  });

  return (
    <div className="flex flex-wrap items-center justify-between gap-3 rounded border border-border bg-card p-3">
      <div className="flex items-center gap-2 min-w-0">
        <Mail className="h-4 w-4 shrink-0 text-muted-foreground" aria-hidden />
        <div className="min-w-0">
          <p className="truncate text-sm font-medium">
            {account.display_name ? `${account.display_name} <${account.email_address}>` : account.email_address}
          </p>
          <p className="text-xs text-muted-foreground">
            {account.smtp_host}:{account.smtp_port} · {account.daily_limit} sends/day
            {!account.is_active && (
              <span className="ml-2 text-[rgb(var(--warning))]">paused</span>
            )}
            <SignsInAs account={account} />
          </p>
        </div>
      </div>
      <div className="flex items-center gap-2 shrink-0">
        <Button
          size="sm"
          variant="outline"
          onClick={openNaming}
          aria-label={`${account.display_name ? "Rename" : "Name"} ${account.email_address}`}
        >
          <span className="hidden sm:inline">{account.display_name ? "Name & signature" : "Name"}</span>
          <span className="sm:hidden">{account.display_name ? "Rename" : "Name"}</span>
        </Button>
        <Button
          size="sm"
          variant="outline"
          disabled={testing}
          onClick={() => setEditingLogin((v) => !v)}
          aria-expanded={editingLogin}
          aria-label={`Login of ${account.email_address}`}
        >
          Login
        </Button>
        <Button
          size="sm"
          variant="outline"
          disabled={testing}
          onClick={test}
          aria-label={`Test ${account.email_address}`}
        >
          {testing ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Zap className="h-3.5 w-3.5" />}
          <span className="ml-1 hidden sm:inline">{testing ? "Testing…" : "Test"}</span>
        </Button>
        <Button
          size="sm"
          variant="outline"
          onClick={() => toggleActive.mutate()}
          disabled={toggleActive.isPending}
        >
          {account.is_active ? (
            <><CheckCircle2 className="h-3.5 w-3.5 text-[rgb(var(--success))]" /><span className="ml-1 hidden sm:inline">Active</span></>
          ) : (
            <><XCircle className="h-3.5 w-3.5 text-[rgb(var(--warning))]" /><span className="ml-1 hidden sm:inline">Paused</span></>
          )}
        </Button>
        <Button
          size="sm"
          variant="ghost"
          className="text-[rgb(var(--destructive))] hover:bg-[rgb(var(--destructive))]/10"
          onClick={() => {
            if (window.confirm(removalQuestion(account.email_address))) remove.mutate();
          }}
          disabled={remove.isPending}
          aria-label={`Remove ${account.email_address}`}
        >
          <Trash2 className="h-3.5 w-3.5" />
        </Button>
      </div>
      {editingLogin && (
        <LoginForm
          account={account}
          disabled={saveLogin.isPending || testing}
          onSave={(patch) => saveLogin.mutate(patch)}
        />
      )}
      {naming && (
        <div className="flex w-full flex-wrap items-end gap-2 border-t border-border pt-3">
          <div className="min-w-0 flex-1">
            <label
              htmlFor={`display-name-${account.id}`}
              className="block text-xs text-muted-foreground"
            >
              Display name
            </label>
            <Input
              id={`display-name-${account.id}`}
              value={nameDraft}
              maxLength={200}
              placeholder="The name a recipient sees"
              onChange={(e) => setNameDraft(e.target.value)}
            />
            <p className="mt-1 text-xs text-muted-foreground">
              Shown beside {account.email_address}, and the name your emails are
              signed with.
            </p>
            <label
              htmlFor={`signature-${account.id}`}
              className="mt-3 block text-xs text-muted-foreground"
            >
              Signature
            </label>
            <Textarea
              id={`signature-${account.id}`}
              rows={3}
              value={signatureDraft}
              maxLength={500}
              placeholder={`${nameDraft.trim() || "Display name"}\nYour company name`}
              onChange={(e) => setSignatureDraft(e.target.value)}
            />
            <p className="mt-1 text-xs text-muted-foreground">
              Added to every email from this mailbox. Leave it blank to use the
              display name and your company name.
            </p>
          </div>
          <div className="flex items-center gap-2">
            <Button
              size="sm"
              onClick={() => saveName.mutate()}
              disabled={saveName.isPending || nameDraft.trim().length === 0}
            >
              {saveName.isPending ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : null}
              <span className={saveName.isPending ? "ml-1" : ""}>Save name</span>
            </Button>
            <Button size="sm" variant="outline" onClick={() => setNaming(false)}>
              Cancel
            </Button>
          </div>
        </div>
      )}
      <NoteLine note={note} />
    </div>
  );
}

/** Why a mailbox is off is not recorded anywhere (one boolean covers a
 *  rejected login and a pause), so this says exactly that. A REMOVED mailbox
 *  is different: the server erases it and never lists it here. */
const OFF_EXPLANATION =
  "This mailbox is switched off. Vectorae switches a mailbox off when its login is " +
  "rejected or when it is paused — it cannot tell which. A removed mailbox is not listed.";

/** True per the send path: Gmail is used only when the user has no active
 *  custom mailbox (app/workers/outreach_tasks.py _account_for_strategy). */
const NONE_ACTIVE =
  "No custom SMTP mailbox can send. Email will go from your connected Gmail if you have one.";

/** The login test, as a sentence: null when the server accepted the login. */
async function loginProblem(id: string): Promise<string | null> {
  try {
    const r = await testSmtpAccount(id);
    return r.ok ? null : (r.detail ?? "The login test failed.");
  } catch (e) {
    return (e as Error).message || "The login test failed.";
  }
}

function InactiveRow({ row }: { row: InactiveMailbox }) {
  const { account, duplicate, blockedByActive } = row;
  const address = account.email_address;
  const qc = useQueryClient();
  const toast = useToast();
  const [busy, setBusy] = useState<"switch" | "password" | "remove" | null>(null);
  const [note, setNote] = useState<RowNote | null>(null);
  const { testing, test } = useMailboxTest(account.id, setNote);
  const locked = busy !== null || testing;
  const [editing, setEditing] = useState(false);

  async function switchOn() {
    setBusy("switch");
    setNote(null);
    const problem = await loginProblem(account.id);
    if (problem !== null) {
      setNote({ tone: "error", text: `Not switched on: ${problem}` });
      setBusy(null);
      return;
    }
    try {
      await patchSmtpAccount(account.id, { is_active: true });
      await qc.invalidateQueries({ queryKey: ["smtp-accounts"] });
    } catch (e) {
      setNote({ tone: "error", text: `Not switched on: ${(e as Error).message}` });
    }
    setBusy(null);
  }

  async function removeMailbox() {
    if (!window.confirm(removalQuestion(address))) return;
    setBusy("remove");
    setNote(null);
    try {
      await deleteSmtpAccount(account.id);
      toast(REMOVED_TOAST, "success");
      await qc.invalidateQueries({ queryKey: ["smtp-accounts"] });
    } catch (e) {
      setNote({ tone: "error", text: `Not removed: ${(e as Error).message}` });
    }
    setBusy(null);
  }

  async function saveLogin(patch: SmtpAccountPatch) {
    setBusy("password");
    setNote(null);
    try {
      await patchSmtpAccount(account.id, patch);
      setEditing(false);
      setNote({
        tone: "ok",
        text: "Login saved. It has not been tested yet, and the mailbox is still switched off.",
      });
      await qc.invalidateQueries({ queryKey: ["smtp-accounts"] });
    } catch (err) {
      setNote({ tone: "error", text: `Login not saved: ${(err as Error).message}` });
    }
    setBusy(null);
  }

  return (
    <li className="space-y-2 rounded border border-border bg-card p-3">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex min-w-0 items-center gap-2">
          <Mail className="h-4 w-4 shrink-0 text-muted-foreground" aria-hidden />
          <p className="truncate text-sm font-medium">{address}</p>
          {duplicate && (
            <span className="rounded border border-border px-1.5 py-0.5 text-xs text-[rgb(var(--warning))]">
              Duplicate
            </span>
          )}
          <span className="text-xs"><SignsInAs account={account} /></span>
        </div>
        <div className="flex shrink-0 flex-wrap items-center gap-2">
          <Button
            size="sm"
            variant="outline"
            disabled={locked}
            onClick={test}
            aria-label={`Test ${address}`}
          >
            {testing
              ? <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden />
              : <Zap className="h-3.5 w-3.5" aria-hidden />}
            <span className="ml-1">{testing ? "Testing…" : "Test"}</span>
          </Button>
          <Button
            size="sm"
            variant="outline"
            disabled={locked}
            onClick={() => setEditing((v) => !v)}
            aria-expanded={editing}
            aria-label={`Re-enter password for ${address}`}
          >
            Re-enter password
          </Button>
          {!blockedByActive && (
            <Button
              size="sm"
              disabled={locked}
              onClick={switchOn}
              aria-label={`Switch ${address} back on`}
            >
              {busy === "switch" && <Loader2 className="mr-1 h-3.5 w-3.5 animate-spin" aria-hidden />}
              {busy === "switch" ? "Testing login…" : "Switch back on"}
            </Button>
          )}
          <Button
            size="sm"
            variant="ghost"
            className="text-[rgb(var(--destructive))] hover:bg-[rgb(var(--destructive))]/10"
            disabled={locked}
            onClick={removeMailbox}
            aria-label={`Remove ${address}`}
          >
            <Trash2 className="h-3.5 w-3.5" aria-hidden />
          </Button>
        </div>
      </div>
      {blockedByActive && (
        <p className="text-xs text-muted-foreground">
          Another mailbox is already sending from this address, so this one cannot be switched
          on: two active entries for one mailbox would double its daily send limit.
        </p>
      )}
      {editing && (
        <LoginForm account={account} disabled={locked} onSave={saveLogin} />
      )}
      <NoteLine note={note} />
    </li>
  );
}

/** One daily limit for every sending mailbox. The requests run one after the
 *  other, so a failure can say how many were already changed. */
function DailyLimitForm({ accounts }: { accounts: SmtpAccount[] }) {
  const toast = useToast();
  const qc = useQueryClient();
  const [value, setValue] = useState("");
  const limit = Number(value);
  const valid = Number.isInteger(limit) && limit >= 1 && limit <= 50;

  const save = useMutation({
    mutationFn: async () => {
      let done = 0;
      for (const a of accounts.filter((x) => x.daily_limit !== limit)) {
        try {
          await patchSmtpAccount(a.id, { daily_limit: limit });
        } catch (e) {
          throw new Error(
            `Stopped at ${a.email_address}: ${(e as Error).message} ` +
            `${done} changed before it. Press Set limit to try again.`);
        }
        done += 1;
      }
    },
    onSuccess: () => {
      toast(`Every sending mailbox is limited to ${limit} emails a day`, "success");
      setValue("");
    },
    onError: (e) => toast((e as Error).message, "error"),
    onSettled: () => qc.invalidateQueries({ queryKey: ["smtp-accounts"] }),
  });

  return (
    <form
      className="flex flex-wrap items-end gap-2 rounded border border-border p-3"
      onSubmit={(e) => {
        e.preventDefault();
        if (valid && !save.isPending) save.mutate();
      }}
    >
      <div>
        <Label htmlFor="all-daily-limit">Emails a day, each sending mailbox</Label>
        <Input
          id="all-daily-limit"
          type="number"
          min={1}
          max={50}
          className="w-28"
          value={value}
          aria-describedby="all-daily-limit-help"
          onChange={(e) => setValue(e.target.value)}
        />
      </div>
      <Button type="submit" size="sm" disabled={!valid || save.isPending}>
        {save.isPending ? "Saving…" : "Set limit"}
      </Button>
      <p id="all-daily-limit-help" className="w-full text-xs text-muted-foreground">
        From 1 to 50. New mailboxes warm up at 10, then 15, then 20 a day, and the lower number
        always wins.
      </p>
    </form>
  );
}

export function SmtpAccountsCard() {
  const [adding, setAdding] = useState(false);
  const { data: accounts, isLoading, error } = useQuery({
    queryKey: ["smtp-accounts"],
    queryFn: () => listSmtpAccounts({ includeInactive: true }),
  });

  const { active, inactive } = groupMailboxes(accounts ?? []);
  // The server's limit counts ACTIVE mailboxes only (custom_smtp_service.add_account).
  const count = active.length;
  const total = count + inactive.length;
  const totalSendsPerDay = active.reduce((sum, a) => sum + a.daily_limit, 0);

  return (
    <Card>
      <CardHeader className="flex flex-row items-start justify-between gap-3">
        <div>
          <CardTitle className="text-sm">Custom email accounts</CardTitle>
          <p className="text-xs text-muted-foreground">
            Connect up to {MAX} SMTP accounts. Vectorae round-robins sends across them automatically.
            {total > 0 && (
              <span className="ml-1 font-medium text-foreground">
                {count}/{MAX} sending · {totalSendsPerDay} sends/day capacity
                {inactive.length > 0 && ` · ${inactive.length} not sending`}
              </span>
            )}
          </p>
        </div>
        {count < MAX && !adding && (
          <Button size="sm" onClick={() => setAdding(true)}>
            <Plus className="mr-1.5 h-3.5 w-3.5" />
            Add account
          </Button>
        )}
      </CardHeader>
      <CardContent className="space-y-3">
        {adding && <AddAccountForm onDone={() => setAdding(false)} />}
        <AsyncState
          isLoading={isLoading}
          error={error}
          empty={!adding && total === 0}
          emptyLabel="No email accounts connected. Add one to start sending."
        >
          {count === 0 && inactive.length > 0 && (
            <p
              role="alert"
              className="rounded border border-[rgb(var(--warning))]/40 p-3 text-sm font-medium"
            >
              {NONE_ACTIVE}
            </p>
          )}
          {count > 0 && <DailyLimitForm accounts={active} />}
          <div className="space-y-2">
            {active.map((a) => <AccountRow key={a.id} account={a} />)}
          </div>
          {inactive.length > 0 && (
            <section aria-labelledby="smtp-not-sending" className="space-y-2 pt-2">
              <h3 id="smtp-not-sending" className="text-sm font-medium">
                Not sending ({inactive.length})
              </h3>
              <p className="text-xs text-muted-foreground">{OFF_EXPLANATION}</p>
              <ul className="space-y-2">
                {inactive.map((row) => <InactiveRow key={row.account.id} row={row} />)}
              </ul>
            </section>
          )}
        </AsyncState>
        {count >= MAX && !adding && (
          <p className="text-xs text-muted-foreground">
            Maximum {MAX} accounts reached. Remove one to add another.
          </p>
        )}
      </CardContent>
    </Card>
  );
}
