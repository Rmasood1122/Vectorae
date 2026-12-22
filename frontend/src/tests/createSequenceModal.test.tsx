/** CreateSequenceModal: what it prefills, what it sends and how it behaves
 *  as a dialog.
 *
 *  - It prefilled one agency's name as the sequence name and signed every
 *    default step with it, for every account. The name now starts empty and
 *    is required; the default steps are short, neutral BRIEFS (a step's text
 *    is the instruction the AI writes from, not the message) with no company
 *    name, no signature and no claim.
 *  - A web-created sequence could not carry a booking link: the field
 *    existed in the API client and no screen sent it, while the renderer
 *    removes every other link from a generated email
 *    (message_personalization.strip_foreign_links).
 *  - It was a plain div: no dialog role, no Escape, no focus handling. */
import { beforeAll, beforeEach, describe, expect, it, vi } from "vitest";
import React from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";

vi.mock("@/lib/api/outreach", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/lib/api/outreach")>();
  return { ...actual, getStandingLawfulBasis: vi.fn(), createSequence: vi.fn() };
});
vi.mock("@/lib/api/workspaces", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/lib/api/workspaces")>();
  return { ...actual, getCurrentWorkspace: vi.fn() };
});

import { ApiError } from "@/lib/api/client";
import { createSequence, getStandingLawfulBasis } from "@/lib/api/outreach";
import { getCurrentWorkspace } from "@/lib/api/workspaces";
import { CreateSequenceModal } from "@/components/campaigns/CreateSequenceModal";

const mockedCreate = vi.mocked(createSequence);

beforeAll(() => {
  // jsdom has no <dialog> modal support.
  HTMLDialogElement.prototype.showModal = function showModal(this: HTMLDialogElement) {
    this.setAttribute("open", "");
  };
  HTMLDialogElement.prototype.close = function close(this: HTMLDialogElement) {
    this.removeAttribute("open");
    this.dispatchEvent(new Event("close"));
  };
});

beforeEach(() => {
  vi.clearAllMocks();
  vi.mocked(getStandingLawfulBasis).mockResolvedValue({
    version: "standing-test-v9", text: "TEST TEXT", default_days: 21, max_days: 90,
  });
  vi.mocked(getCurrentWorkspace).mockResolvedValue({ role: "owner" } as never);
});

function Harness({ onClose = vi.fn() }: { onClose?: () => void }) {
  const [open, setOpen] = React.useState(false);
  return (
    <>
      <button type="button" onClick={() => setOpen(true)}>New sequence</button>
      {open && (
        <CreateSequenceModal
          strategyId="strat-1"
          onClose={() => { onClose(); setOpen(false); }}
          onSuccess={() => setOpen(false)}
        />
      )}
    </>
  );
}

async function openModal(onClose = vi.fn()) {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  render(<QueryClientProvider client={client}><Harness onClose={onClose} /></QueryClientProvider>);
  await userEvent.click(screen.getByRole("button", { name: "New sequence" }));
  return { onClose, dialog: screen.getByRole("dialog", { name: /create sequence/i }) };
}

const nameInput = () => screen.getByLabelText(/sequence name/i);
const bookingInput = () => screen.getByLabelText(/booking link/i);
const createButton = () => screen.getByRole("button", { name: /create sequence/i });
const briefs = () => screen.getAllByPlaceholderText(/brief/i) as HTMLTextAreaElement[];

function cancelEvent(dialog: HTMLElement): boolean {
  const event = new Event("cancel", { cancelable: true });
  fireEvent(dialog, event);
  return event.defaultPrevented;
}

