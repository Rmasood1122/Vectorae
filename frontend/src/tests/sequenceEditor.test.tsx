/** SequenceEditor: editing a sequence that already exists.
 *
 *  WHY THESE TESTS EXIST, behaviour by behaviour:
 *
 *  - A step's BRIEF was invisible in the app. The Campaigns card printed the
 *    channel and the delay and never the words the AI writes from, so the
 *    only way to read or correct a brief was the connector or the database.
 *    The first test asserts the real template string is on screen in an
 *    editable field, because that is the whole point of the feature.
 *
 *  - M-75: a PATCH body built from a CREATION model is a PUT. #301's step
 *    PATCH assigned every field, so a body of just `{template}` measurably
 *    moved `delay_days` 0 -> 3 and `followup_delay_hours` 200 -> 72, two of
 *    them owned by a different endpoint. A test that only checked "it was
 *    called" would not have caught that, so these assert the EXACT patch
 *    object and nothing else.
 *
 *  - GAP-UI-01 and GAP-UI-03: this repo twice shipped a control that could
 *    not be reached, and a hidden control reads as a missing feature. So the
 *    shape-lock test asserts the Remove and Move buttons are PRESENT AND
 *    DISABLED with the server's own sentence beside them -- never absent.
 *
 *  - A reorder is arranged locally and sent once. Firing a request per move
 *    would renumber the steps under the person mid-arrangement, so the local
 *    half is asserted to make NO request at all.
 */
import { beforeAll, beforeEach, describe, expect, it, vi } from "vitest";
import React from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";

const { toast } = vi.hoisted(() => ({ toast: vi.fn() }));
vi.mock("@/components/ui/toast", () => ({ useToast: () => toast }));
vi.mock("@/lib/api/outreach", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/lib/api/outreach")>();
  return {
    ...actual,
    updateStep: vi.fn(),
    appendSteps: vi.fn(),
    removeStep: vi.fn(),
    reorderSteps: vi.fn(),
    updateSequenceDetails: vi.fn(),
  };
});

import { ApiError } from "@/lib/api/client";
import {
  appendSteps,
  removeStep,
  reorderSteps,
  SEQUENCE_EDIT_FALLBACK,
  STEP_BRIEF_MAX_CHARS,
  updateSequenceDetails,
  updateStep,
} from "@/lib/api/outreach";
import type { SequenceOut, SequenceStepOut } from "@/lib/api/types";
import { SequenceEditor } from "@/components/campaigns/SequenceEditor";

const mockedUpdateStep = vi.mocked(updateStep);
const mockedAppend = vi.mocked(appendSteps);
const mockedRemove = vi.mocked(removeStep);
const mockedReorder = vi.mocked(reorderSteps);
const mockedDetails = vi.mocked(updateSequenceDetails);

beforeAll(() => {
  // jsdom does not implement the modal half of <dialog>.
  HTMLDialogElement.prototype.showModal = function showModal(this: HTMLDialogElement) {
    this.setAttribute("open", "");
  };
  HTMLDialogElement.prototype.close = function close(this: HTMLDialogElement) {
    this.removeAttribute("open");
  };
});

const BRIEF_1 =
  "Open on the licence renewal window for Texas electrical contractors. "
  + "One question, no claim about their business.";
const BRIEF_2 = "Short nudge. Reference the first email in one clause, then ask again.";
const BRIEF_3 = "Final note. Offer to close the loop and say nothing more will follow.";

function step(partial: Partial<SequenceStepOut> & { step_no: number }): SequenceStepOut {
  return {
    template: "",
    variant: "A",
    delay_days: 0,
    channel: "email",
    followup_enabled: false,
    followup_delay_hours: 200,
    ...partial,
  };
}

const STEPS: SequenceStepOut[] = [
  step({ step_no: 1, template: BRIEF_1, delay_days: 0 }),
  step({ step_no: 2, template: BRIEF_2, delay_days: 3 }),
  step({ step_no: 3, template: BRIEF_3, delay_days: 7 }),
];

function sequence(over: Partial<SequenceOut> = {}): SequenceOut {
  return {
    id: "seq-1",
    strategy_id: "strat-1",
    name: "Outreach",
    channel: "email",
    status: "active",
    booking_url: "https://cal.example.com/acme",
    steps: STEPS,
    ...over,
  };
}

