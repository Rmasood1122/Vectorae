/** The strategy page's CSV upload names its strategy: every lead belongs to
 *  one, and without it the server creates no lead.
 *
 *  The file travels as `formData` (the client's multipart option), never as
 *  the JSON `body`: as a body it was stringified to "{}" and the server never
 *  received a file. apiClient returns the parsed body, so the upload's result
 *  is the server's answer itself (there is no `.data`). */
import { beforeEach, describe, expect, it, vi } from "vitest";

const post = vi.hoisted(() => vi.fn());

vi.mock("@/lib/api/client", () => ({ apiClient: { post } }));

import { confirmImport, uploadBulkImport } from "@/lib/api/bulkImport";

const ANSWER = { import_id: "i1", status: "ready_for_preview", filename: "a.csv",
                 validation_complete: true };

beforeEach(() => {
  post.mockReset();
  post.mockResolvedValue(ANSWER);
});

function sentForm(): FormData {
  const [path, body, opts] = post.mock.calls[0];
  expect(path).toBe("/bulk-import/upload");
  expect(body).toBeUndefined();
  expect(opts.formData).toBeInstanceOf(FormData);
  return opts.formData as FormData;
}

describe("uploadBulkImport", () => {
  it("sends the file as multipart form data, with the strategy id", async () => {
    const file = new File(["email\na@b.com\n"], "a.csv", { type: "text/csv" });
    await uploadBulkImport(file, "strat-1");
    const form = sentForm();
    expect(form.get("strategy_id")).toBe("strat-1");
    expect(form.get("file")).toBeInstanceOf(File);
  });

  it("sends no strategy field when none is given", async () => {
    await uploadBulkImport(new File(["x"], "a.csv"));
    expect(sentForm().has("strategy_id")).toBe(false);
  });

  it("returns the server's answer, not undefined", async () => {
    expect(await uploadBulkImport(new File(["x"], "a.csv"))).toEqual(ANSWER);
  });
});

describe("confirmImport", () => {
  it("returns the server's answer", async () => {
    post.mockResolvedValue({ import_id: "i1", status: "importing" });
    expect(await confirmImport("i1")).toEqual({ import_id: "i1", status: "importing" });
    expect(post.mock.calls[0][0]).toBe("/bulk-import/i1/confirm");
  });
});
