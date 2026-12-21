/** "Approve & Verify" on the lead detail page: the control that moves a FLAGGED
 *  lead to VERIFIED through POST /strategies/{sid}/leads/{lid}/approve.
 *
 *  What matters:
 *    * the button exists only for a flagged lead;
 *    * a click opens a dialog that asks for a reason (the route refuses a blank one);
 *    * Approve stays disabled until the reason is non-blank, then sends one POST
 *      carrying it to the strategy-scoped route;
 *    * success refreshes the lead and says so; 403/404/409 each say what
 *      happened, in the server's own words when it gave one;
 *    * the button cannot be pressed twice while the request is in flight.
 */
import { describe, expect, it, vi, beforeAll, beforeEach } from "vitest";
import React from "react";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";

const toast = vi.fn();
vi.mock("@/components/ui/toast", () => ({ useToast: () => toast }));
vi.mock("@/lib/api/leads", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/lib/api/leads")>();
  return { ...actual, approveFlaggedLead: vi.fn() };
});

import { ApiError } from "@/lib/api/client";
import { approveFlaggedLead } from "@/lib/api/leads";
import { ApproveLeadButton } from "@/components/leads/ApproveLeadButton";
import type { LeadOut } from "@/lib/api/types";

const mockedApprove = vi.mocked(approveFlaggedLead);

function lead(status: string, source?: string): LeadOut {
  return { id: "l-1", strategy_id: "s-1", status, source } as unknown as LeadOut;
}

let client: QueryClient;
function renderButton(status: string, source?: string) {
  client = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  render(
    <QueryClientProvider client={client}>
      <ApproveLeadButton lead={lead(status, source)} />
    </QueryClientProvider>,
  );
}

beforeAll(() => {
  // jsdom does not implement the modal half of <dialog>.
  HTMLDialogElement.prototype.showModal = function showModal(this: HTMLDialogElement) {
    this.setAttribute("open", "");
  };
  HTMLDialogElement.prototype.close = function close(this: HTMLDialogElement) {
    this.removeAttribute("open");
  };
});

beforeEach(() => {
  vi.clearAllMocks();
});

const OPEN = /approve & verify/i;

async function openAndFill(reason?: string) {
  await userEvent.click(screen.getByRole("button", { name: OPEN }));
  const box = await screen.findByPlaceholderText("Why are you approving this lead?");
  if (reason !== undefined) await userEvent.type(box, reason);
  return box;
}
const approveBtn = () => screen.getByRole("button", { name: /^approve$/i }) as HTMLButtonElement;

