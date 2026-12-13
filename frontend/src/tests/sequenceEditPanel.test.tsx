/** sequence-editing (docs/features/sequence-editing.md): owner/manager, or a
 *  member an owner or manager has granted `can_manage_sequences`, may
 *  rename a sequence, change its booking link, or edit a step's brief and
 *  delay. `useCanManageSequences` fails OPEN while the workspace role
 *  hasn't loaded yet -- the server is the real gate. */
import { beforeEach, describe, expect, it, vi } from "vitest";
import React from "react";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";

vi.mock("@/components/ui/toast", () => ({ useToast: () => vi.fn() }));
vi.mock("@/lib/api/workspaces", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/lib/api/workspaces")>();
  return { ...actual, getCurrentWorkspace: vi.fn() };
});
vi.mock("@/lib/api/outreach", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/lib/api/outreach")>();
  return { ...actual, updateSequenceDetails: vi.fn(), updateStepContent: vi.fn() };
});

import { getCurrentWorkspace } from "@/lib/api/workspaces";
import { updateSequenceDetails, updateStepContent } from "@/lib/api/outreach";
import type { SequenceOut, SequenceStepOut } from "@/lib/api/types";
import { SequenceNameEdit, StepContentEdit } from "@/components/campaigns/SequenceEditPanel";

const mockedWorkspace = vi.mocked(getCurrentWorkspace);
const mockedUpdateSequence = vi.mocked(updateSequenceDetails);
const mockedUpdateStep = vi.mocked(updateStepContent);

function workspace(role: "owner" | "manager" | "sdr" | "viewer", canManage = false) {
  return {
    id: "ws", name: "WS", slug: "ws", role, can_manage_sequences: canManage,
    is_personal: false, approval_required: false, branding: {},
  } as never;
}

const SEQUENCE: SequenceOut = {
  id: "seq-1", strategy_id: "strat-1", name: "Outreach", channel: "email",
  status: "active", booking_url: null,
  steps: [{ step_no: 1, template: "Brief 1", variant: "A", delay_days: 0 }],
} as never;

const STEP: SequenceStepOut = { step_no: 2, template: "Brief 2", variant: "A", delay_days: 3 };

function wrap(ui: React.ReactElement) {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  return render(<QueryClientProvider client={client}>{ui}</QueryClientProvider>);
}

beforeEach(() => {
  vi.clearAllMocks();
  mockedUpdateSequence.mockResolvedValue(SEQUENCE);
  mockedUpdateStep.mockResolvedValue(STEP);
});

describe("SequenceNameEdit", () => {
  it("shows the Edit control for an owner", async () => {
    mockedWorkspace.mockResolvedValue(workspace("owner"));
    wrap(<SequenceNameEdit sequence={SEQUENCE} />);
    expect(await screen.findByRole("button", { name: /edit outreach/i })).toBeInTheDocument();
  });

  it("shows nothing for an ungranted sdr", async () => {
    mockedWorkspace.mockResolvedValue(workspace("sdr", false));
    wrap(<SequenceNameEdit sequence={SEQUENCE} />);
    await waitFor(() =>
      expect(screen.queryByRole("button", { name: /edit outreach/i })).not.toBeInTheDocument());
  });

  it("shows the control for a granted sdr", async () => {
    mockedWorkspace.mockResolvedValue(workspace("sdr", true));
    wrap(<SequenceNameEdit sequence={SEQUENCE} />);
    expect(await screen.findByRole("button", { name: /edit outreach/i })).toBeInTheDocument();
  });

  it("fails open while the workspace role is still loading", () => {
    mockedWorkspace.mockReturnValue(new Promise(() => {}));
    wrap(<SequenceNameEdit sequence={SEQUENCE} />);
    expect(screen.getByRole("button", { name: /edit outreach/i })).toBeInTheDocument();
  });

  it("saves the new name and booking link", async () => {
    mockedWorkspace.mockResolvedValue(workspace("owner"));
    const user = userEvent.setup();
    wrap(<SequenceNameEdit sequence={SEQUENCE} />);
    await user.click(await screen.findByRole("button", { name: /edit outreach/i }));
    const name = screen.getByLabelText(/sequence name/i);
    await user.clear(name);
    await user.type(name, "Renamed");
    await user.type(screen.getByLabelText(/meeting link/i), "https://cal.com/me/intro");
    await user.click(screen.getByRole("button", { name: /^save$/i }));
    await waitFor(() => expect(mockedUpdateSequence).toHaveBeenCalledWith("seq-1", {
      name: "Renamed", bookingUrl: "https://cal.com/me/intro",
    }));
  });
});

describe("StepContentEdit", () => {
  it("saves the edited brief and delay", async () => {
    mockedWorkspace.mockResolvedValue(workspace("manager"));
    const user = userEvent.setup();
    wrap(<StepContentEdit sequenceId="seq-1" step={STEP} />);
    await user.click(await screen.findByRole("button", { name: /edit step 2/i }));
    const brief = screen.getByLabelText(/messaging brief for step 2/i);
    await user.clear(brief);
    await user.type(brief, "Edited brief");
    await user.click(screen.getByRole("button", { name: /^save$/i }));
    await waitFor(() => expect(mockedUpdateStep).toHaveBeenCalledWith("seq-1", 2, {
      template: "Edited brief", delayDays: 3,
    }));
  });

  it("cancel restores the original brief without saving", async () => {
    mockedWorkspace.mockResolvedValue(workspace("owner"));
    const user = userEvent.setup();
    wrap(<StepContentEdit sequenceId="seq-1" step={STEP} />);
    await user.click(await screen.findByRole("button", { name: /edit step 2/i }));
    await user.type(screen.getByLabelText(/messaging brief for step 2/i), " more");
    await user.click(screen.getByRole("button", { name: /cancel/i }));
    expect(mockedUpdateStep).not.toHaveBeenCalled();
    expect(await screen.findByRole("button", { name: /edit step 2/i })).toBeInTheDocument();
  });
});
