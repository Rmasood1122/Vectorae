/** Standing sequence screens (docs/features/standing-sequence.md).
 *
 *  What matters:
 *  - the confirmation text is the SERVER's, shown word for word, and nothing
 *    can be submitted until its checkbox is ticked; the version sent is the
 *    one the server served with that text;
 *  - the days field takes its default and its maximum from the server;
 *  - switching off is a plain confirm that says enrolled people keep
 *    receiving the remaining steps;
 *  - a refusal shows the server's own sentence;
 *  - the status line says until when it is on, when it last ran, how many it
 *    enrolled and, when it enrolled nobody, why -- for every reason code. */
import { beforeAll, beforeEach, describe, expect, it, vi } from "vitest";
import React from "react";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";

vi.mock("@/lib/api/outreach", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/lib/api/outreach")>();
  return {
    ...actual,
    getStandingLawfulBasis: vi.fn(),
    createSequence: vi.fn(),
    setAutoEnroll: vi.fn(),
  };
});
vi.mock("@/lib/api/workspaces", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/lib/api/workspaces")>();
  return { ...actual, getCurrentWorkspace: vi.fn() };
});

import { ApiError } from "@/lib/api/client";
import {
  AUTO_ENROLL_REASON_TEXT,
  createSequence,
  getStandingLawfulBasis,
  setAutoEnroll,
} from "@/lib/api/outreach";
import { getCurrentWorkspace } from "@/lib/api/workspaces";
import type { SequenceOut } from "@/lib/api/types";
import { CreateSequenceModal } from "@/components/campaigns/CreateSequenceModal";
import { AutoEnrollStatus, AutoEnrollSwitch } from "@/components/campaigns/AutoEnroll";

const mockedBasis = vi.mocked(getStandingLawfulBasis);
const mockedCreate = vi.mocked(createSequence);
const mockedSet = vi.mocked(setAutoEnroll);
const mockedWorkspace = vi.mocked(getCurrentWorkspace);

// Deliberately NOT the real text or defaults: the screen must show whatever
// the server serves, so a hard-coded copy in the component fails these tests.
const BASIS = {
  version: "standing-test-v9",
  text: "TEST TEXT: I confirm a lawful basis. Switching off stops new enrolments only.",
  default_days: 21,
  max_days: 90,
};

const NEW_BASIS = {
  ...BASIS,
  version: "standing-test-v10",
  text: "TEST TEXT, REVISED: I confirm a lawful basis and a second thing.",
};

function sequence(over: Partial<SequenceOut> = {}): SequenceOut {
  return {
    id: "seq-1", strategy_id: "strat-1", name: "Outreach", channel: "email",
    status: "active", booking_url: null,
    steps: [{ step_no: 1, channel: null, delay_days: 0, variant: "A" } as never],
    campaign_ends_at: null, auto_enroll: false, auto_enroll_ends_at: null,
    auto_enroll_last_run_at: null, auto_enroll_last_reason: null,
    auto_enroll_last_enrolled: null,
    ...over,
  };
}

function workspace(role: "owner" | "manager" | "sdr" | "viewer") {
  return { id: "ws", name: "WS", slug: "ws", role, is_personal: false,
           approval_required: false, branding: {} } as never;
}

let queryClient: QueryClient;

function wrap(ui: React.ReactElement) {
  queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  return render(<QueryClientProvider client={queryClient}>{ui}</QueryClientProvider>);
}

/** The server now serves a different confirmation text (a new version). */
async function serverChangesTheText() {
  mockedBasis.mockResolvedValue(NEW_BASIS);
  await queryClient.invalidateQueries({ queryKey: ["standing-lawful-basis"] });
}

beforeAll(() => {
  // jsdom has no <dialog> modal support.
  HTMLDialogElement.prototype.showModal = function showModal(this: HTMLDialogElement) {
    this.setAttribute("open", "");
  };
  HTMLDialogElement.prototype.close = function close(this: HTMLDialogElement) {
    this.removeAttribute("open");
  };
});

