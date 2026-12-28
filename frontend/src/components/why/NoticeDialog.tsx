"use client";

/** Write or change a delivery notice. A new one is always counted first: Save
 *  appears only for exactly what the count was made for. */

import { useEffect, useId, useRef, useState } from "react";
import { useMutation } from "@tanstack/react-query";

import { Button } from "@/components/ui/button";
import { Modal } from "@/components/ui/dialog";
import { Input, Label, Textarea } from "@/components/ui/input";
import { NativeSelect } from "@/components/ui/native-select";
import { useToast } from "@/components/ui/toast";
import {
  NOTICE_CAUSES, NOTICE_STATUSES, whyApi, type DeliveryNotice, type NoticeCause, type NoticeResult,
  type NoticeSelection, type NoticeText,
} from "@/lib/api/why";
import { Alert, TAP, count, errorText, rowName, useRefreshWhy, whenText } from "./parts";

export const NOTICE_EFFECT =
  "A notice changes this report only. It does not send anything again, and it does not change your "
  + "safety limits, your leads or who may be contacted.";

export function NoticeDialog({ target, onClose, onSaved }: {
  target: { selection: NoticeSelection; what: string } | { notice: DeliveryNotice };
  onClose: () => void;
  onSaved?: () => void;
}) {
  const id = useId();
  const toast = useToast();
  const refresh = useRefreshWhy();
  const editing = "notice" in target ? target.notice : null;
  const selection = "selection" in target ? target.selection : null;
  const [text, setText] = useState<NoticeText>(
    editing ? { title: editing.title, note: editing.note, cause: editing.cause }
      : { title: "", note: "", cause: "sender_blocked" });
  const [problem, setProblem] = useState<string | null>(null);
  const [counted, setCounted] = useState<{ text: string; result: NoticeResult } | null>(null);

  const clean: NoticeText = { ...text, title: text.title.trim(), note: text.note.trim() };
  const key = JSON.stringify(clean);
  const preview = counted?.text === key ? counted.result : null;

  // On a phone the answer appears below the fold, with Save under it.
  const answer = useRef<HTMLDivElement>(null);
  useEffect(() => { if (counted) answer.current?.scrollIntoView?.({ block: "start" }); }, [counted]);

  const finish = (message: string) => {
    toast(message, "success");
    onSaved?.();
    void refresh();
    onClose();
  };
  const check = useMutation({
    mutationFn: async () => ({ text: key, result: await whyApi.createNotice(clean, selection!, true) }),
    onSuccess: setCounted,
  });
  const save = useMutation({
    mutationFn: () => whyApi.createNotice(clean, selection!, false),
    onSuccess: (result) => {
      if (result.notice) return finish(result.message);
      // Somebody explained the same emails in the meantime: count again.
      setCounted(null);
      setProblem(result.message);
      return undefined;
    },
  });
  const change = useMutation({
    mutationFn: () => whyApi.updateNotice(editing!.id, clean),
    onSuccess: () => finish("Notice saved."),
  });
  const busy = check.isPending || save.isPending || change.isPending;
  const failed = check.error ?? save.error ?? change.error;

  const edit = (patch: Partial<NoticeText>) => {
    setProblem(null);
    check.reset();
    save.reset();
    change.reset();
    setText({ ...text, ...patch });
  };
  const submit = () => {
    const missing = !clean.title ? "Write a short title." : !clean.note ? "Write what happened." : null;
    setProblem(missing);
    if (missing) return;
    if (editing) change.mutate();
    else if (preview && preview.count > 0) save.mutate();
    else check.mutate();
  };

  return (
    <Modal open onClose={onClose} locked={busy} title={editing ? "Edit notice" : "Add a notice"}>
      <form className="space-y-4 text-sm" noValidate onSubmit={(e) => { e.preventDefault(); submit(); }}>
        {"what" in target && <p className="font-medium [overflow-wrap:anywhere]">For {target.what}</p>}
        <div className="space-y-1">
          <Label htmlFor={`${id}-title`}>Title</Label>
          <Input id={`${id}-title`} className="h-11" value={text.title} maxLength={120} disabled={busy}
                 placeholder="Microsoft blocked our mailbox" onChange={(e) => edit({ title: e.target.value })} />
        </div>
        <div className="space-y-1">
          <Label htmlFor={`${id}-cause`}>Cause</Label>
          <NativeSelect id={`${id}-cause`} className="h-11" value={text.cause} disabled={busy}
                        onChange={(e) => edit({ cause: e.target.value as NoticeCause })}>
            {Object.entries(NOTICE_CAUSES).map(([value, label]) => (
              <option key={value} value={value}>{label}</option>
            ))}
          </NativeSelect>
        </div>
        <div className="space-y-1">
          <Label htmlFor={`${id}-note`}>What happened</Label>
          <Textarea id={`${id}-note`} value={text.note} maxLength={2000} disabled={busy}
                    onChange={(e) => edit({ note: e.target.value })} />
        </div>
        <p>{NOTICE_EFFECT}</p>

        <div ref={answer} aria-live="polite">
          {preview && (
            <div className="space-y-2 rounded border border-border p-3">
              <p className="font-semibold">{preview.message}</p>
              {preview.sample.length > 0 && (
                <>
                  <p>
                    {preview.sample.length < preview.count
                      ? `The newest ${preview.sample.length} of them:` : "They are:"}
                  </p>
                  <ul aria-label="Sample of the emails" tabIndex={0}
                      className="max-h-52 space-y-2 overflow-y-auto [overflow-wrap:anywhere]">
                    {preview.sample.map((row) => (
                      <li key={row.message_id}>
                        <span className="font-medium">{rowName(row)}</span>
                        {row.email && row.name && `, ${row.email}`}
                        <span className="block text-muted-foreground">
                          {NOTICE_STATUSES[row.status]}, {whenText(row.when)}, from {row.mailbox.label}
                        </span>
                      </li>
                    ))}
                  </ul>
                </>
              )}
            </div>
          )}
        </div>
        {(problem || failed) && <Alert>{problem ?? errorText(failed)}</Alert>}

        <div className="flex flex-wrap justify-end gap-2">
          <Button type="button" variant="outline" className={TAP} disabled={busy} onClick={onClose}>Cancel</Button>
          <Button type="submit" className={TAP} disabled={busy || preview?.count === 0}>
            {busy ? "Working…" : editing ? "Save changes"
              : preview && preview.count > 0 ? `Save notice for ${count(preview.count, "email")}`
                : "Count the emails first"}
          </Button>
        </div>
      </form>
    </Modal>
  );
}
