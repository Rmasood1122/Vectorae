"use client";

/** Feature Group 8: which workspace the app is acting in.
 *
 *  Switching reloads the page: every cached query belongs to the previous
 *  workspace's data, and a reload is the one way to be sure none of it
 *  survives into the next. For the same reason it is locked while a Run
 *  Pipeline loop is in progress in this tab (lib/pipelineRunGuard.ts). */

import { useId } from "react";
import { useQuery } from "@tanstack/react-query";
import { listMemberships } from "@/lib/api/workspaces";
import {
  PIPELINE_RUN_IN_PROGRESS_TEXT,
  useLeaveWarningWhileRunning,
  usePipelineRunInProgress,
} from "@/lib/pipelineRunGuard";
import { ROLE_LABELS, getActiveWorkspace, setActiveWorkspace } from "@/lib/workspace";

export function WorkspaceSwitcher() {
  const noteId = useId();
  const { data } = useQuery({ queryKey: ["memberships"], queryFn: listMemberships });
  // A Run Pipeline loop lives in this page's memory. The reload below would
  // abandon it part-way (some strategies run, the rest silently not), so the
  // switcher is locked until it ends -- and, since the shell is on every app
  // page, this is also where closing or reloading the tab is warned about.
  const running = usePipelineRunInProgress();
  useLeaveWarningWhileRunning(running);
  if (!data || data.length < 2) return null;

  const personal = data.find((w) => w.is_personal);
  const active = getActiveWorkspace() ?? personal?.id ?? "";
  const current = data.find((w) => w.id === active) ?? personal;

  return (
    <div className="flex items-center gap-2">
      {running && (
        <p id={noteId} role="status" className="max-w-[16rem] text-xs text-warning">
          {PIPELINE_RUN_IN_PROGRESS_TEXT}
        </p>
      )}
      <label className="flex items-center gap-2 text-xs text-muted-foreground">
        <span className="hidden sm:inline">Workspace</span>
        <select
          aria-label="Workspace"
          aria-describedby={running ? noteId : undefined}
          className="max-w-[12rem] rounded border border-border bg-card px-2 py-1 text-sm text-foreground disabled:cursor-not-allowed disabled:opacity-60"
          value={current?.id ?? ""}
          disabled={running}
          onChange={(e) => {
            // `disabled` already stops this; checked again because the reload
            // is what loses the run.
            if (running) return;
            const next = data.find((w) => w.id === e.target.value);
            setActiveWorkspace(next && !next.is_personal ? next.id : null);
            window.location.reload();
          }}
        >
          {data.map((w) => (
            <option key={w.id} value={w.id}>
              {w.brand_name ?? w.name} · {ROLE_LABELS[w.role]}
            </option>
          ))}
        </select>
      </label>
    </div>
  );
}
