/** Standing sequence (docs/features/standing-sequence.md): what the web
 *  client sends, and the words for every reason a run enrolled nobody.
 *
 *  The route reads four fields (app/api/sequences.py SequenceCreate /
 *  SequencePatch): auto_enroll, auto_enroll_days, auto_enroll_confirmed and
 *  auto_enroll_text_version. A missing or renamed one is a 422
 *  standing_confirmation_required, so the exact body is asserted. */
import { readFileSync } from "node:fs";
import path from "node:path";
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

/** Every reason code `standing_enrollment` can store on a sequence or return,
 *  read out of the service's SOURCE at test time. A hand-copied list here is
 *  what went stale: `run_error` was added to the service and read "Reason
 *  code: run_error" on the sequence card. Found the way the backend's own
 *  test finds them (tests/test_pipeline_run.py `_standing_reasons`): the
 *  constants from NO_STANDING_SEQUENCE up to `_QUIET_REASONS`, the string
 *  keys of the owner notices, and `sequence_<status>` for every stopped
 *  sequence status. */
function serviceReasons(): string[] {
  const repo = path.resolve(__dirname, "../../..");
  const service = readFileSync(path.join(repo, "app/services/standing_enrollment.py"), "utf8");
  const start = service.indexOf("\nNO_STANDING_SEQUENCE = ");
  const end = service.indexOf("\n_QUIET_REASONS = ");
  expect(start, "reason constants not found").toBeGreaterThan(-1);
  expect(end, "_QUIET_REASONS not found").toBeGreaterThan(start);
  const reasons = new Set<string>();
  for (const m of service.slice(start, end).matchAll(/^[A-Z][A-Z_]*\s*=\s*"([a-z_]+)"\s*$/gm)) {
    reasons.add(m[1]);
  }
  const notice = service.match(/\n_NOTICE = \{\n([\s\S]*?)\n\}\n/);
  expect(notice, "_NOTICE not found").not.toBeNull();
  for (const m of (notice as RegExpMatchArray)[1].matchAll(/^\s+"([a-z_]+)":/gm)) {
    reasons.add(m[1]);
  }
  // `_refusal` builds f"sequence_{status}" for a stopped sequence.
  const engine = readFileSync(path.join(repo, "app/services/sequence_engine.py"), "utf8");
  const stopped = engine.match(/STOPPED_SEQUENCE_STATUSES[^=\n]*=\s*frozenset\(\{([^}]*)\}\)/);
  expect(stopped, "STOPPED_SEQUENCE_STATUSES not found").not.toBeNull();
  for (const m of (stopped as RegExpMatchArray)[1].matchAll(/SequenceStatus\.([A-Z_]+)/g)) {
    reasons.add(`sequence_${m[1].toLowerCase()}`);
  }
  return [...reasons].sort();
}

describe("autoEnrollReasonText", () => {
  const SERVICE_REASONS = serviceReasons();

  it("really finds the service's reasons", () => {
    for (const known of ["no_new_leads", "auto_enroll_ended", "autopilot_on", "launch_refused",
                         "run_error", "run_in_progress", "sequence_paused",
                         "sequence_completed", "confirmation_stale"]) {
      expect(SERVICE_REASONS, known).toContain(known);
    }
    expect(SERVICE_REASONS.length).toBeGreaterThanOrEqual(15);
  });

  it("has words for every reason code the service returns", () => {
    for (const code of SERVICE_REASONS) {
      const text = autoEnrollReasonText(code);
      expect(text, code).toBeTruthy();
      // Plain words, not the code, and not the unknown-code fallback.
      expect(text, code).not.toContain("_");
      expect(text, code).not.toMatch(/^Reason code:/);
      // `launch_refused` carries the gate's own sentence and is worded apart.
      if (code !== "launch_refused") {
        expect(AUTO_ENROLL_REASON_TEXT[code], code).toBeTruthy();
        expect(text).toBe(AUTO_ENROLL_REASON_TEXT[code]);
      }
    }
  });

  it("a run that failed part-way says so, and says what to do", () => {
    expect(autoEnrollReasonText("run_error")).toMatch(/failed/i);
    expect(autoEnrollReasonText("run_error")).toMatch(/run the pipeline again/i);
    // Something the person can do themselves: the Doctor page, or Enroll leads.
    expect(autoEnrollReasonText("run_error")).toMatch(/Doctor page/);
    expect(autoEnrollReasonText("run_error")).toMatch(/Enroll leads/);
  });

  it("no reason sends the owner to an administrator", () => {
    // The owner usually IS the administrator.
    for (const [code, text] of Object.entries(AUTO_ENROLL_REASON_TEXT)) {
      expect(text, code).not.toMatch(/administrator/i);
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
