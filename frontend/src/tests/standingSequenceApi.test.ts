/** Standing sequence (docs/features/standing-sequence.md): what the web
 *  client sends, and the words for every reason a run enrolled nobody.
 *
 *  The route reads four fields (app/api/sequences.py SequenceCreate /
 *  SequencePatch): auto_enroll, auto_enroll_days, auto_enroll_confirmed and
 *  auto_enroll_text_version. A missing or renamed one is a 422
 *  standing_confirmation_required, so the exact body is asserted. */
import { beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("@/lib/api/client", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/lib/api/client")>();
  return { ...actual, api: vi.fn() };
});

import { ApiError, api, normalizeError } from "@/lib/api/client";
import {
  AUTO_ENROLL_REASON_TEXT,
  autoEnrollReasonText,
  createSequence,
  getStandingLawfulBasis,
  setAutoEnroll,
  standingErrorMessage,
} from "@/lib/api/outreach";

const mockedApi = vi.mocked(api);
const STEPS = [{ step_no: 1, template: "Brief", delay_days: 0 }];

beforeEach(() => {
  mockedApi.mockReset();
  mockedApi.mockResolvedValue({} as never);
});

describe("standing sequence API calls", () => {
  it("fetches the confirmation text from the server", async () => {
    await getStandingLawfulBasis();
    expect(mockedApi).toHaveBeenCalledWith("/launch/standing-lawful-basis");
  });

  it("creation with auto-enrol sends the four fields the route reads", async () => {
    await createSequence("strat-1", {
      name: "Outreach", steps: STEPS,
      autoEnroll: { days: 21, confirmedVersion: "standing-test-v9" },
    });
    expect(mockedApi).toHaveBeenCalledWith("/strategies/strat-1/sequences", {
      body: {
        name: "Outreach", channel: "email", steps: STEPS,
        auto_enroll: true, auto_enroll_days: 21,
        auto_enroll_confirmed: true, auto_enroll_text_version: "standing-test-v9",
      },
    });
  });

  it("creation without auto-enrol sends none of them", async () => {
    await createSequence("strat-1", { name: "Outreach", steps: STEPS });
    const body = (mockedApi.mock.calls[0][1] as { body: Record<string, unknown> }).body;
    expect(Object.keys(body).filter((k) => k.startsWith("auto_enroll"))).toEqual([]);
  });

  it("switching on PATCHes the sequence with the confirmation", async () => {
    await setAutoEnroll("seq-1", { days: 30, confirmedVersion: "standing-test-v9" });
    expect(mockedApi).toHaveBeenCalledWith("/sequences/seq-1", {
      method: "PATCH",
      body: {
        auto_enroll: true, auto_enroll_days: 30,
        auto_enroll_confirmed: true, auto_enroll_text_version: "standing-test-v9",
      },
    });
  });

  it("switching off PATCHes auto_enroll false and nothing else", async () => {
    await setAutoEnroll("seq-1", false);
    expect(mockedApi).toHaveBeenCalledWith("/sequences/seq-1", {
      method: "PATCH", body: { auto_enroll: false },
    });
  });
});

describe("the server's own message on a refusal", () => {
  it.each([
    [422, "standing_confirmation_required"],
    [409, "standing_sequence_exists"],
    [409, "standing_email_only"],
    [409, "standing_autopilot_on"],
    [409, "standing_sequence_unavailable"],
    [403, "standing_enrollment_forbidden"],
  ])("%i %s shows detail.message", async (status, code) => {
    const sentence = `Server sentence for ${code}.`;
    const err = await normalizeError(new Response(
      JSON.stringify({ detail: { error: code, message: sentence } }),
      { status, headers: { "Content-Type": "application/json" } },
    ));
    expect(err.code).toBe(code);
    expect(standingErrorMessage(err)).toBe(sentence);
  });

  it("falls back to a plain sentence when nothing came back", () => {
    expect(standingErrorMessage(new TypeError("Failed to fetch")))
      .toMatch(/could not reach the server/i);
    expect(standingErrorMessage(new ApiError(500, ""))).toMatch(/could not/i);
  });
});

describe("a rate-limit body without a message", () => {
  it("keeps the code and the retry time", async () => {
    const err = await normalizeError(new Response(
      JSON.stringify({ detail: { error: "rate_limit_exceeded", retry_after: 720, limit: 5, window: 3600 } }),
      { status: 429, headers: { "Content-Type": "application/json" } },
    ));
    expect(err.code).toBe("rate_limit_exceeded");
    expect(err.retryAfter).toBe(720);
  });
});

describe("autoEnrollReasonText", () => {
  // Every reason standing_enrollment.enroll_new_leads can store or return
  // (app/services/standing_enrollment.py: the constants and `_refusal`).
  const SERVICE_REASONS = [
    "no_standing_sequence", "no_new_leads", "confirmation_missing", "confirmation_stale",
    "campaign_paused", "campaign_ended", "sequence_pending_approval", "sequence_paused",
    "sequence_completed", "owner_not_found", "auto_enroll_ended", "autopilot_on",
    "channel_not_email",
  ];

  it("has words for every reason code the service returns", () => {
    for (const code of SERVICE_REASONS) {
      expect(AUTO_ENROLL_REASON_TEXT[code], code).toBeTruthy();
      expect(autoEnrollReasonText(code)).toBe(AUTO_ENROLL_REASON_TEXT[code]);
      // Plain words, not the code.
      expect(autoEnrollReasonText(code)).not.toContain("_");
    }
  });

  it("launch_refused shows the gate's own text", () => {
    expect(autoEnrollReasonText("launch_refused: verify your phone number before launching"))
      .toBe("Enrolment was refused: verify your phone number before launching");
    expect(autoEnrollReasonText("launch_refused")).toMatch(/refused/i);
  });

  it("an unknown code shows the raw code, never nothing", () => {
    expect(autoEnrollReasonText("brand_new_reason")).toContain("brand_new_reason");
  });

  it("no reason means nothing to say", () => {
    expect(autoEnrollReasonText(null)).toBeNull();
    expect(autoEnrollReasonText(undefined)).toBeNull();
    expect(autoEnrollReasonText("")).toBeNull();
  });
});
