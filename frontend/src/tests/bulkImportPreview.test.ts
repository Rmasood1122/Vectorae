/** The preview the server sends (total_count / valid_count / error_count /
 *  preview) is mapped to the shape the dialog renders (total_rows / rows ...).
 *  Before, the dialog read the server's object as-is and crashed on
 *  `preview.rows.slice` for every upload. */
import { beforeEach, describe, expect, it, vi } from "vitest";

const get = vi.hoisted(() => vi.fn());

vi.mock("@/lib/api/client", () => ({ apiClient: { get } }));

import { getPreview, toPreview } from "@/lib/api/bulkImport";

const SERVER = {
  import_id: "i1",
  filename: "Connections.csv",
  status: "ready_for_preview",
  total_count: 26305,
  valid_count: 793,
  error_count: 25512,
  preview: [
    { row_number: 2, email: "jo@leadvalets.com", client_name: "Jonathan Floyd",
      company: "LeadValets", status: "valid", error: "" },
    { row_number: 1, email: "", client_name: "Henry Johnson Jr.", company: "HSJ",
      status: "error", error: "Row 2: email is required" },
  ],
};

beforeEach(() => {
  get.mockReset();
  get.mockResolvedValue(SERVER);  // apiClient returns the body itself
});

describe("bulk import preview", () => {
  it("maps the server's counts and rows", async () => {
    const preview = await getPreview("i1");
    expect(get.mock.calls[0][0]).toBe("/bulk-import/i1/preview");
    expect(preview.total_rows).toBe(26305);
    expect(preview.valid_rows).toBe(793);
    expect(preview.invalid_rows).toBe(25512);
    expect(preview.rows).toHaveLength(2);
    expect(preview.rows[0]).toEqual({
      row_number: 2,
      data: { email: "jo@leadvalets.com", client_name: "Jonathan Floyd", company: "LeadValets" },
      status: "valid",
      error: undefined,
    });
    expect(preview.rows[1].error).toBe("Row 2: email is required");
  });

  it("never yields undefined rows, even from an empty preview", () => {
    const preview = toPreview({ ...SERVER, preview: undefined as never });
    expect(preview.rows).toEqual([]);
    expect(preview.rows.slice(0, 5)).toEqual([]);
  });
});
