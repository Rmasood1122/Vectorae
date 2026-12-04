/** Team > Members: inviting someone and changing a role ask for a current
 *  2-step verification code when the server says the account needs one
 *  (docs/features/two-step-verification.md, security review M4).
 *
 *  What matters here:
 *    * an account WITHOUT 2-step verification sees nothing new: the first
 *      request goes out with no code and succeeds;
 *    * when the server answers `two_step_required`, its own sentence is shown,
 *      the code fields appear, and the SAME action is sent again with the code;
 *    * a wrong code shows the server's sentence and sends nothing else;
 *    * the code is never written to localStorage or sessionStorage.
 */
import { beforeEach, describe, expect, it, vi } from "vitest";
import React from "react";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";

vi.mock("next/navigation", () => ({
  useSearchParams: () => new URLSearchParams(""),
  useRouter: () => ({ push: vi.fn(), replace: vi.fn() }),
}));

const toast = vi.hoisted(() => vi.fn());
vi.mock("@/components/ui/toast", () => ({ useToast: () => toast }));
vi.mock("@/components/campaigns/SequenceReviewPanel", () => ({
  SequenceReviewPanel: () => null,
}));

vi.mock("@/lib/api/workspaces", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/lib/api/workspaces")>();
  return {
    ...actual,
    getCurrentWorkspace: vi.fn(),
    listMembers: vi.fn(),
    listInvitations: vi.fn(),
    listApprovals: vi.fn(),
    invite: vi.fn(),
    changeRole: vi.fn(),
  };
});
vi.mock("@/lib/api/twoStep", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/lib/api/twoStep")>();
  return { ...actual, getTwoStepStatus: vi.fn(), sendActionCode: vi.fn() };
});

import { ApiError } from "@/lib/api/client";
import * as twoStep from "@/lib/api/twoStep";
import * as workspaces from "@/lib/api/workspaces";
import TeamPage from "@/app/(app)/team/page";

const api = vi.mocked(workspaces);
const REQUIRED = "Enter a current 2-step verification code to do this.";
const WRONG = "That code is not right. Check it and try again.";
const CODE = "246810";

function method(enabled: boolean) {
  return { enabled, enabled_at: null, available: true, unavailable_reason: null, destination: null };
}

function wrap() {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  return render(<QueryClientProvider client={client}><TeamPage /></QueryClientProvider>);
}

function storedText(): string {
  const dump = (store: Storage) =>
    Array.from({ length: store.length }, (_, i) => `${store.key(i)}=${store.getItem(store.key(i) ?? "")}`)
      .join("\n");
  return `${dump(localStorage)}\n${dump(sessionStorage)}`;
}

beforeEach(() => {
  vi.clearAllMocks();
  localStorage.clear();
  sessionStorage.clear();
  api.getCurrentWorkspace.mockResolvedValue({
    id: "ws-1", name: "Acme", slug: "acme", role: "owner", is_personal: true,
    approval_required: false, branding: {},
  } as unknown as Awaited<ReturnType<typeof workspaces.getCurrentWorkspace>>);
  api.listMembers.mockResolvedValue([
    { user_id: "u-owner", email: "owner@example.com", role: "owner" },
    { user_id: "u-sdr", email: "sdr@example.com", role: "sdr" },
  ] as unknown as Awaited<ReturnType<typeof workspaces.listMembers>>);
  api.listInvitations.mockResolvedValue([]);
  api.listApprovals.mockResolvedValue([] as unknown as Awaited<ReturnType<typeof workspaces.listApprovals>>);
  vi.mocked(twoStep.getTwoStepStatus).mockResolvedValue({
    enabled: true, preferred: "totp", recovery_codes_remaining: 9, locked_until: null,
    code_ttl_seconds: 600, resend_cooldown_seconds: 60,
    methods: { totp: method(true), email: method(false), sms: method(false) },
  });
});

const INVITED = { id: "inv-1", email: "new@example.com", role: "sdr", expires_at: "2026-12-10T00:00:00Z",
                  expired: false, link: "https://app.example.com/invite?token=t" };

