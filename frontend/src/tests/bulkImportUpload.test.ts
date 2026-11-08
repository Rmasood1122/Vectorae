/** The strategy page's CSV upload names its strategy: every lead belongs to
 *  one, and without it the server creates no lead. */
import { beforeEach, describe, expect, it, vi } from "vitest";

const post = vi.hoisted(() => vi.fn());

vi.mock("@/lib/api/client", () => ({ apiClient: { post } }));

import { uploadBulkImport } from "@/lib/api/bulkImport";

beforeEach(() => {
  post.mockReset();
  post.mockResolvedValue({ data: { import_id: "i1", status: "ready_for_preview", filename: "a.csv" } });
});

describe("uploadBulkImport", () => {
  it("sends the strategy id with the file", async () => {
    const file = new File(["email\na@b.com\n"], "a.csv", { type: "text/csv" });
    await uploadBulkImport(file, "strat-1");
    const form = post.mock.calls[0][1] as FormData;
    expect(post.mock.calls[0][0]).toBe("/bulk-import/upload");
    expect(form.get("strategy_id")).toBe("strat-1");
    expect(form.get("file")).toBeInstanceOf(File);
  });

  it("sends no strategy field when none is given", async () => {
    await uploadBulkImport(new File(["x"], "a.csv"));
    const form = post.mock.calls[0][1] as FormData;
    expect(form.has("strategy_id")).toBe(false);
  });
});