function renderEditor(over: Partial<SequenceOut> = {}) {
  const onClose = vi.fn();
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  render(
    <QueryClientProvider client={client}>
      <SequenceEditor sequence={sequence(over)} onClose={onClose} />
    </QueryClientProvider>,
  );
  return { onClose };
}

const briefFields = () => screen.getAllByLabelText("Brief") as HTMLTextAreaElement[];
const delayFields = () => screen.getAllByLabelText("Delay (days)") as HTMLInputElement[];
const saveStepButton = (n: number) =>
  screen.getByRole("button", { name: new RegExp(`^Save step ${n}$`) });
const removeButton = (n: number) =>
  screen.getByRole("button", { name: `Remove step ${n}` });
const moveUp = (n: number) => screen.getByRole("button", { name: `Move step ${n} up` });
const moveDown = (n: number) => screen.getByRole("button", { name: `Move step ${n} down` });

/** The sentence the server really sends for 409 `sequence_shape_locked`,
 *  flattened by api() into (detail, code). */
const SHAPE_LOCK_SENTENCE =
  "this sequence has 4 sent and 11 pending message(s) placed against the current "
  + "step numbers, so steps cannot be removed or moved. Edit a step's words, its "
  + "delay or its follow-up settings instead, or add a step at the end.";

describe("SequenceEditor", () => {
  beforeEach(() => vi.clearAllMocks());

  it("shows each step's brief text in an editable field", () => {
    renderEditor();

    const briefs = briefFields();
    expect(briefs).toHaveLength(3);
    // The actual string, not a placeholder or a truncation: before this
    // screen existed the brief was not readable in the app at all.
    expect(briefs[0].value).toBe(BRIEF_1);
    expect(briefs[1].value).toBe(BRIEF_2);
    expect(briefs[2].value).toBe(BRIEF_3);
    expect(briefs[0].readOnly).toBe(false);
    expect(briefs[0].disabled).toBe(false);
  });

  it("sends only the changed field when one step's brief is saved (M-75)", async () => {
    mockedUpdateStep.mockResolvedValueOnce(
      step({ step_no: 1, template: "Rewritten brief.", delay_days: 0 }),
    );
    renderEditor();

    fireEvent.change(briefFields()[0], { target: { value: "Rewritten brief." } });
    await userEvent.click(saveStepButton(1));

    await waitFor(() => expect(mockedUpdateStep).toHaveBeenCalledTimes(1));
    // The exact body. `delay_days`, `followup_enabled` and
    // `followup_delay_hours` must be ABSENT, not merely equal to the
    // current value: an omitted field is left alone server-side, a present
    // one is written.
    expect(mockedUpdateStep).toHaveBeenCalledWith("seq-1", 1, { template: "Rewritten brief." });
    expect(mockedUpdateStep.mock.calls[0][2]).toEqual({ template: "Rewritten brief." });
    // Nothing else was touched: no other step, no whole-sequence PUT.
    expect(mockedDetails).not.toHaveBeenCalled();
    expect(toast).toHaveBeenCalledWith("Step 1 saved.", "success");
  });

  it("sends delay_days and not template when only the delay is changed", async () => {
    mockedUpdateStep.mockResolvedValueOnce(
      step({ step_no: 2, template: BRIEF_2, delay_days: 5 }),
    );
    renderEditor();

    fireEvent.change(delayFields()[1], { target: { value: "5" } });
    await userEvent.click(saveStepButton(2));

    await waitFor(() => expect(mockedUpdateStep).toHaveBeenCalledTimes(1));
    expect(mockedUpdateStep).toHaveBeenCalledWith("seq-1", 2, { delay_days: 5 });
    expect(mockedUpdateStep.mock.calls[0][2]).toEqual({ delay_days: 5 });
    expect("template" in (mockedUpdateStep.mock.calls[0][2] as object)).toBe(false);
  });

  it("adds a step at the end and reports what the server said happened to the enrolments",
     async () => {
    mockedAppend.mockResolvedValueOnce({
      sequence_id: "seq-1",
      name: "Outreach",
      status: "active",
      added_step_nos: [4],
      step_count: 4,
      enrollments: { continuing: 7, completed_not_resumed: 2, stopped: 0 },
    });
    renderEditor();

    await userEvent.click(screen.getByRole("button", { name: /add step at the end/i }));
    // A fourth Brief field and a fourth delay field appear: the new last step.
    expect(briefFields()).toHaveLength(4);
    fireEvent.change(briefFields()[3], { target: { value: "  Ask once more, then stop.  " } });
    fireEvent.change(delayFields()[3], { target: { value: "4" } });
    await userEvent.click(screen.getByRole("button", { name: /^Add step$/ }));

    await waitFor(() => expect(mockedAppend).toHaveBeenCalledTimes(1));
    expect(mockedAppend).toHaveBeenCalledWith("seq-1", [
      { template: "Ask once more, then stop.", delay_days: 4 },
    ]);
    // The numbers come from the server's answer, not from anything local.
    expect(toast).toHaveBeenCalledWith(
      "Step 4 added. 7 running enrolment(s) will receive it; "
      + "2 already finished and will not.",
      "success",
    );
  });

  it("asks to confirm before removing a step, and sends nothing on the first click",
     async () => {
    mockedRemove.mockResolvedValueOnce({
      sequence_id: "seq-1",
      name: "Outreach",
      status: "active",
      removed_step_no: 2,
      step_count: 2,
      renumbered: { "3": 2 },
      enrollments_updated: 1,
    });
    renderEditor();

    await userEvent.click(removeButton(2));
    // First click only asks.
    expect(mockedRemove).not.toHaveBeenCalled();
    expect(screen.getByText(/Remove step 2 permanently\?/)).toBeTruthy();

    await userEvent.click(screen.getByRole("button", { name: /^Confirm remove$/ }));

    await waitFor(() => expect(mockedRemove).toHaveBeenCalledTimes(1));
    // The step NUMBER, not the position in the list.
    expect(mockedRemove).toHaveBeenCalledWith("seq-1", 2);
    expect(toast).toHaveBeenCalledWith("Step 2 removed; 2 step(s) left.", "success");
  });

  it("keeps Remove present and disabled when only one step is left", () => {
    renderEditor({ steps: [step({ step_no: 1, template: BRIEF_1 })] });

    const button = removeButton(1);
    // Present, not hidden (GAP-UI-01, GAP-UI-03).
    expect(button).toBeTruthy();
    expect(button).toHaveProperty("disabled", true);

    // INVERTED 2026-12-12. The changed requirement: a control disabled by a
    // CLIENT-side rule must state that rule on screen, as the shape lock
    // already states the server's. Was: `queryByText(/at least one step/i)`
    // asserted to be null, pinning the silence -- the client held the
    // sentence (`sequence_step_required` in SEQUENCE_EDIT_FALLBACK) but only
    // showed it if the server refused, which it cannot, because the button is
    // disabled before any request is made.
    const reason = screen.getByText(/at least one step/i);
    expect(reason.textContent).toBe(SEQUENCE_EDIT_FALLBACK.sequence_step_required);
    // And the disabled button points at it, the way the shape-lock reason is
    // wired, so a screen reader reaches the reason from the control.
    expect(button.getAttribute("aria-describedby")).toBe(reason.id);
    expect(reason.id).toBeTruthy();
  });

  it("rearranges the steps locally with no request, and sends one reorder with the "
     + "final order when it is saved", async () => {
    const fetchSpy = vi.spyOn(globalThis, "fetch");
    mockedReorder.mockResolvedValueOnce({
      sequence_id: "seq-1",
      name: "Outreach",
      status: "active",
      step_count: 3,
      mapping: { "1": 2, "2": 1, "3": 3 },
      enrollments_updated: 4,
    });
    renderEditor();

    await userEvent.click(moveDown(1));
    await userEvent.click(moveUp(3));

    // Two moves, zero requests: a request per move would renumber the steps
    // underneath the person mid-arrangement.
    expect(mockedReorder).not.toHaveBeenCalled();
    expect(fetchSpy).not.toHaveBeenCalled();
    // The list on screen is in the arranged order: 2, 3, 1.
    expect(briefFields().map((f) => f.value)).toEqual([BRIEF_2, BRIEF_3, BRIEF_1]);

    await userEvent.click(screen.getByRole("button", { name: /^Save new order$/ }));

    await waitFor(() => expect(mockedReorder).toHaveBeenCalledTimes(1));
    expect(mockedReorder).toHaveBeenCalledWith("seq-1", [2, 3, 1]);
    expect(fetchSpy).not.toHaveBeenCalled();
    fetchSpy.mockRestore();
  });

  it("shows the server's shape-lock sentence and leaves Remove and Move present "
     + "but disabled", async () => {
    mockedRemove.mockRejectedValueOnce(
      new ApiError(409, SHAPE_LOCK_SENTENCE, "sequence_shape_locked"),
    );
    renderEditor();

    await userEvent.click(removeButton(2));
    await userEvent.click(screen.getByRole("button", { name: /^Confirm remove$/ }));

    // The server's own words, which name how many were sent and pending.
    await waitFor(() => {
      const alert = screen.getByRole("alert");
      expect(alert.textContent).toContain("4 sent and 11 pending");
    });
    expect(screen.getByRole("status").textContent).toContain(SHAPE_LOCK_SENTENCE);

    for (const n of [1, 2, 3]) {
      // PRESENT, so the feature does not read as missing, and DISABLED, so
      // the refusal is not met again (GAP-UI-01, GAP-UI-03).
      expect(removeButton(n)).toHaveProperty("disabled", true);
    }
    expect(moveDown(1)).toHaveProperty("disabled", true);
    expect(moveUp(3)).toHaveProperty("disabled", true);
    // The disabled controls point at the reason rather than being silent.
    expect(removeButton(2).getAttribute("aria-describedby"))
      .toBe(screen.getByRole("status").id);
  });

  it("keeps an unsaved edit to another step when one step is saved", async () => {
    // INVERTED 2026-12-12. The changed requirement: the in-render re-sync
    // rebuilds only the rows whose SERVER-side step actually changed, and
    // never a row the person has edited and not saved. Was: "loses an unsaved
    // edit to another step when one step is saved" -- saving step 2
    // invalidates ["sequences"], the refetched sequence has a new step
    // signature, and the reset rebuilt EVERY row, so an unsaved rewrite of
    // step 1 was discarded with no warning and no toast. The reset itself is
    // still needed (a removal or a reorder renumbers the steps underneath the
    // form) and is still asserted below; its blast radius was the bug.
    mockedUpdateStep.mockResolvedValueOnce(
      step({ step_no: 2, template: "Saved step 2.", delay_days: 3 }),
    );
    const client = new QueryClient({
      defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
    });
    const onClose = vi.fn();
    const { rerender } = render(
      <QueryClientProvider client={client}>
        <SequenceEditor sequence={sequence()} onClose={onClose} />
      </QueryClientProvider>,
    );

    fireEvent.change(briefFields()[0], { target: { value: "UNSAVED work on step 1." } });
    fireEvent.change(briefFields()[1], { target: { value: "Saved step 2." } });
    await userEvent.click(saveStepButton(2));
    await waitFor(() => expect(mockedUpdateStep).toHaveBeenCalledTimes(1));

    // The refetch the invalidation triggered lands with step 2's new text.
    const saved = sequence({
      steps: [STEPS[0], step({ step_no: 2, template: "Saved step 2.", delay_days: 3 }),
              STEPS[2]],
    });
    rerender(
      <QueryClientProvider client={client}>
        <SequenceEditor sequence={saved} onClose={onClose} />
      </QueryClientProvider>,
    );

    // Step 1's unsaved rewrite survives the refetch.
    expect(briefFields()[0].value).toBe("UNSAVED work on step 1.");
    // Step 2, which the server did change, shows the server's own copy.
    expect(briefFields()[1].value).toBe("Saved step 2.");
    // Step 3, untouched by both, still reads from the server.
    expect(briefFields()[2].value).toBe(BRIEF_3);
    expect(toast).toHaveBeenCalledTimes(1);
    expect(toast).toHaveBeenCalledWith("Step 2 saved.", "success");
  });

  it("re-syncs the whole form to the server's numbering after a removal", async () => {
    // The other half of the same rule, and the reason the reset exists: a
    // removal renumbers the steps, so every row must be rebuilt from the
    // server even though one of them was edited -- the edit belonged to a
    // step number that now means something else.
    mockedRemove.mockResolvedValueOnce({
      sequence_id: "seq-1", name: "Outreach", status: "active",
      removed_step_no: 2, step_count: 2, renumbered: { "3": 2 },
      enrollments_updated: 1,
    });
    const client = new QueryClient({
      defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
    });
    const onClose = vi.fn();
    const { rerender } = render(
      <QueryClientProvider client={client}>
        <SequenceEditor sequence={sequence()} onClose={onClose} />
      </QueryClientProvider>,
    );

    fireEvent.change(briefFields()[0], { target: { value: "Edited step 1." } });
    await userEvent.click(removeButton(2));
    await userEvent.click(screen.getByRole("button", { name: /^Confirm remove$/ }));
    await waitFor(() => expect(mockedRemove).toHaveBeenCalledTimes(1));

    const afterRemoval = sequence({
      steps: [STEPS[0], step({ step_no: 2, template: BRIEF_3, delay_days: 7 })],
    });
    rerender(
      <QueryClientProvider client={client}>
        <SequenceEditor sequence={afterRemoval} onClose={onClose} />
      </QueryClientProvider>,
    );

    expect(briefFields().map((f) => f.value)).toEqual([BRIEF_1, BRIEF_3]);
  });

  it("keeps an unsaved edit when a step is added at the end", async () => {
    // Same rule as the save above, and the reason the re-sync is keyed on the
    // step NUMBERS rather than on "the steps changed": a new step always goes
    // LAST, so it renumbers nothing and no row's edits have moved to another
    // step. Only a removal or a reorder may rebuild the whole form.
    mockedAppend.mockResolvedValueOnce({
      sequence_id: "seq-1", name: "Outreach", status: "active",
      added_step_nos: [4], step_count: 4,
      enrollments: { continuing: 1, completed_not_resumed: 0, stopped: 0 },
    });
    const client = new QueryClient({
      defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
    });
    const onClose = vi.fn();
    const { rerender } = render(
      <QueryClientProvider client={client}>
        <SequenceEditor sequence={sequence()} onClose={onClose} />
      </QueryClientProvider>,
    );

    fireEvent.change(briefFields()[0], { target: { value: "UNSAVED work on step 1." } });
    await userEvent.click(screen.getByRole("button", { name: /add step at the end/i }));
    fireEvent.change(briefFields()[3], { target: { value: "A fourth angle." } });
    await userEvent.click(screen.getByRole("button", { name: /^Add step$/ }));
    await waitFor(() => expect(mockedAppend).toHaveBeenCalledTimes(1));

    const grown = sequence({
      steps: [...STEPS, step({ step_no: 4, template: "A fourth angle.", delay_days: 4 })],
    });
    rerender(
      <QueryClientProvider client={client}>
        <SequenceEditor sequence={grown} onClose={onClose} />
      </QueryClientProvider>,
    );

    expect(briefFields().map((f) => f.value)).toEqual([
      "UNSAVED work on step 1.", BRIEF_2, BRIEF_3, "A fourth angle.",
    ]);
  });

  it("does not treat a cleared delay as a change, so the two refusals cannot "
     + "contradict each other", async () => {
    // DEFECT 4: `Number("")` is 0 and `Number.isInteger(0)` is true, so
    // clearing the delay on a step whose delay is 3 marked that step dirty
    // with {delay_days: 0}. Its own Save was then disabled by the invalid
    // field, while "Save new order" was disabled telling the person to "Save
    // or undo your step edits first" -- advice they could not follow (M-76's
    // shape: a refusal naming an unreachable escape hatch).
    mockedReorder.mockResolvedValueOnce({
      sequence_id: "seq-1", name: "Outreach", status: "active",
      step_count: 3, mapping: { "1": 2, "2": 1, "3": 3 },
      enrollments_updated: 0,
    });
    renderEditor();

    fireEvent.change(delayFields()[1], { target: { value: "" } });
    await userEvent.click(moveDown(1));

    expect(screen.queryByText(/Save or undo your step edits first/i)).toBeNull();
    const saveOrder = screen.getByRole("button", { name: /^Save new order$/ });
    expect(saveOrder).toHaveProperty("disabled", false);

    await userEvent.click(saveOrder);
    await waitFor(() => expect(mockedReorder).toHaveBeenCalledTimes(1));
    expect(mockedReorder).toHaveBeenCalledWith("seq-1", [2, 1, 3]);
    // And the half-typed field was never sent as a step change.
    expect(mockedUpdateStep).not.toHaveBeenCalled();
  });

  it("caps every brief field at the server's own limit", async () => {
    renderEditor();

    for (const field of briefFields()) {
      expect(field.maxLength).toBe(STEP_BRIEF_MAX_CHARS);
    }
    // The add-step field too: the 422 is the same one.
    await userEvent.click(screen.getByRole("button", { name: /add step at the end/i }));
    expect(briefFields()[3].maxLength).toBe(STEP_BRIEF_MAX_CHARS);
  });

  it("clears the booking link by sending booking_url: null", async () => {
    mockedDetails.mockResolvedValueOnce(sequence({ booking_url: null }));
    renderEditor();

    fireEvent.change(screen.getByLabelText(/booking link/i), { target: { value: "" } });
    await userEvent.click(screen.getByRole("button", { name: /save sequence details/i }));

    await waitFor(() => expect(mockedDetails).toHaveBeenCalledTimes(1));
    // null, not "" and not omitted: omitting it would leave the old link in
    // place while the field on screen looks cleared. CHANGED 2026-12-12 with
    // DEFECT 6 -- `name` is no longer sent here, because it was not changed:
    // the body is built from what is dirty, so a link edit cannot re-write
    // the name (and a rename cannot re-write the link) from whatever was on
    // screen when the modal opened (M-75).
    expect(mockedDetails).toHaveBeenCalledWith("seq-1", { booking_url: null });
    expect(mockedDetails.mock.calls[0][1]).toEqual({ booking_url: null });
  });

  it("sends only the name when only the name was changed (M-75)", async () => {
    mockedDetails.mockResolvedValueOnce(sequence({ name: "Licence renewals" }));
    renderEditor();

    fireEvent.change(screen.getByLabelText("Name"), {
      target: { value: "Licence renewals" },
    });
    await userEvent.click(screen.getByRole("button", { name: /save sequence details/i }));

    await waitFor(() => expect(mockedDetails).toHaveBeenCalledTimes(1));
    // `booking_url` ABSENT, not equal to what was on screen: the server
    // treats a present key as a write, so sending it would revert a link
    // changed meanwhile in another tab or through the connector.
    expect(mockedDetails.mock.calls[0][1]).toEqual({ name: "Licence renewals" });
  });

  it("sends only the booking link when only the link was changed (M-75)", async () => {
    mockedDetails.mockResolvedValueOnce(
      sequence({ booking_url: "https://cal.example.com/new" }),
    );
    renderEditor();

    fireEvent.change(screen.getByLabelText(/booking link/i), {
      target: { value: "https://cal.example.com/new" },
    });
    await userEvent.click(screen.getByRole("button", { name: /save sequence details/i }));

    await waitFor(() => expect(mockedDetails).toHaveBeenCalledTimes(1));
    expect(mockedDetails.mock.calls[0][1])
      .toEqual({ booking_url: "https://cal.example.com/new" });
  });

  it("refuses an invalid booking link client-side and sends nothing", async () => {
    renderEditor();

    const field = screen.getByLabelText(/booking link/i);
    fireEvent.change(field, { target: { value: "calendly.com/acme" } });

    expect(field.getAttribute("aria-invalid")).toBe("true");
    const alert = screen.getAllByRole("alert")
      .find((el) => /starting with https:\/\//i.test(el.textContent ?? ""));
    expect(alert).toBeTruthy();

    const save = screen.getByRole("button", { name: /save sequence details/i });
    expect(save).toHaveProperty("disabled", true);
    await userEvent.click(save);
    expect(mockedDetails).not.toHaveBeenCalled();
  });
});