beforeEach(() => {
  vi.clearAllMocks();
  mockedBasis.mockResolvedValue(BASIS);
  mockedWorkspace.mockResolvedValue(workspace("owner"));
});

const SWITCH = /enrol new verified leads automatically/i;
const TICK = /i confirm the statement/i;

// --------------------------------------------------------------------------
describe("CreateSequenceModal: auto-enrol on creation", () => {
  // The sequence name is no longer prefilled (it used to be one agency's
  // brand, for every account) and is required, so each test names it first.
  async function renderModal() {
    const onSuccess = vi.fn();
    wrap(<CreateSequenceModal strategyId="strat-1" onClose={vi.fn()} onSuccess={onSuccess} />);
    await userEvent.type(screen.getByLabelText(/sequence name/i), "Outreach");
    return { onSuccess };
  }
  const createButton = () => screen.getByRole("button", { name: /create sequence/i });

  async function switchOn() {
    const toggle = await screen.findByRole("switch", { name: SWITCH });
    await waitFor(() => expect(toggle).toBeEnabled());
    await userEvent.click(toggle);
  }

  it("left off, creates a plain sequence with no confirmation asked", async () => {
    mockedCreate.mockResolvedValueOnce(sequence());
    const { onSuccess } = await renderModal();
    expect(screen.queryByText(BASIS.text)).toBeNull();

    await userEvent.click(createButton());

    await waitFor(() => expect(onSuccess).toHaveBeenCalled());
    expect(mockedCreate.mock.calls[0][1].autoEnroll).toBeUndefined();
  });

  it("switched on, shows the server's text word for word and its default days", async () => {
    await renderModal();
    await switchOn();

    expect(await screen.findByText(BASIS.text)).toBeInTheDocument();
    const days = screen.getByLabelText(/enrol automatically for/i);
    expect(days).toHaveValue(21);
    expect(days).toHaveAttribute("max", "90");
  });

  it("cannot be submitted until the confirmation is ticked", async () => {
    await renderModal();
    await switchOn();
    await screen.findByText(BASIS.text);

    expect(createButton()).toBeDisabled();
    await userEvent.click(createButton());
    expect(mockedCreate).not.toHaveBeenCalled();

    await userEvent.click(screen.getByRole("checkbox", { name: TICK }));
    expect(createButton()).toBeEnabled();
  });

  it("sends the server's version and the chosen days", async () => {
    mockedCreate.mockResolvedValueOnce(sequence({ auto_enroll: true }));
    const { onSuccess } = await renderModal();
    await switchOn();
    await screen.findByText(BASIS.text);
    const days = screen.getByLabelText(/enrol automatically for/i);
    await userEvent.clear(days);
    await userEvent.type(days, "45");
    await userEvent.click(screen.getByRole("checkbox", { name: TICK }));
    await userEvent.click(createButton());

    await waitFor(() => expect(onSuccess).toHaveBeenCalled());
    expect(mockedCreate.mock.calls[0][1].autoEnroll)
      .toEqual({ days: 45, confirmedVersion: "standing-test-v9" });
  });

  it("refuses days above the server's maximum", async () => {
    await renderModal();
    await switchOn();
    await screen.findByText(BASIS.text);
    const days = screen.getByLabelText(/enrol automatically for/i);
    await userEvent.clear(days);
    await userEvent.type(days, "91");
    await userEvent.click(screen.getByRole("checkbox", { name: TICK }));

    expect(createButton()).toBeDisabled();
    expect(screen.getByText(/between 1 and 90/i)).toBeInTheDocument();
  });

  it("switching it back off drops the tick, so it must be given again", async () => {
    await renderModal();
    await switchOn();
    await screen.findByText(BASIS.text);
    await userEvent.click(screen.getByRole("checkbox", { name: TICK }));
    await userEvent.click(screen.getByRole("switch", { name: SWITCH }));
    await userEvent.click(screen.getByRole("switch", { name: SWITCH }));

    expect(screen.getByRole("checkbox", { name: TICK })).not.toBeChecked();
    expect(createButton()).toBeDisabled();
  });

  it("cannot be submitted when the text could not be loaded", async () => {
    mockedBasis.mockRejectedValue(new ApiError(500, "boom"));
    await renderModal();
    await switchOn();

    expect(await screen.findByText(/could not load the confirmation text/i)).toBeInTheDocument();
    expect(screen.queryByRole("checkbox", { name: TICK })).toBeNull();
    expect(createButton()).toBeDisabled();
  });

  it("shows the server's own message when creation is refused, and stays open", async () => {
    const sentence = "Autopilot is on for this strategy. Turn Autopilot off first.";
    mockedCreate.mockRejectedValueOnce(new ApiError(409, sentence, "standing_autopilot_on"));
    const { onSuccess } = await renderModal();
    await switchOn();
    await screen.findByText(BASIS.text);
    await userEvent.click(screen.getByRole("checkbox", { name: TICK }));
    await userEvent.click(createButton());

    expect(await screen.findByRole("alert")).toHaveTextContent(sentence);
    expect(onSuccess).not.toHaveBeenCalled();
  });

  it("a tick does not outlive the text it was given for", async () => {
    await renderModal();
    await switchOn();
    await screen.findByText(BASIS.text);
    await userEvent.click(screen.getByRole("checkbox", { name: TICK }));
    expect(createButton()).toBeEnabled();

    await serverChangesTheText();

    // The new text is on screen, the tick is gone and the person is told why.
    expect(await screen.findByText(NEW_BASIS.text)).toBeInTheDocument();
    await waitFor(() => expect(screen.getByRole("checkbox", { name: TICK })).not.toBeChecked());
    expect(screen.getByText(/confirmation text has changed/i)).toBeInTheDocument();
    expect(createButton()).toBeDisabled();
    await userEvent.click(createButton());
    expect(mockedCreate).not.toHaveBeenCalled();

    // Ticked again, for the text now shown: its version is the one sent.
    mockedCreate.mockResolvedValueOnce(sequence({ auto_enroll: true }));
    await userEvent.click(screen.getByRole("checkbox", { name: TICK }));
    await userEvent.click(createButton());
    await waitFor(() => expect(mockedCreate).toHaveBeenCalledTimes(1));
    expect(mockedCreate.mock.calls[0][1].autoEnroll)
      .toEqual({ days: 21, confirmedVersion: "standing-test-v10" });
  });

  it("is disabled with an explanation for a role the server refuses", async () => {
    mockedWorkspace.mockResolvedValue(workspace("sdr"));
    await renderModal();

    expect(await screen.findByText(/account owner or a workspace manager/i)).toBeInTheDocument();
    expect(screen.getByRole("switch", { name: SWITCH })).toBeDisabled();
  });
});