describe("ApproveLeadButton", () => {
  it("renders when the lead is flagged", () => {
    renderButton("flagged");
    expect(screen.getByRole("button", { name: OPEN })).toBeTruthy();
  });

  it.each(["verified", "sourced", "dropped", "contacted"])(
    "is hidden when the lead is %s",
    (status) => {
      renderButton(status);
      expect(screen.queryByRole("button", { name: OPEN })).toBeNull();
    },
  );

  // docs/features/bulk-import-manual-verify.md
  it.each(["sourced", "enriched", "email_found"])(
    "renders for a bulk-imported lead that is %s",
    (status) => {
      renderButton(status, "bulk_import");
      expect(screen.getByRole("button", { name: OPEN })).toBeTruthy();
    },
  );

  it.each(["sourced", "enriched", "email_found"])(
    "stays hidden for a non-bulk-imported lead that is %s",
    (status) => {
      renderButton(status, "apollo");
      expect(screen.queryByRole("button", { name: OPEN })).toBeNull();
    },
  );

  it("stays hidden for a dropped bulk-imported lead", () => {
    renderButton("dropped", "bulk_import");
    expect(screen.queryByRole("button", { name: OPEN })).toBeNull();
  });

  it("is hidden when the lead has no strategy id, which the route needs", () => {
    client = new QueryClient();
    render(
      <QueryClientProvider client={client}>
        <ApproveLeadButton lead={{ id: "l-1", status: "flagged" } as unknown as LeadOut} />
      </QueryClientProvider>,
    );
    expect(screen.queryByRole("button", { name: OPEN })).toBeNull();
  });

  it("opens a dialog asking for a reason, and sends nothing yet", async () => {
    renderButton("flagged");
    await openAndFill();
    expect(screen.getByRole("button", { name: /^cancel$/i })).toBeTruthy();
    expect(mockedApprove).not.toHaveBeenCalled();
  });

  it("keeps Approve disabled until the reason is non-blank", async () => {
    renderButton("flagged");
    const box = await openAndFill();
    expect(approveBtn().disabled).toBe(true);
    await userEvent.type(box, "   ");
    expect(approveBtn().disabled).toBe(true);
    await userEvent.type(box, "x");
    expect(approveBtn().disabled).toBe(false);
  });

  it("Cancel closes the dialog without sending", async () => {
    renderButton("flagged");
    await openAndFill("because");
    await userEvent.click(screen.getByRole("button", { name: /^cancel$/i }));
    expect(mockedApprove).not.toHaveBeenCalled();
    expect(screen.queryByPlaceholderText("Why are you approving this lead?")).toBeNull();
  });

  it("sends the strategy, lead and the typed reason", async () => {
    mockedApprove.mockResolvedValue({} as never);
    renderButton("flagged");
    await openAndFill("user reason");
    await userEvent.click(approveBtn());
    await waitFor(() => expect(mockedApprove).toHaveBeenCalledTimes(1));
    expect(mockedApprove).toHaveBeenCalledWith("s-1", "l-1", "user reason");
  });

  it("on success closes the dialog, refreshes the lead and shows the success toast", async () => {
    mockedApprove.mockResolvedValue({} as never);
    renderButton("flagged");
    const invalidate = vi.spyOn(client, "invalidateQueries");
    await openAndFill("ok");
    await userEvent.click(approveBtn());
    await waitFor(() =>
      expect(toast).toHaveBeenCalledWith("Lead approved and ready to send", "success"),
    );
    expect(invalidate).toHaveBeenCalledWith({ queryKey: ["lead", "l-1"] });
    expect(screen.queryByPlaceholderText("Why are you approving this lead?")).toBeNull();
  });

  it("on a 422 approval_reason_required shows the message in the dialog and keeps it open", async () => {
    mockedApprove.mockRejectedValue(
      new ApiError(422, "say why", "approval_reason_required"),
    );
    renderButton("flagged");
    await openAndFill("ok");
    await userEvent.click(approveBtn());
    expect(await screen.findByText("Please provide a reason")).toBeTruthy();
    expect(screen.getByPlaceholderText("Why are you approving this lead?")).toBeTruthy();
    expect(toast).not.toHaveBeenCalledWith(expect.anything(), "success");
  });

  it.each([
    [409, "Lead is no longer flagged", /no longer flagged/i],
    [404, "not found", /could not be found/i],
    [403, "forbidden", /not allowed to approve/i],
  ])("on a %i shows an error toast and does not refresh", async (status, detail, expected) => {
    mockedApprove.mockRejectedValue(new ApiError(status, detail));
    renderButton("flagged");
    const invalidate = vi.spyOn(client, "invalidateQueries");
    await openAndFill("ok");
    await userEvent.click(approveBtn());
    await waitFor(() => expect(toast).toHaveBeenCalledTimes(1));
    const [message, tone] = toast.mock.calls[0];
    expect(tone).toBe("error");
    expect(message).toMatch(expected);
    expect(invalidate).not.toHaveBeenCalled();
  });

  it("disables Approve while the request is in flight", async () => {
    let release: (v: never) => void = () => {};
    mockedApprove.mockReturnValue(new Promise<never>((r) => { release = r; }));
    renderButton("flagged");
    await openAndFill("ok");
    await userEvent.click(approveBtn());
    const busy = (await screen.findByRole("button", { name: /approving/i })) as HTMLButtonElement;
    expect(busy.disabled).toBe(true);
    release({} as never);
    await waitFor(() => expect(toast).toHaveBeenCalled());
  });
});
