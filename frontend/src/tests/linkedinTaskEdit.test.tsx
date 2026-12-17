/**
 * GAP-LI-13: a drafted LinkedIn task could not be corrected.
 *
 * `editTask` existed in `frontend/src/lib/api/linkedinTasks.ts` and
 * `git grep editTask -- frontend/src` matched that definition and nothing
 * else: no `.tsx` ever called it. So a task whose copy was wrong could only
 * be SKIPPED, and the panel offered no way to fix a word before approving —
 * GAP-UI-01's shape, a working route with no control in front of it.
 *
 * The backend rule this pins: editing withdraws an existing approval
 * (`linkedin_tasks.edit` resets status to `pending`), because what was
 * approved is no longer what will be sent.
 */
import { describe, expect, it, vi, beforeEach } from "vitest";
import React from "react";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";

vi.mock("@/lib/api/linkedinTasks", async (orig) => ({
  ...(await orig<typeof import("@/lib/api/linkedinTasks")>()),
  listTasks: vi.fn(),
  editTask: vi.fn(),
  approveTask: vi.fn(),
}));
import { editTask, listTasks } from "@/lib/api/linkedinTasks";
import { LinkedInTasksPanel } from "@/components/linkedin/LinkedInTasksPanel";

const task = {
  id: "t1", source: "network", kind: "message",
  connection_id: "c1", lead_id: null,
  profile_url: "https://www.linkedin.com/in/ana-lopez/",
  text: "Hi Ana, a quick idae for Acme.",
  status: "pending", approved_at: null, approval_expires_at: null,
  approval_expired: false, opened_at: null, completed_at: null,
  cancel_reason: null, created_at: "2026-12-17T09:00:00Z",
};

function mount() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={qc}><LinkedInTasksPanel /></QueryClientProvider>);
}

describe("editing a LinkedIn task before approving it", () => {
  beforeEach(() => {
    vi.mocked(listTasks).mockResolvedValue({
      tasks: [task], limits: { connection_note: 20, message: 50 },
      approval_hours: 24,
    } as never);
    vi.mocked(editTask).mockResolvedValue({ ...task } as never);
  });

  it("saves a corrected draft through editTask", async () => {
    const user = userEvent.setup();
    mount();
    await screen.findByText(/a quick idae for Acme/);

    await user.click(screen.getByRole("button", { name: /edit/i }));
    const box = await screen.findByRole("textbox");
    await user.clear(box);
    await user.type(box, "Hi Ana, a quick idea for Acme.");
    await user.click(screen.getByRole("button", { name: /save/i }));

    await waitFor(() => expect(editTask).toHaveBeenCalledWith(
      "t1", "Hi Ana, a quick idea for Acme."));
  });

  it("warns that saving withdraws an approval, on an approved task", async () => {
    vi.mocked(listTasks).mockResolvedValue({
      tasks: [{ ...task, status: "approved", approved_at: "2026-12-17T09:10:00Z" }],
      limits: { connection_note: 20, message: 50 }, approval_hours: 24,
    } as never);
    const user = userEvent.setup();
    mount();

    await user.click(await screen.findByRole("button", { name: /edit/i }));

    expect(await screen.findByText(/withdraw/i)).toBeTruthy();
  });

  it("does not call editTask when the text is unchanged", async () => {
    const user = userEvent.setup();
    mount();
    await user.click(await screen.findByRole("button", { name: /edit/i }));
    await screen.findByRole("textbox");

    await user.click(screen.getByRole("button", { name: /save/i }));

    expect(editTask).not.toHaveBeenCalled();
  });

  it("an opened task cannot be edited", async () => {
    vi.mocked(listTasks).mockResolvedValue({
      tasks: [{ ...task, status: "opened", opened_at: "2026-12-17T09:20:00Z" }],
      limits: { connection_note: 20, message: 50 }, approval_hours: 24,
    } as never);
    mount();
    await screen.findByText(/a quick idae for Acme/);

    expect(screen.queryByRole("button", { name: /edit/i })).toBeNull();
  });
});

describe("the panel does not vanish when the queue is empty", () => {
  it("says the queue is empty instead of rendering nothing", async () => {
    vi.mocked(listTasks).mockResolvedValue({
      tasks: [], limits: { connection_note: 20, message: 50 }, approval_hours: 24,
    } as never);
    mount();

    expect(await screen.findByText(/no linkedin tasks/i)).toBeTruthy();
  });
});
