"use client";

import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { CheckCircle2, Loader2, Mail, Plus, Trash2, XCircle, Zap } from "lucide-react";
import {
  createSmtpAccount,
  deleteSmtpAccount,
  listSmtpAccounts,
  patchSmtpAccount,
  testSmtpAccount,
  type CreateSmtpAccountPayload,
  type SmtpAccount,
} from "@/lib/api/smtpAccounts";
import { AsyncState } from "@/components/ui/skeleton";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Input, Label } from "@/components/ui/input";
import { useToast } from "@/components/ui/toast";

const MAX = 20;

const SMTP_PRESETS: Record<string, { host: string; port: number }> = {
  "Gmail (App Password)": { host: "smtp.gmail.com", port: 587 },
  "Outlook / Office 365": { host: "smtp.office365.com", port: 587 },
  "Yahoo Mail": { host: "smtp.mail.yahoo.com", port: 587 },
  "Zoho Mail": { host: "smtp.zoho.com", port: 587 },
  "Custom": { host: "", port: 587 },
};

const BLANK: CreateSmtpAccountPayload = {
  email_address: "",
  display_name: "",
  smtp_host: "smtp.gmail.com",
  smtp_port: 587,
  smtp_username: "",
  smtp_password: "",
  use_tls: true,
  daily_limit: 25,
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
    if (p) setForm((f) => ({ ...f, smtp_host: p.host, smtp_port: p.port }));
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
    create.mutate(form);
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
              field("email_address", e.target.value);
              if (!form.smtp_username) field("smtp_username", e.target.value);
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
          <Label htmlFor="smtp_username">SMTP username *</Label>
          <Input
            id="smtp_username"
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
          <Label htmlFor="daily_limit">Sends per day (max 25)</Label>
          <Input
            id="daily_limit"
            type="number"
            min={1}
            max={25}
            value={form.daily_limit}
            onChange={(e) => field("daily_limit", Math.min(25, parseInt(e.target.value, 10) || 25))}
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

function AccountRow({ account }: { account: SmtpAccount }) {
  const toast = useToast();
  const qc = useQueryClient();
  const [testing, setTesting] = useState(false);

  const remove = useMutation({
    mutationFn: () => deleteSmtpAccount(account.id),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["smtp-accounts"] });
      toast("Account removed", "success");
    },
    onError: (e) => toast((e as Error).message, "error"),
  });

  const toggleActive = useMutation({
    mutationFn: () => patchSmtpAccount(account.id, { is_active: !account.is_active }),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["smtp-accounts"] }),
    onError: (e) => toast((e as Error).message, "error"),
  });

  async function test() {
    setTesting(true);
    try {
      const r = await testSmtpAccount(account.id);
      toast(r.ok ? "Connection OK ✓" : (r.detail ?? "Connection failed"), r.ok ? "success" : "error");
    } catch (e) {
      toast((e as Error).message, "error");
    } finally {
      setTesting(false);
    }
  }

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
          </p>
        </div>
      </div>
      <div className="flex items-center gap-2 shrink-0">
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
          onClick={() => { if (confirm(`Remove ${account.email_address}?`)) remove.mutate(); }}
          disabled={remove.isPending}
          aria-label={`Remove ${account.email_address}`}
        >
          <Trash2 className="h-3.5 w-3.5" />
        </Button>
      </div>
    </div>
  );
}

export function SmtpAccountsCard() {
  const [adding, setAdding] = useState(false);
  const { data: accounts, isLoading, error } = useQuery({
    queryKey: ["smtp-accounts"],
    queryFn: listSmtpAccounts,
  });

  const count = accounts?.length ?? 0;
  const totalSendsPerDay = accounts?.reduce((sum, a) => sum + (a.is_active ? a.daily_limit : 0), 0) ?? 0;

  return (
    <Card>
      <CardHeader className="flex flex-row items-start justify-between gap-3">
        <div>
          <CardTitle className="text-sm">Custom email accounts</CardTitle>
          <p className="text-xs text-muted-foreground">
            Connect up to {MAX} SMTP accounts. Vectorae round-robins sends across them automatically.
            {count > 0 && (
              <span className="ml-1 font-medium text-foreground">
                {count}/{MAX} connected · {totalSendsPerDay} sends/day capacity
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
          empty={!adding && count === 0}
          emptyLabel="No email accounts connected. Add one to start sending."
        >
          <div className="space-y-2">
            {accounts?.map((a) => <AccountRow key={a.id} account={a} />)}
          </div>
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
