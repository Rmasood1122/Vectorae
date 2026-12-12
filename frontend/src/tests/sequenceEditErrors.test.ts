/** `sequenceEditErrorMessage`: which sentence a failed sequence or step edit
 *  shows.
 *
 *  The rule is that the SERVER'S own sentence wins whenever it sent one: for
 *  a locked shape it names how many messages were sent and how many are
 *  pending, and for a blocked brief it names what the review found. A
 *  client-side table cannot say either. The fallbacks exist only so that a
 *  refusal is never shown to a person as a bare status code -- the failure
 *  mode this replaces is the generic "something went wrong" that teaches
 *  nothing (the same reason DeleteSequenceDialog shows the server's words).
 *
 *  Every one of the seven codes is listed here on purpose: a code added to
 *  the map with no fallback sentence, or a typo in a key, is otherwise
 *  invisible until a customer meets that refusal.
 */
import { describe, expect, it } from "vitest";
import { ApiError } from "@/lib/api/client";
import { isShapeLocked, sequenceEditErrorMessage } from "@/lib/api/outreach";

/** The seven codes these five endpoints can refuse with, and a distinctive
 *  phrase each fallback must contain. */
const CODES: ReadonlyArray<[code: string, phrase: RegExp]> = [
  ["sequence_shape_locked", /renumbers them/i],
  ["sequence_step_required", /at least one step/i],
  ["sequence_step_order_invalid", /every step exactly once/i],
  ["sequence_step_cap_exceeded", /as many steps as it may have/i],
  ["sequence_step_review_blocked", /the review found something/i],
  ["sequence_already_launched", /before the sequence is launched/i],
  ["sequence_step_conflict", /reload it and try again/i],
];

describe("sequenceEditErrorMessage", () => {
  it("prefers the server's own sentence over the fallback for the code", () => {
    // api() flattens {error, message} into (detail, code), so this is the
    // shape the component really receives.
    const served = new ApiError(
      409,
      "this sequence has 4 sent and 11 pending message(s) placed against the "
      + "current step numbers.",
      "sequence_shape_locked",
    );
    const message = sequenceEditErrorMessage(served);
    expect(message).toBe(served.detail);
    // Proof it is not the fallback: the fallback has no counts in it.
    expect(message).toMatch(/4 sent and 11 pending/);
    expect(message).not.toMatch(/Editing a step's words/);
  });

  it("falls back to a sentence of its own for each of the seven codes", () => {
    for (const [code, phrase] of CODES) {
      // No detail: the server sent a code and nothing readable.
      const message = sequenceEditErrorMessage({ code });
      expect(message, code).toMatch(phrase);
      // Never a bare code or a bare status line.
      expect(message, code).not.toContain(code);
      expect(message.length, code).toBeGreaterThan(20);
    }
  });

  it("uses the error's message when there is neither detail nor a known code", () => {
    expect(sequenceEditErrorMessage(new Error("Network request failed")))
      .toBe("Network request failed");
    expect(sequenceEditErrorMessage({ code: "something_new_the_client_does_not_know",
                                      message: "HTTP 500" })).toBe("HTTP 500");
  });

  it("gives a plain sentence rather than nothing for an error it cannot read", () => {
    expect(sequenceEditErrorMessage(null)).toBe("Could not save that change.");
    expect(sequenceEditErrorMessage(undefined)).toBe("Could not save that change.");
    expect(sequenceEditErrorMessage({})).toBe("Could not save that change.");
  });
});

describe("isShapeLocked", () => {
  it("is true only for the shape lock, so only it disables Remove and Move", () => {
    expect(isShapeLocked(new ApiError(409, "x", "sequence_shape_locked"))).toBe(true);
    expect(isShapeLocked(new ApiError(409, "x", "sequence_step_conflict"))).toBe(false);
    expect(isShapeLocked(new ApiError(422, "x", "sequence_step_order_invalid"))).toBe(false);
    expect(isShapeLocked(new Error("boom"))).toBe(false);
    expect(isShapeLocked(null)).toBe(false);
  });
});
