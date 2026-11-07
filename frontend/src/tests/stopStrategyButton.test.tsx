import { describe, expect, it, vi, beforeEach } from "vitest";
import { render, screen, fireEvent, waitFor } from "@testing-library/react";

const campaign = { current: { campaign_state: "active" } as { campaign_state: string } | undefined };
const api = { pause: vi.fn(), resume: vi.fn(), stop: vi.fn() };

vi.mock("@tanstack/react-query", () => ({
  useQueryClient: () => ({ invalidateQueries: vi.fn() }),
}));
vi.mock("@/lib/api/hooks", () => ({
  useCampaign: () => ({ data: campaign.current }),
}));
vi.mock("@/lib/api/campaigns", () => ({
  pauseCampaign: (...a: unknown[]) => api.pause(...a),
  resumeCampaign: (...a: unknown[]) => api.resume(...a),
  stopCampaign: (...a: unknown[]) => api.stop(...a),
}));

import { StopStrategyButton } from "@/components/strategy/StopStrategyButton";

beforeEach(() => {
  Object.values(api).forEach(f => { f.mockReset(); f.mockResolvedValue({}); });
});

describe("StopStrategyButton", () => {
  it("pauses temporarily when active", async () => {
    campaign.current = { campaign_state: "active" };
    render(<StopStrategyButton strategyId="s1" />);
    fireEvent.click(screen.getByRole("button", { name: /stop temporarily/i }));
    await waitFor(() => expect(api.pause).toHaveBeenCalledWith("s1"));
  });

  it("offers resume when paused", async () => {
    campaign.current = { campaign_state: "paused_manual" };
    render(<StopStrategyButton strategyId="s1" />);
    fireEvent.click(screen.getByRole("button", { name: /resume/i }));
    await waitFor(() => expect(api.resume).toHaveBeenCalledWith("s1"));
  });

  it("stops permanently only after confirmation", async () => {
    campaign.current = { campaign_state: "active" };
    const confirm = vi.spyOn(window, "confirm").mockReturnValueOnce(false);
    render(<StopStrategyButton strategyId="s1" />);
    fireEvent.click(screen.getByRole("button", { name: /stop permanently/i }));
    expect(api.stop).not.toHaveBeenCalled();
    confirm.mockReturnValueOnce(true);
    fireEvent.click(screen.getByRole("button", { name: /stop permanently/i }));
    await waitFor(() => expect(api.stop).toHaveBeenCalledWith("s1"));
  });

  it("when stopped, offers no pause or resume and disables stop", () => {
    campaign.current = { campaign_state: "stopped" };
    render(<StopStrategyButton strategyId="s1" />);
    expect(screen.queryByRole("button", { name: /stop temporarily|resume/i })).toBeNull();
    expect(screen.getByRole("button", { name: /stopped permanently/i })).toBeDisabled();
  });
});
