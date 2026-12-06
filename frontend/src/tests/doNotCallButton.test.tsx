/** "Do not call" on the lead detail page: POST /leads/{id}/do-not-call.
 *
 *  What matters:
 *    * the button exists only for a lead that has a phone;
 *    * a click sends nothing: it opens a dialog that says the action is permanent;
 *    * confirming sends exactly one POST for that lead, and a second click
 *      while it is in flight sends nothing;
 *    * success refreshes the lead and RENDERS a toast (the real ToastProvider,
 *      not a mocked hook: a mocked hook hid a provider nobody mounted, M-98);
 *    * 404 / 422 / 403 each say what happened.
 *
 *  Every value here is made up (555-01xx).
 */
import { describe, expect, it, vi, beforeAll, beforeEach } from "vitest";
import React from "react";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";

vi.mock("@/lib/api/leads", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/lib/api/leads")>();
  return { ...actual, markDoNotCall: vi.fn() };
});

import { ApiError } from "@/lib/api/client";
import { markDoNotCall } from "@/lib/api/leads";
import { DO_NOT_CALL_WARNING, DoNotCallButton } from "@/components/leads/DoNotCallButton";
import { ToastProvider } from "@/components/ui/toast";
import type { LeadOut } from "@/lib/api/types";

const mockedMark = vi.mocked(markDoNotCall);

let client: QueryClient;
function renderButton(phone: string | null) {
  client = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  render(
    <QueryClientProvider client={client}>
      <ToastProvider>
        <DoNotCallButton lead={{ id: "l-1", status: "verified", phone } as unknown as LeadOut} />
      </ToastProvider>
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

const OPEN = /^do not call$/i;
const confirmBtn = () =>
  screen.getByRole("button", { name: /mark do not call|saving/i }) as HTMLButtonElement;

describe("DoNotCallButton", () => {
  it.each([null, "", "   "])("is not shown for a lead with no phone (%j)", (phone) => {
    renderButton(phone);
    expect(screen.queryByRole("button", { name: OPEN })).toBeNull();
  });

  it("opens a dialog that says it is permanent, and sends nothing yet", async () => {
    renderButton("+1 512 555 0142");
    await userEvent.click(screen.getByRole("button", { name: OPEN }));
    expect(screen.getByText(DO_NOT_CALL_WARNING)).toBeTruthy();
    expect(DO_NOT_CALL_WARNING).toMatch(/permanent/i);
    expect(mockedMark).not.toHaveBeenCalled();
  });

  it("Cancel closes the dialog and sends nothing", async () => {
    renderButton("+1 512 555 0142");
    await userEvent.click(screen.getByRole("button", { name: OPEN }));
    await userEvent.click(screen.getByRole("button", { name: /^cancel$/i }));
    expect(screen.queryByText(DO_NOT_CALL_WARNING)).toBeNull();
    expect(mockedMark).not.toHaveBeenCalled();
  });

  it("confirming sends one POST for this lead, refreshes it and renders a toast", async () => {
    mockedMark.mockResolvedValue({ status: "recorded" });
    renderButton("+1 512 555 0142");
    const invalidate = vi.spyOn(client, "invalidateQueries");
    await userEvent.click(screen.getByRole("button", { name: OPEN }));
    await userEvent.click(confirmBtn());

    expect(await screen.findByText("Marked do not call")).toBeTruthy();
    expect(mockedMark).toHaveBeenCalledTimes(1);
    expect(mockedMark).toHaveBeenCalledWith("l-1");
    expect(invalidate).toHaveBeenCalledWith({ queryKey: ["lead", "l-1"] });
    expect(screen.queryByText(DO_NOT_CALL_WARNING)).toBeNull();
  });

  it("cannot be confirmed twice while the request is in flight", async () => {
    let finish: (value: { status: string }) => void = () => undefined;
    mockedMark.mockReturnValue(new Promise((resolve) => { finish = resolve; }));
    renderButton("+1 512 555 0142");
    await userEvent.click(screen.getByRole("button", { name: OPEN }));
    await userEvent.click(confirmBtn());

    await waitFor(() => expect(confirmBtn().disabled).toBe(true));
    await userEvent.click(confirmBtn());
    expect(mockedMark).toHaveBeenCalledTimes(1);

    finish({ status: "recorded" });
    expect(await screen.findByText("Marked do not call")).toBeTruthy();
  });

  it.each([
    [404, "lead not found", undefined, "This lead was not found."],
    [422, "no phone", "lead_has_no_phone", "This lead has no phone number."],
    [403, "Viewers have read-only access to this workspace.", undefined, "Your role cannot do this."],
  ])("on a %i says what happened and does not refresh", async (status, detail, code, expected) => {
    mockedMark.mockRejectedValue(new ApiError(status, detail, code));
    renderButton("+1 512 555 0142");
    const invalidate = vi.spyOn(client, "invalidateQueries");
    await userEvent.click(screen.getByRole("button", { name: OPEN }));
    await userEvent.click(confirmBtn());

    expect(await screen.findByText(expected)).toBeTruthy();
    expect(invalidate).not.toHaveBeenCalled();
    expect(screen.queryByText("Marked do not call")).toBeNull();
  });
});