describe("what it prefills", () => {
  it("the sequence name starts empty and is required", async () => {
    await openModal();
    expect(nameInput()).toHaveValue("");
    expect(nameInput()).toBeRequired();
    expect(createButton()).toBeDisabled();
    await userEvent.click(createButton());
    expect(mockedCreate).not.toHaveBeenCalled();

    await userEvent.type(nameInput(), "   ");
    expect(createButton()).toBeDisabled();

    await userEvent.clear(nameInput());
    await userEvent.type(nameInput(), "Spring outreach");
    expect(createButton()).toBeEnabled();
  });

  it("the default steps are neutral briefs: no company, no signature, no greeting", async () => {
    await openModal();
    const texts = briefs().map((t) => t.value);
    expect(texts).toHaveLength(3);
    for (const text of texts) {
      expect(text.trim().length).toBeGreaterThan(20);
      // An instruction to the writer, not a ready-made email.
      expect(text).not.toMatch(/^\s*hi\b/i);
      expect(text).not.toMatch(/\[(name|company|industry)\]/i);
      expect(text).not.toMatch(/\b(best|regards|cheers|sincerely),/i);
      expect(text).not.toMatch(/\b(media|agency|inc|llc|ltd)\b/i);
      expect(text).not.toMatch(/https?:\/\//i);
      expect(text).not.toMatch(/\d+\s*%/);
    }
  });

  it("sends the typed name, trimmed, and the briefs", async () => {
    mockedCreate.mockResolvedValueOnce({} as never);
    await openModal();
    await userEvent.type(nameInput(), "  Spring outreach ");
    await userEvent.click(createButton());

    await waitFor(() => expect(mockedCreate).toHaveBeenCalledTimes(1));
    const [strategyId, input] = mockedCreate.mock.calls[0];
    expect(strategyId).toBe("strat-1");
    expect(input.name).toBe("Spring outreach");
    expect(input.steps.map((s) => s.step_no)).toEqual([1, 2, 3]);
    expect(input.bookingUrl).toBeUndefined();
  });
});

describe("booking link", () => {
  it("is optional, and is sent on creation when given", async () => {
    mockedCreate.mockResolvedValueOnce({} as never);
    await openModal();
    await userEvent.type(nameInput(), "Spring outreach");
    await userEvent.type(bookingInput(), " https://cal.example.com/owner/intro ");
    await userEvent.click(createButton());

    await waitFor(() => expect(mockedCreate).toHaveBeenCalledTimes(1));
    expect(mockedCreate.mock.calls[0][1].bookingUrl).toBe("https://cal.example.com/owner/intro");
  });

  // Requirement changed 2026-12-22 (GAP-OUT-30): the page typed in a step's
  // brief now stays in the email; every other foreign link is still removed.
  it("says a link typed into a step is kept and any other is removed", async () => {
    await openModal();
    expect(bookingInput()).toHaveAccessibleDescription(/typed into a step below is kept.*any other link is removed/i);
  });

  it.each([
    ["not a link", "cal example com"],
    ["no scheme", "cal.example.com/owner"],
    ["a script URL", "javascript:alert(1)"],
    ["a mail address", "mailto:owner@example.com"],
    ["no host", "https://"],
  ])("blocks %s before anything is sent", async (_label, value) => {
    await openModal();
    await userEvent.type(nameInput(), "Spring outreach");
    await userEvent.type(bookingInput(), value);

    expect(bookingInput()).toBeInvalid();
    expect(screen.getByText(/full link starting with https:\/\//i)).toBeInTheDocument();
    expect(createButton()).toBeDisabled();
    await userEvent.click(createButton());
    expect(mockedCreate).not.toHaveBeenCalled();
  });

  it("blocks a link longer than the server accepts (500 characters)", async () => {
    await openModal();
    await userEvent.type(nameInput(), "Spring outreach");
    fireEvent.change(bookingInput(), {
      target: { value: `https://cal.example.com/${"a".repeat(500)}` },
    });
    expect(bookingInput()).toBeInvalid();
    expect(createButton()).toBeDisabled();
  });

  it("shows the server's own message when it refuses the link", async () => {
    const sentence = "booking_url: String should have at most 500 characters";
    mockedCreate.mockRejectedValueOnce(new ApiError(422, sentence));
    await openModal();
    await userEvent.type(nameInput(), "Spring outreach");
    await userEvent.type(bookingInput(), "https://cal.example.com/owner");
    await userEvent.click(createButton());

    expect(await screen.findByRole("alert")).toHaveTextContent(sentence);
  });
});

describe("it is a real dialog", () => {
  it("has the dialog role, is modal and is named by its title", async () => {
    const { dialog } = await openModal();
    expect(dialog).toHaveAttribute("aria-modal", "true");
    expect(dialog).toHaveAccessibleName("Create sequence");
    expect(screen.getByRole("heading", { name: "Create sequence" })).toBeInTheDocument();
  });

  it("moves focus into the dialog on open and back to the opener on close", async () => {
    const { dialog } = await openModal();
    expect(dialog.contains(document.activeElement)).toBe(true);

    await userEvent.click(screen.getByRole("button", { name: "Cancel" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(screen.getByRole("button", { name: "New sequence" })).toHaveFocus();
  });

  it("Escape closes it", async () => {
    const { dialog, onClose } = await openModal();
    // The browser's Escape on a modal <dialog>: `cancel`, then `close`.
    expect(cancelEvent(dialog)).toBe(false);
    (dialog as HTMLDialogElement).close();
    await waitFor(() => expect(onClose).toHaveBeenCalled());
  });

  it("Escape does not close it while the sequence is being created", async () => {
    mockedCreate.mockReturnValueOnce(new Promise(() => undefined));
    const { dialog, onClose } = await openModal();
    await userEvent.type(nameInput(), "Spring outreach");
    await userEvent.click(createButton());
    await screen.findByRole("button", { name: /creating/i });

    expect(cancelEvent(dialog)).toBe(true);
    // A second Escape can close a <dialog> without a cancellable event: the
    // dialog must come straight back rather than leave the page out of step.
    (dialog as HTMLDialogElement).close();
    expect(onClose).not.toHaveBeenCalled();
    expect(dialog).toHaveAttribute("open");
    expect(screen.getByRole("button", { name: /creating/i })).toBeInTheDocument();
  });
});
