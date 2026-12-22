import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { StatusBoard } from "@/components/status/StatusBoard";
import { parseIncidents } from "@/lib/statusBoard";
import { validateIncident } from "@/lib/statusIncidents";

const ROW = {
  component: "background-processing", status: "major_outage",
  started_at: "2026-12-22T20:05:00Z", resolved_at: "2026-12-22T20:25:00Z",
};

describe("recorded incidents", () => {
  it("become valid incidents and bad rows are skipped", () => {
    const list = parseIncidents([ROW, { ...ROW, component: "nope" }, { ...ROW, started_at: "x" }, null]);
    expect(list).toHaveLength(1);
    expect(validateIncident(list[0], new Date("2027-01-01T00:00:00Z"))).toEqual([]);
    expect(list[0].updates[1].text).toBe("Back to normal after about 20 minutes.");
    expect(parseIncidents(undefined)).toEqual([]);
  });

  it("are listed under Past incidents", async () => {
    const body = JSON.stringify({
      components: [{ id: "api", name: "API", status: "operational" }], incidents: [ROW],
    });
    render(<StatusBoard endpoint="https://api.example.com/status/public"
                        fetchImpl={async () => new Response(body, { status: 200 })} />);
    expect(await screen.findByText("Background processing: outage")).toBeInTheDocument();
    expect(screen.queryByText("No incidents reported.")).not.toBeInTheDocument();
  });
});
