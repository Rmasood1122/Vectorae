/** Admin > Datasets: the API calls the page makes, and how it tells a running
 *  import from a stalled one (the free-plan worker can restart mid-import). */
import { beforeEach, describe, expect, it, vi } from "vitest";

const api = vi.hoisted(() => ({
  get: vi.fn(), post: vi.fn(), patch: vi.fn(), delete: vi.fn(),
}));

vi.mock("@/lib/api/client", () => ({ apiClient: api }));

import {
  type Dataset, STALLED_AFTER_MS, TDLR_URL, datasetsApi, describeStatus,
} from "@/lib/api/datasets";

const NOW = Date.parse("2026-11-09T12:00:00Z");

function dataset(over: Partial<Dataset> = {}): Dataset {
  return {
    id: "d1", name: "TDLR", source_url: TDLR_URL, status: "importing", active: true,
    column_mapping: null, rows_seen: 0, rows_imported: 0, rows_skipped: 0, error: null,
    created_at: null, finished_at: null, updated_at: new Date(NOW).toISOString(),
    resumable: true, ...over,
  };
}

beforeEach(() => {
  Object.values(api).forEach((fn) => fn.mockReset());
  Object.values(api).forEach((fn) => fn.mockResolvedValue({}));
});

describe("datasetsApi", () => {
  it("imports from a URL", async () => {
    await datasetsApi.importFromUrl("TDLR", TDLR_URL);
    expect(api.post).toHaveBeenCalledWith("/admin/datasets", { name: "TDLR", url: TDLR_URL });
  });

  it("uploads a file as multipart form data, never as a JSON body", async () => {
    await datasetsApi.upload(new File(["business_name\nAcme\n"], "b.csv"), "Mine");
    const [path, body, opts] = api.post.mock.calls[0];
    expect(path).toBe("/admin/datasets/upload");
    expect(body).toBeUndefined();
    expect((opts.formData as FormData).get("name")).toBe("Mine");
    expect((opts.formData as FormData).get("file")).toBeInstanceOf(File);
  });

  it("resumes, switches and deletes", async () => {
    await datasetsApi.resume("d1");
    await datasetsApi.setActive("d1", false);
    await datasetsApi.remove("d1");
    expect(api.post).toHaveBeenCalledWith("/admin/datasets/d1/resume");
    expect(api.patch).toHaveBeenCalledWith("/admin/datasets/d1", { active: false });
    expect(api.delete).toHaveBeenCalledWith("/admin/datasets/d1");
  });

  it("returns the server's body itself", async () => {
    api.get.mockResolvedValue({ items: [dataset()] });
    expect((await datasetsApi.list()).items).toHaveLength(1);
  });
});

describe("describeStatus", () => {
  it("a recent importing row is running", () => {
    expect(describeStatus(dataset(), NOW)).toEqual({ label: "Importing…", stalled: false });
  });

  it("an importing row with no progress for a while is stalled", () => {
    const old = new Date(NOW - STALLED_AFTER_MS - 1).toISOString();
    expect(describeStatus(dataset({ updated_at: old }), NOW)).toEqual(
      { label: "Stalled", stalled: true });
  });

  it("ready, switched off and failed", () => {
    expect(describeStatus(dataset({ status: "ready" }), NOW).label).toBe("Ready");
    expect(describeStatus(dataset({ status: "ready", active: false }), NOW).label)
      .toBe("Switched off");
    expect(describeStatus(dataset({ status: "failed" }), NOW).label).toBe("Failed");
  });
});
