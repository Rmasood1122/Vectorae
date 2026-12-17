"use client";

/** L0 queue: LinkedIn tasks YOU perform. Vectorae never sends on LinkedIn.
 *  Approve one task (valid 24 hours) -> Open profile on LinkedIn (copies the
 *  text, opens the plain profile link) -> send it yourself -> mark it. */
import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ApiError } from "@/lib/api/client";
import {
  approveTask, completeTask, editTask, listTasks, openTask, safeTaskProfileUrl,
  taskStatusLabel, type LinkedInTask, type TaskOutcome,
} from "@/lib/api/linkedinTasks";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";

const OPEN = "pending,approved,opened";

function TaskRow({ task, onChanged }: { task: LinkedInTask; onChanged: () => void }) {
  const [err, setErr] = useState<string | null>(null);
  const run = useMutation({
    mutationFn: (fn: () => Promise<unknown>) => fn(),
    onSuccess: () => { setErr(null); onChanged(); },
    onError: (e) => { setErr(e instanceof ApiError ? e.message : "That did not work."); onChanged(); },
  });
  const done = (o: TaskOutcome) => run.mutate(() => completeTask(task.id, o));

  // GAP-LI-13: editTask shipped with no caller, so a task whose copy was
  // wrong could only be SKIPPED. Editing is refused by the service once a
  // task has been opened, so the control is not offered then either.
  const [editing, setEditing] = useState(false);
  const [text, setText] = useState(task.text);
  const canEdit = task.status === "pending" || task.status === "approved";
  const save = () => {
    const next = text.trim();
    // Unchanged text is not a write: saving would withdraw an approval for
    // nothing (the service resets an approved task to pending).
    if (!next || next === task.text) { setEditing(false); return; }
    run.mutate(async () => { await editTask(task.id, next); setEditing(false); });
  };

  return (
    <li className="space-y-2 py-3">
      <div className="flex flex-wrap items-center gap-2 text-sm">
        <Badge>{task.kind === "connection_note" ? "Connection note" : "Message"}</Badge>
        <span>{taskStatusLabel(task)}</span>
      </div>
      {editing ? (
        <div className="space-y-2">
          <textarea
            aria-label="Task text"
            className="w-full rounded border p-2 text-sm"
            rows={4}
            value={text}
            onChange={(e) => setText(e.target.value)}
          />
          {task.status === "approved" && !task.approval_expired && (
            <p className="text-xs text-amber-700">
              Saving will withdraw this approval: what you approved is no longer
              what would be sent, so you will approve it again.
            </p>
          )}
          <div className="flex flex-wrap gap-2">
            <Button disabled={run.isPending} onClick={save}>Save</Button>
            <Button variant="outline" disabled={run.isPending}
                    onClick={() => { setText(task.text); setEditing(false); }}>
              Cancel
            </Button>
          </div>
        </div>
      ) : (
        <p className="whitespace-pre-wrap rounded border p-2 text-sm">{task.text}</p>
      )}
      <div className="flex flex-wrap gap-2">
        {canEdit && !editing && (
          <Button variant="outline" disabled={run.isPending}
                  onClick={() => { setText(task.text); setEditing(true); }}>
            Edit
          </Button>
        )}
        {(task.status === "pending" || (task.status === "approved" && task.approval_expired)) && (
          <Button disabled={run.isPending} onClick={() => run.mutate(() => approveTask(task.id))}>
            Approve this one
          </Button>
        )}
        {task.status === "approved" && !task.approval_expired && (
          <Button disabled={run.isPending}
                  onClick={() => run.mutate(async () => {
                    const opened = await openTask(task.id);
                    await navigator.clipboard?.writeText(opened.text).catch(() => undefined);
                    const link = safeTaskProfileUrl(opened.profile_url);
                    if (link) window.open(link, "_blank", "noopener,noreferrer");
                  })}>
            Open profile on LinkedIn
          </Button>
        )}
        {task.status === "opened" && (
          <>
            <Button disabled={run.isPending} onClick={() => done("done")}>I sent it</Button>
            <Button variant="outline" disabled={run.isPending} onClick={() => done("replied")}>
              They replied
            </Button>
          </>
        )}
        {(task.status === "pending" || task.status === "approved" || task.status === "opened") && (
          <Button variant="outline" disabled={run.isPending} onClick={() => done("skipped")}>
            Skip
          </Button>
        )}
      </div>
      {err && <p role="alert" className="text-xs text-red-600">{err}</p>}
    </li>
  );
}

export function LinkedInTasksPanel() {
  const qc = useQueryClient();
  const tasks = useQuery({ queryKey: ["linkedin-tasks"], queryFn: () => listTasks(OPEN) });
  const refresh = () => qc.invalidateQueries({ queryKey: ["linkedin-tasks"] });
  const list = tasks.data?.tasks ?? [];
  if (tasks.isLoading) return null;
  const limits = tasks.data?.limits;
  // GAP-LI-13: the panel used to return null on an empty queue, so nothing
  // told the user the queue existed or that they had cleared it.
  if (list.length === 0) {
    return (
      <Card>
        <CardHeader><CardTitle>Your LinkedIn tasks</CardTitle></CardHeader>
        <CardContent className="text-sm text-muted-foreground">
          No LinkedIn tasks waiting. Draft a message to a connection above and
          turn it into a task; you send it yourself on LinkedIn.
        </CardContent>
      </Card>
    );
  }

  return (
    <Card>
      <CardHeader><CardTitle>Your LinkedIn tasks</CardTitle></CardHeader>
      <CardContent className="space-y-2 text-sm">
        <p className="text-muted-foreground">
          Vectorae drafts; you send on LinkedIn. Approve each task yourself (an approval lasts{" "}
          {tasks.data?.approval_hours ?? 24} hours), open the profile, paste the text, send it,
          and mark it here. To protect your LinkedIn account, at most{" "}
          {limits?.connection_note ?? 20} connection notes and {limits?.message ?? 50} messages
          open per day, during business hours.
        </p>
        <ul className="divide-y">
          {list.map((t) => <TaskRow key={t.id} task={t} onChanged={refresh} />)}
        </ul>
      </CardContent>
    </Card>
  );
}
