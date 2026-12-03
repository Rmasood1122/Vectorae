/** listAllLeadsForStrategy exists because listLeads alone returns one page
 *  (the backend's default limit is 50): the Pipeline board/funnel called
 *  listLeads with no limit/offset at all and silently showed only that
 *  first page as if it were the whole strategy, disagreeing with the Leads
 *  page (a real DB total) and the Campaigns page's per-sequence sent counts
 *  for the same leads. These tests pin the paging loop directly. */
import { beforeEach, describe, expect, it, vi } from "vitest";

const api = vi.fn();
vi.mock("@/lib/api/client", () => ({ api: (...args: unknown[]) => api(...args) }));

import { listAllLeadsForStrategy, listLeads } from "@/lib/api/leads";

function page(items: unknown[], total: number, offset: number) {
  return { items, total, limit: 200, offset };
}

beforeEach(() => {
  api.mockReset();
});

describe("listLeads", () => {
  it("sends limit and offset, not the removed page param", async () => {
    api.mockResolvedValueOnce(page([], 0, 0));
    await listLeads("s1", { limit: 50, offset: 100 });
    expect(api).toHaveBeenCalledWith("/strategies/s1/leads?limit=50&offset=100");
  });
});

describe("listAllLeadsForStrategy", () => {
  it("returns everything in one call when the first page covers it", async () => {
    api.mockResolvedValueOnce(page([{ id: "l1" }, { id: "l2" }], 2, 0));
    const leads = await listAllLeadsForStrategy("s1");
    expect(leads).toEqual([{ id: "l1" }, { id: "l2" }]);
    expect(api).toHaveBeenCalledTimes(1);
  });

  it("follows offset until every page is fetched", async () => {
    api
      .mockResolvedValueOnce(page(Array.from({ length: 200 }, (_, i) => ({ id: `l${i}` })), 230, 0))
      .mockResolvedValueOnce(page(Array.from({ length: 30 }, (_, i) => ({ id: `l${200 + i}` })), 230, 200));
    const leads = await listAllLeadsForStrategy("s1");
    expect(leads).toHaveLength(230);
    expect(api).toHaveBeenCalledTimes(2);
    expect(api).toHaveBeenNthCalledWith(1, "/strategies/s1/leads?limit=200&offset=0");
    expect(api).toHaveBeenNthCalledWith(2, "/strategies/s1/leads?limit=200&offset=200");
  });

  it("stops on an empty page instead of looping forever", async () => {
    // A total that never quite matches the real count (deleted rows, a race)
    // must not turn into an infinite request loop.
    api
      .mockResolvedValueOnce(page(Array.from({ length: 200 }, (_, i) => ({ id: `l${i}` })), 1000, 0))
      .mockResolvedValueOnce(page([], 1000, 200));
    const leads = await listAllLeadsForStrategy("s1");
    expect(leads).toHaveLength(200);
    expect(api).toHaveBeenCalledTimes(2);
  });

  it("passes the status filter through to every page", async () => {
    api.mockResolvedValueOnce(page([{ id: "l1" }], 1, 0));
    await listAllLeadsForStrategy("s1", { status: "contacted" });
    expect(api).toHaveBeenCalledWith("/strategies/s1/leads?status=contacted&limit=200&offset=0");
  });
});
