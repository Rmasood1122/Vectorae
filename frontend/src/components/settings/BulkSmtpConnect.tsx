"use client";

import { useState } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { CheckCircle2, XCircle, Loader2, Zap } from "lucide-react";
import { createSmtpAccount } from "@/lib/api/smtpAccounts";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Label } from "@/components/ui/input";

const PROVIDERS = {
  "Zoho Mail": { host: "smtp.zoho.com", port: 587 },
  "Gmail": { host: "smtp.gmail.com", port: 587 },
  "Outlook": { host: "smtp.office365.com", port: 587 },
  "Yahoo": { host: "smtp.mail.yahoo.com", port: 587 },
};

type RowStatus = "pending" | "connecting" | "ok" | "error";

interface Row {
  email: string;
  password: string;
  status: RowStatus;
  error?: string;
}

function parseInput(raw: string): { email: string; password: string }[] {
  return raw
    .split("\n")
    .map((line) => line.trim())
    .filter(Boolean)
    .map((line) => {
      // support: email,password OR email:password OR email password OR email|password
      const sep = line.includes(",") ? ","
        : line.includes("|") ? "|"
        : line.includes(":") && !line.startsWith("http") ? ":"
        : " ";
      const idx = line.indexOf(sep);
      if (idx === -1) return { email: line, password: "" };
      return {
        email: line.slice(0, idx).trim(),
        password: line.slice(idx + 1).trim(),
      };
    })
    .filter((r) => r.email.includes("@"));
}

export function BulkSmtpConnect() {
  const qc = useQueryClient();
  const [provider, setProvider] = useState("Zoho Mail");
  const [raw, setRaw] = useState("");
  const [rows, setRows] = useState<Row[]>([]);
  const [running, setRunning] = useState(false);
  const [done, setDone] = useState(false);

  const { host, port } = PROVIDERS[provider as keyof typeof PROVIDERS];

  function preview() {
    const parsed = parseInput(raw);
    setRows(parsed.map((r) => ({ ...r, status: "pending" })));
    setDone(false);
  }

  async function connectAll() {
    if (rows.length === 0) return;
    setRunning(true);
    setDone(false);

    for (let i = 0; i < rows.length; i++) {
      setRows((prev) =>
        prev.map((r, idx) => idx === i ? { ...r, status: "connecting" } : r)
      );
      try {
        await createSmtpAccount({
          email_address: rows[i].email,
          smtp_host: host,
          smtp_port: port,
          smtp_username: rows[i].email,
          smtp_password: rows[i].password,
          use_tls: true,
          daily_limit: 25,
        });
        setRows((prev) =>
          prev.map((r, idx) => idx === i ? { ...r, status: "ok" } : r)
        );
      } catch (e) {
        setRows((prev) =>
          prev.map((r, idx) =>
            idx === i ? { ...r, status: "error", error: (e as Error).message } : r
          )
        );
      }
      // small delay to avoid hammering the API
      await new Promise((res) => setTimeout(res, 300));
    }

    qc.invalidateQueries({ queryKey: ["smtp-accounts"] });
    setRunning(false);
    setDone(true);
  }

  const ok = rows.filter((r) => r.status === "ok").length;
  const errors = rows.filter((r) => r.status === "error").length;

  return (
    <Card>
      <CardHeader>
        <CardTitle className="text-sm">Bulk connect email accounts</CardTitle>
        <p className="text-xs text-muted-foreground">
          Paste all your emails and passwords below — one per line. Connects all of them in one click.
        </p>
      </CardHeader>
      <CardContent className="space-y-4">

        {/* Provider selector */}
        <div className="space-y-1">
          <Label>Email provider</Label>
          <div className="flex flex-wrap gap-2">
            {Object.keys(PROVIDERS).map((name) => (
              <button
                key={name}
                type="button"
                onClick={() => setProvider(name)}
                className={`rounded border px-2.5 py-1 text-xs transition-colors ${
                  provider === name
                    ? "border-primary bg-primary text-primary-foreground"
                    : "border-border bg-card hover:bg-muted"
                }`}
              >
                {name}
              </button>
            ))}
          </div>
          <p className="text-xs text-muted-foreground">
            Host: <span className="font-mono">{host}</span> · Port: {port} · TLS: on · 25 sends/day each
          </p>
        </div>

        {/* Paste area */}
        <div className="space-y-1">
          <Label>Emails and passwords</Label>
          <p className="text-xs text-muted-foreground mb-1">
            One per line — format: <span className="font-mono">email,password</span>
          </p>
          <textarea
            className="w-full rounded border border-border bg-muted/20 p-3 font-mono text-xs focus:outline-none focus:ring-1 focus:ring-primary resize-none"
            rows={10}
            placeholder={`rehan@leadvalets.space,LeadValets123!\nmichael@leadvalets.space,LeadValets123!\nsarah@leadvalets.space,LeadValets123!`}
            value={raw}
            onChange={(e) => { setRaw(e.target.value); setRows([]); setDone(false); }}
            disabled={running}
          />
        </div>

        {/* Action buttons */}
        <div className="flex gap-2">
          <Button
            type="button"
            variant="outline"
            size="sm"
            onClick={preview}
            disabled={!raw.trim() || running}
          >
            Preview ({parseInput(raw).length} accounts)
          </Button>
          {rows.length > 0 && !done && (
            <Button
              type="button"
              size="sm"
              onClick={connectAll}
              disabled={running}
            >
              {running
                ? <><Loader2 className="mr-1.5 h-3.5 w-3.5 animate-spin" />Connecting…</>
                : <><Zap className="mr-1.5 h-3.5 w-3.5" />Connect all {rows.length} accounts</>
              }
            </Button>
          )}
        </div>

        {/* Progress list */}
        {rows.length > 0 && (
          <div className="rounded border border-border divide-y divide-border max-h-72 overflow-y-auto">
            {rows.map((row, i) => (
              <div key={i} className="flex items-center justify-between gap-3 px-3 py-2">
                <span className="font-mono text-xs truncate">{row.email}</span>
                <span className="shrink-0">
                  {row.status === "pending" && (
                    <span className="text-xs text-muted-foreground">waiting</span>
                  )}
                  {row.status === "connecting" && (
                    <Loader2 className="h-3.5 w-3.5 animate-spin text-primary" />
                  )}
                  {row.status === "ok" && (
                    <CheckCircle2 className="h-3.5 w-3.5 text-[rgb(var(--success))]" />
                  )}
                  {row.status === "error" && (
                    <span className="flex items-center gap-1 text-xs text-[rgb(var(--destructive))]">
                      <XCircle className="h-3.5 w-3.5" />
                      {row.error?.includes("maximum") ? "cap reached" : "failed"}
                    </span>
                  )}
                </span>
              </div>
            ))}
          </div>
        )}

        {/* Summary */}
        {done && (
          <div className={`rounded p-3 text-sm font-medium ${
            errors === 0
              ? "bg-[rgb(var(--success))]/10 text-[rgb(var(--success))]"
              : "bg-[rgb(var(--warning))]/10 text-[rgb(var(--warning))]"
          }`}>
            {ok} connected successfully{errors > 0 ? `, ${errors} failed` : ""}
            {errors > 0 && " — check passwords for failed ones and try again"}
          </div>
        )}
      </CardContent>
    </Card>
  );
}