describe("inviting a member", () => {
  it("is unchanged for an account without 2-step verification", async () => {
    const user = userEvent.setup();
    api.invite.mockResolvedValue(INVITED as unknown as Awaited<ReturnType<typeof workspaces.invite>>);
    wrap();
    await user.type(await screen.findByLabelText("Email"), "new@example.com");
    await user.click(screen.getByRole("button", { name: "Send invite" }));
    await waitFor(() => expect(api.invite).toHaveBeenCalledWith("new@example.com", "sdr", undefined));
    expect(screen.queryByRole("group", { name: "2-step verification" })).not.toBeInTheDocument();
    expect(twoStep.getTwoStepStatus).not.toHaveBeenCalled();
  });

  it("asks for a code when the server needs one, shows its sentence, and sends it", async () => {
    const user = userEvent.setup();
    api.invite
      .mockRejectedValueOnce(new ApiError(403, REQUIRED, "two_step_required"))
      .mockRejectedValueOnce(new ApiError(400, WRONG, "two_step_code_invalid"))
      .mockResolvedValueOnce(INVITED as unknown as Awaited<ReturnType<typeof workspaces.invite>>);
    wrap();
    await user.type(await screen.findByLabelText("Email"), "new@example.com");
    const send = screen.getByRole("button", { name: "Send invite" });
    await user.click(send);

    const group = await screen.findByRole("group", { name: "2-step verification" });
    expect(screen.getByRole("alert")).toHaveTextContent(REQUIRED);
    expect(send).toBeDisabled();                       // nothing goes out without a code
    const code = await within(group).findByLabelText(/6-digit code from your authenticator app/i);
    expect(code).toHaveAttribute("autocomplete", "one-time-code");

    await user.type(code, "000000");
    await user.click(send);
    await waitFor(() => expect(api.invite).toHaveBeenLastCalledWith(
      "new@example.com", "sdr", { method: "totp", code: "000000" }));
    await waitFor(() => expect(screen.getByRole("alert")).toHaveTextContent(WRONG));
    // The wrong code is cleared, not left in the field to be sent again.
    expect(within(group).getByLabelText(/6-digit code from your authenticator app/i)).toHaveValue("");

    await user.type(within(group).getByLabelText(/6-digit code from your authenticator app/i), CODE);
    await user.click(send);
    await waitFor(() => expect(api.invite).toHaveBeenLastCalledWith(
      "new@example.com", "sdr", { method: "totp", code: CODE }));
    await waitFor(() => expect(
      screen.queryByRole("group", { name: "2-step verification" })).not.toBeInTheDocument());
    expect(toast).toHaveBeenCalledWith("Invitation sent to new@example.com", "success");
    expect(storedText()).not.toContain(CODE);
  });
});

describe("changing a member's role", () => {
  it("asks for a code when the server needs one and repeats the same change with it", async () => {
    const user = userEvent.setup();
    api.changeRole
      .mockRejectedValueOnce(new ApiError(403, REQUIRED, "two_step_required"))
      .mockResolvedValueOnce([
        { user_id: "u-owner", email: "owner@example.com", role: "owner" },
        { user_id: "u-sdr", email: "sdr@example.com", role: "manager" },
      ] as unknown as Awaited<ReturnType<typeof workspaces.changeRole>>);
    wrap();
    await user.selectOptions(await screen.findByLabelText("Role for sdr@example.com"), "manager");
    await waitFor(() => expect(api.changeRole).toHaveBeenCalledWith("u-sdr", "manager", undefined));

    const form = await screen.findByRole("form", { name: "Confirm the role change" });
    expect(within(form).getByRole("alert")).toHaveTextContent(REQUIRED);
    expect(form).toHaveTextContent(/Change sdr@example\.com to/);
    const confirm = within(form).getByRole("button", { name: "Confirm role change" });
    expect(confirm).toBeDisabled();
    await user.type(
      await within(form).findByLabelText(/6-digit code from your authenticator app/i), CODE);
    await user.click(confirm);
    await waitFor(() => expect(api.changeRole).toHaveBeenLastCalledWith(
      "u-sdr", "manager", { method: "totp", code: CODE }));
    await waitFor(() => expect(
      screen.queryByRole("form", { name: "Confirm the role change" })).not.toBeInTheDocument());
    expect(storedText()).not.toContain(CODE);
  });
});