// --------------------------------------------------------------------------
describe("AutoEnrollSwitch: an existing sequence", () => {
  function renderSwitch(seq: SequenceOut) {
    wrap(<AutoEnrollSwitch strategyId="strat-1" sequence={seq} />);
  }
  async function toggle() {
    const control = await screen.findByRole("switch", { name: SWITCH });
    await waitFor(() => expect(control).toBeEnabled());
    return control;
  }

  it("reflects whether auto-enrol is on", async () => {
    renderSwitch(sequence({ auto_enroll: true, auto_enroll_ends_at: "2099-01-01T00:00:00Z" }));
    expect(await toggle()).toHaveAttribute("aria-checked", "true");
  });

  it("switching on asks for the server's confirmation and cannot go unticked", async () => {
    mockedSet.mockResolvedValueOnce(sequence({ auto_enroll: true }));
    renderSwitch(sequence());
    await userEvent.click(await toggle());

    const dialog = within(screen.getByRole("dialog"));
    expect(await dialog.findByText(BASIS.text)).toBeInTheDocument();
    const confirm = dialog.getByRole("button", { name: /switch on/i });
    expect(confirm).toBeDisabled();
    await userEvent.click(confirm);
    expect(mockedSet).not.toHaveBeenCalled();

    await userEvent.click(dialog.getByRole("checkbox", { name: TICK }));
    await userEvent.click(confirm);

    await waitFor(() => expect(mockedSet).toHaveBeenCalledWith(
      "seq-1", { days: 21, confirmedVersion: "standing-test-v9" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  });

  it("switching off is a plain confirm that says enrolled people keep their steps", async () => {
    mockedSet.mockResolvedValueOnce(sequence());
    renderSwitch(sequence({ auto_enroll: true, auto_enroll_ends_at: "2099-01-01T00:00:00Z" }));
    await userEvent.click(await toggle());

    const dialog = within(screen.getByRole("dialog"));
    expect(dialog.getByText(/stops new enrolments only/i)).toBeInTheDocument();
    expect(dialog.getByText(/people already enrolled keep receiving the remaining steps/i))
      .toBeInTheDocument();
    expect(dialog.queryByRole("checkbox")).toBeNull();
    // Nothing is sent until the person confirms.
    expect(mockedSet).not.toHaveBeenCalled();

    await userEvent.click(dialog.getByRole("button", { name: /switch off/i }));
    await waitFor(() => expect(mockedSet).toHaveBeenCalledWith("seq-1", false));
  });

  it("shows the server's own message when the switch is refused", async () => {
    const sentence = "This strategy already has a standing sequence: “Outreach A”.";
    mockedSet.mockRejectedValueOnce(new ApiError(409, sentence, "standing_sequence_exists"));
    renderSwitch(sequence());
    await userEvent.click(await toggle());
    const dialog = within(screen.getByRole("dialog"));
    await dialog.findByText(BASIS.text);
    await userEvent.click(dialog.getByRole("checkbox", { name: TICK }));
    await userEvent.click(dialog.getByRole("button", { name: /switch on/i }));

    expect(await dialog.findByRole("alert")).toHaveTextContent(sentence);
    expect(screen.getByRole("dialog")).toBeInTheDocument();
  });

  it("a new end date for one that is already on needs the confirmation again", async () => {
    mockedSet.mockResolvedValueOnce(sequence({ auto_enroll: true }));
    renderSwitch(sequence({ auto_enroll: true, auto_enroll_ends_at: "2020-01-01T00:00:00Z" }));
    await toggle();
    await userEvent.click(screen.getByRole("button", { name: /change end date/i }));

    const dialog = within(screen.getByRole("dialog"));
    await dialog.findByText(BASIS.text);
    const confirm = dialog.getByRole("button", { name: /confirm new end date/i });
    expect(confirm).toBeDisabled();
    await userEvent.click(dialog.getByRole("checkbox", { name: TICK }));
    await userEvent.click(confirm);

    await waitFor(() => expect(mockedSet).toHaveBeenCalledWith(
      "seq-1", { days: 21, confirmedVersion: "standing-test-v9" }));
  });

  it("a tick given for one text is not sent with another text's version", async () => {
    renderSwitch(sequence());
    await userEvent.click(await toggle());
    const dialog = within(screen.getByRole("dialog"));
    await dialog.findByText(BASIS.text);
    await userEvent.click(dialog.getByRole("checkbox", { name: TICK }));
    expect(dialog.getByRole("button", { name: /switch on/i })).toBeEnabled();

    await serverChangesTheText();

    await dialog.findByText(NEW_BASIS.text);
    await waitFor(() => expect(dialog.getByRole("checkbox", { name: TICK })).not.toBeChecked());
    expect(dialog.getByText(/confirmation text has changed/i)).toBeInTheDocument();
    const confirm = dialog.getByRole("button", { name: /switch on/i });
    expect(confirm).toBeDisabled();
    await userEvent.click(confirm);
    expect(mockedSet).not.toHaveBeenCalled();
  });

  it("Escape during a pending save does not close the dialog or desync it", async () => {
    mockedSet.mockReturnValueOnce(new Promise(() => undefined));   // never answers
    renderSwitch(sequence());
    await userEvent.click(await toggle());
    const element = screen.getByRole("dialog") as HTMLDialogElement;
    const dialog = within(element);
    await dialog.findByText(BASIS.text);
    await userEvent.click(dialog.getByRole("checkbox", { name: TICK }));
    await userEvent.click(dialog.getByRole("button", { name: /switch on/i }));
    await dialog.findByRole("button", { name: /saving/i });

    // The browser's Escape on a modal <dialog> fires a cancellable `cancel`.
    const cancel = new Event("cancel", { cancelable: true });
    fireEvent(element, cancel);
    expect(cancel.defaultPrevented).toBe(true);

    // A second Escape may close it with no cancellable event at all. The
    // element must not be left closed while React still thinks it is open.
    element.close();
    fireEvent(element, new Event("close"));
    expect(element).toHaveAttribute("open");
    expect(dialog.getByRole("button", { name: /saving/i })).toBeInTheDocument();
  });

  it("Escape closes the dialog when nothing is being saved", async () => {
    renderSwitch(sequence());
    await userEvent.click(await toggle());
    const element = screen.getByRole("dialog") as HTMLDialogElement;
    await within(element).findByText(BASIS.text);

    const cancel = new Event("cancel", { cancelable: true });
    fireEvent(element, cancel);
    expect(cancel.defaultPrevented).toBe(false);
    element.close();
    fireEvent(element, new Event("close"));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  });

  it("is disabled with an explanation for a sequence that is not email", async () => {
    renderSwitch(sequence({ channel: "whatsapp" }));
    expect(await screen.findByText(/email sequences only/i)).toBeInTheDocument();
    expect(screen.getByRole("switch", { name: SWITCH })).toBeDisabled();
  });

  it("is disabled with an explanation when any step is not email", async () => {
    renderSwitch(sequence({
      steps: [{ step_no: 1, channel: null, delay_days: 0, variant: "A" } as never,
              { step_no: 2, channel: "linkedin", delay_days: 2, variant: "A" } as never],
    }));
    expect(await screen.findByText(/email sequences only/i)).toBeInTheDocument();
    expect(screen.getByRole("switch", { name: SWITCH })).toBeDisabled();
  });

  it("is disabled with an explanation for a role the server refuses", async () => {
    mockedWorkspace.mockResolvedValue(workspace("sdr"));
    renderSwitch(sequence());
    expect(await screen.findByText(/account owner or a workspace manager/i)).toBeInTheDocument();
    expect(screen.getByRole("switch", { name: SWITCH })).toBeDisabled();
  });

  it("a role that may not switch it on may still switch it off", async () => {
    mockedWorkspace.mockResolvedValue(workspace("sdr"));
    mockedSet.mockResolvedValueOnce(sequence());
    renderSwitch(sequence({ auto_enroll: true, auto_enroll_ends_at: "2099-01-01T00:00:00Z" }));
    await userEvent.click(await toggle());
    await userEvent.click(
      within(screen.getByRole("dialog")).getByRole("button", { name: /switch off/i }));
    await waitFor(() => expect(mockedSet).toHaveBeenCalledWith("seq-1", false));
    expect(screen.queryByRole("button", { name: /change end date/i })).toBeNull();
  });
});

// --------------------------------------------------------------------------
describe("AutoEnrollStatus: the line on the sequence card", () => {
  const ENDS = "2099-03-15T12:00:00Z";
  const RAN = "2026-12-02T09:30:00Z";
  const on = (over: Partial<SequenceOut> = {}) =>
    sequence({ auto_enroll: true, auto_enroll_ends_at: ENDS, ...over });

  it("renders nothing for a sequence that never had auto-enrol", () => {
    const { container } = render(<AutoEnrollStatus sequence={sequence()} />);
    expect(container).toBeEmptyDOMElement();
  });

  it("says until when it is on", () => {
    render(<AutoEnrollStatus sequence={on()} />);
    expect(screen.getByText(
      `Auto-enrol on until ${new Date(ENDS).toLocaleDateString()}`)).toBeInTheDocument();
  });

  it("says no run has happened yet", () => {
    render(<AutoEnrollStatus sequence={on()} />);
    expect(screen.getByText(/no run yet/i)).toBeInTheDocument();
  });

  it("says when it last ran and how many it enrolled", () => {
    render(<AutoEnrollStatus sequence={on({
      auto_enroll_last_run_at: RAN, auto_enroll_last_reason: null,
      auto_enroll_last_enrolled: 7,
    })} />);
    const line = screen.getByTestId("auto-enroll-last-run");
    expect(line).toHaveTextContent(new Date(RAN).toLocaleString());
    expect(line).toHaveTextContent(/enrolled 7 leads/i);
  });

  it("says how many more are waiting for the next run", () => {
    render(<AutoEnrollStatus sequence={on({
      auto_enroll_last_run_at: RAN, auto_enroll_last_reason: null,
      auto_enroll_last_enrolled: 50, auto_enroll_last_held_back: 37,
    })} />);
    expect(screen.getByTestId("auto-enroll-held-back"))
      .toHaveTextContent("37 more are waiting for the next run");
  });

  it("uses the singular for one waiting lead", () => {
    render(<AutoEnrollStatus sequence={on({
      auto_enroll_last_run_at: RAN, auto_enroll_last_enrolled: 50,
      auto_enroll_last_held_back: 1,
    })} />);
    expect(screen.getByTestId("auto-enroll-held-back"))
      .toHaveTextContent("1 more is waiting for the next run");
  });

  it.each([0, null, undefined])("says nothing about waiting leads when it is %s", (held) => {
    render(<AutoEnrollStatus sequence={on({
      auto_enroll_last_run_at: RAN, auto_enroll_last_enrolled: 5,
      auto_enroll_last_held_back: held,
    })} />);
    expect(screen.queryByTestId("auto-enroll-held-back")).toBeNull();
    expect(screen.queryByText(/waiting for the next run/i)).toBeNull();
  });

  it("does not call an ended period 'on'", () => {
    render(<AutoEnrollStatus sequence={on({ auto_enroll_ends_at: "2020-01-01T00:00:00Z" })} />);
    expect(screen.queryByText(/auto-enrol on until/i)).toBeNull();
    expect(screen.getByText(/auto-enrol period ended/i)).toBeInTheDocument();
  });

  it("says it is off, and keeps the last run, once switched off", () => {
    render(<AutoEnrollStatus sequence={sequence({
      auto_enroll: false, auto_enroll_ends_at: ENDS, auto_enroll_last_run_at: RAN,
      auto_enroll_last_enrolled: 3,
    })} />);
    expect(screen.getByText(/auto-enrol off/i)).toBeInTheDocument();
    expect(screen.getByTestId("auto-enroll-last-run")).toHaveTextContent(/enrolled 3 leads/i);
  });

  it.each(Object.keys(AUTO_ENROLL_REASON_TEXT))(
    "last run enrolled nobody: %s is said in plain words", (code) => {
      render(<AutoEnrollStatus sequence={on({
        auto_enroll_last_run_at: RAN, auto_enroll_last_reason: code,
        auto_enroll_last_enrolled: 0,
      })} />);
      const line = screen.getByTestId("auto-enroll-last-run");
      expect(line).toHaveTextContent(AUTO_ENROLL_REASON_TEXT[code]);
      expect(line).toHaveTextContent(/enrolled nobody/i);
      expect(line).not.toHaveTextContent(code);
    });

  it("a launch refusal shows the gate's own text", () => {
    render(<AutoEnrollStatus sequence={on({
      auto_enroll_last_run_at: RAN, auto_enroll_last_enrolled: 0,
      auto_enroll_last_reason: "launch_refused: verify your phone number before launching",
    })} />);
    expect(screen.getByTestId("auto-enroll-last-run"))
      .toHaveTextContent("Enrolment was refused: verify your phone number before launching");
  });

  it("an unknown reason shows the raw code, never nothing", () => {
    render(<AutoEnrollStatus sequence={on({
      auto_enroll_last_run_at: RAN, auto_enroll_last_enrolled: 0,
      auto_enroll_last_reason: "brand_new_reason",
    })} />);
    expect(screen.getByTestId("auto-enroll-last-run")).toHaveTextContent("brand_new_reason");
  });
});
