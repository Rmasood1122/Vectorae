"use client";

/** Write, preview and send "what changed in Vectorae" to every user and
 *  administrator (docs/features/product-updates.md). */
import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { productUpdatesApi, type ProductUpdate } from "@/lib/api/productUpdates";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import { ConfirmDialog } from "@/components/ui/dialog";
import { Input, Label, Textarea } from "@/components/ui/input";

const EMPTY = {
  title: "", changed_on: "", what_changed: "", affects: "", better: "", weaker: "",
  vs_competitors: "", competitor_source_url: "",
};
type Field = keyof typeof EMPTY;

const SECTIONS: [Field, string, string][] = [
  ["what_changed", "What changed", "One point per line."],
  ["affects", "What it affects", "Pages, campaigns or settings a customer will notice."],
  ["better", "Better than the last version", "Name the agent or feature and what improved."],
  ["weaker", "Weaker than the last version", "Required. Write “Nothing we know of” if that is true."],
  ["vs_competitors", "Better than competitors (optional)",
    "Only what you can prove. The email shows the source below."],
];

export default function AdminProductUpdatesPage() {
  const qc = useQueryClient();
  const refresh = () => qc.invalidateQueries({ queryKey: ["admin", "product-updates"] });
  const { data, isLoading, error } = useQuery({
    queryKey: ["admin", "product-updates"], queryFn: productUpdatesApi.list,
  });
  const [form, setForm] = useState(EMPTY);
  const [sending, setSending] = useState<ProductUpdate | null>(null);
  const create = useMutation({
    mutationFn: () => productUpdatesApi.create({
      ...form,
      vs_competitors: form.vs_competitors.trim() || null,
      competitor_source_url: form.competitor_source_url.trim() || null,
    }),
    onSuccess: () => { setForm(EMPTY); refresh(); },
  });
  const publish = useMutation({
    mutationFn: productUpdatesApi.publish,
    onSettled: () => { setSending(null); refresh(); },
  });
  const remove = useMutation({ mutationFn: productUpdatesApi.remove, onSettled: refresh });
  const failure = create.error ?? publish.error ?? remove.error ?? error;
  const set = (field: Field, value: string) => setForm((f) => ({ ...f, [field]: value }));
  const missing = !form.title.trim() || !form.changed_on
    || SECTIONS.slice(0, 4).some(([f]) => !form[f].trim())
    || (Boolean(form.vs_competitors.trim()) && !form.competitor_source_url.trim());

  return (
    <div className="max-w-3xl space-y-6">
      <div>
        <h1 className="text-2xl font-bold">Product updates</h1>
        <p className="text-sm text-muted-foreground">
          Tell every user and administrator what changed. Save a draft, read the preview, then send.
        </p>
      </div>

      <Card><CardContent className="space-y-4 pt-gutter">
        <div className="grid gap-4 sm:grid-cols-[1fr_auto]">
          <div className="space-y-1">
            <Label htmlFor="pu-title">Title</Label>
            <Input id="pu-title" maxLength={150} value={form.title}
                   onChange={(e) => set("title", e.target.value)} />
          </div>
          <div className="space-y-1">
            <Label htmlFor="pu-date">Changed on</Label>
            <Input id="pu-date" type="date" value={form.changed_on}
                   onChange={(e) => set("changed_on", e.target.value)} />
          </div>
        </div>
        {SECTIONS.map(([field, label, hint]) => (
          <div key={field} className="space-y-1">
            <Label htmlFor={`pu-${field}`}>{label}</Label>
            <Textarea id={`pu-${field}`} maxLength={4000} value={form[field]}
                      aria-describedby={`pu-${field}-hint`}
                      onChange={(e) => set(field, e.target.value)} />
            <p id={`pu-${field}-hint`} className="text-xs text-muted-foreground">{hint}</p>
          </div>
        ))}
        <div className="space-y-1">
          <Label htmlFor="pu-source">Page that proves the comparison</Label>
          <Input id="pu-source" type="url" placeholder="https://" value={form.competitor_source_url}
                 onChange={(e) => set("competitor_source_url", e.target.value)} />
        </div>
        <Button onClick={() => create.mutate()} disabled={missing || create.isPending}>
          Save draft
        </Button>
        {failure && (
          <p role="alert" className="text-sm text-[rgb(var(--destructive))]">
            {failure instanceof Error ? failure.message : "That did not work."}
          </p>
        )}
      </CardContent></Card>

      {isLoading && <p className="text-muted-foreground">Loading…</p>}
      {data?.updates.length === 0 && <p className="text-sm">No updates yet.</p>}
      {data?.updates.map((item) => (
        <Card key={item.id}><CardContent className="space-y-3 pt-gutter text-sm">
          <h2 className="font-semibold">{item.title}</h2>
          <p className="text-muted-foreground">
            {item.published_at
              ? `Sent to ${item.sent} so far, starting ${new Date(item.published_at).toLocaleString()}`
              : "Draft"}
          </p>
          <details>
            <summary className="cursor-pointer">Preview the email</summary>
            <pre className="mt-2 whitespace-pre-wrap rounded bg-muted p-3 text-xs">{item.preview}</pre>
          </details>
          {!item.published_at && (
            <div className="flex gap-2">
              <Button size="sm" onClick={() => setSending(item)}>Send to everyone</Button>
              <Button size="sm" variant="outline" disabled={remove.isPending}
                      onClick={() => remove.mutate(item.id)}>Delete draft</Button>
            </div>
          )}
        </CardContent></Card>
      ))}
      {sending && (
        <ConfirmDialog open title={`Send to ${data?.audience ?? 0} people?`}
                       body={`“${sending.title}” is emailed to every user and administrator. It cannot be called back.`}
                       confirmLabel="Send to everyone"
                       onConfirm={() => publish.mutate(sending.id)}
                       onClose={() => setSending(null)} />
      )}
    </div>
  );
}
