import { describe, it, expect, vi, beforeEach } from "vitest";
import { renderHook, waitFor } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";

vi.mock("@/lib/api/client");
import { apiClient } from "@/lib/api/client";
import { useImportHistory } from "@/lib/api/hooks/useImportHistory";

describe("useImportHistory", () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it("should fetch import history on mount", async () => {
    const mockData = {
      data: {
        total: 1,
        items: [
          {
            import_id: "test-1",
            filename: "test.csv",
            status: "completed",
            total_rows: 100,
            valid_rows: 100,
            failed_rows: 0,
            created_leads: 100,
            created_at: "2024-01-01T00:00:00Z",
          },
        ],
      },
    };

    vi.mocked(apiClient.get).mockResolvedValue(mockData);

    const queryClient = new QueryClient({
      defaultOptions: { queries: { retry: false } },
    });
    const wrapper = ({ children }: { children: React.ReactNode }) => (
      <QueryClientProvider client={queryClient}>{children}</QueryClientProvider>
    );

    const { result } = renderHook(() => useImportHistory(), { wrapper });

    await waitFor(() => {
      expect(result.current.isLoading).toBe(false);
    });

    expect(result.current.data).toBeDefined();
    expect(Array.isArray(result.current.data?.items)).toBe(true);
    expect(result.current.data?.items).toHaveLength(1);
  });
});
