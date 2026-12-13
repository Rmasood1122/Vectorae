/** sequence-editing: what the web client sends to rename a sequence, change
 *  its booking link, or edit a step's brief/delay (docs/features/
 *  sequence-editing.md). The route reads `name`/`booking_url`
 *  (SequencePatch) and `template`/`delay_days` (StepPatch); only the field
 *  sent changes (exclude_unset on the server), so an omitted field must not
 *  appear in the body at all. */
import { beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("@/lib/api/client", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/lib/api/client")>();
  return { ...actual, api: vi.fn() };
});

import { api } from "@/lib/api/client";
import { updateSequenceDetails, updateStepContent } from "@/lib/api/outreach";

const mockedApi = vi.mocked(api);

beforeEach(() => {
  mockedApi.mockReset();
  mockedApi.mockResolvedValue({} as never);
});

describe("updateSequenceDetails", () => {
  it("sends only the fields given", async () => {
    await updateSequenceDetails("seq-1", { name: "Renamed" });
    expect(mockedApi).toHaveBeenCalledWith("/sequences/seq-1", {
      method: "PATCH", body: { name: "Renamed" },
    });
  });

  it("sends both fields together", async () => {
    await updateSequenceDetails("seq-1", {
      name: "Renamed", bookingUrl: "https://cal.com/me/intro",
    });
    expect(mockedApi).toHaveBeenCalledWith("/sequences/seq-1", {
      method: "PATCH",
      body: { name: "Renamed", booking_url: "https://cal.com/me/intro" },
    });
  });

  it("an empty string clears the booking link rather than being dropped", async () => {
    await updateSequenceDetails("seq-1", { bookingUrl: "" });
    expect(mockedApi).toHaveBeenCalledWith("/sequences/seq-1", {
      method: "PATCH", body: { booking_url: "" },
    });
  });
});

describe("updateStepContent", () => {
  it("sends only the template", async () => {
    await updateStepContent("seq-1", 2, { template: "New brief" });
    expect(mockedApi).toHaveBeenCalledWith("/sequences/seq-1/steps/2", {
      method: "PATCH", body: { template: "New brief" },
    });
  });

  it("sends both the template and the delay", async () => {
    await updateStepContent("seq-1", 2, { template: "New brief", delayDays: 5 });
    expect(mockedApi).toHaveBeenCalledWith("/sequences/seq-1/steps/2", {
      method: "PATCH", body: { template: "New brief", delay_days: 5 },
    });
  });
});
