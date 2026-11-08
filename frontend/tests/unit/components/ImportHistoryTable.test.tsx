import { describe, it, expect } from "vitest";
import { render, screen } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { ImportHistoryTable } from "@/components/bulk-import/ImportHistoryTable";

describe("ImportHistoryTable", () => {
  it("should render import history items", () => {
    const mockItems = [
      {
        import_id: "123",
        filename: "leads.csv",
        status: "completed",
        total_rows: 100,
        valid_rows: 100,
        failed_rows: 0,
        created_leads: 100,
        created_at: "2024-01-01T00:00:00Z",
      },
    ];

    const queryClient = new QueryClient();
    render(
      <QueryClientProvider client={queryClient}>
        <ImportHistoryTable items={mockItems} isLoading={false} />
      </QueryClientProvider>
    );

    expect(screen.getByText("leads.csv")).toBeInTheDocument();
    expect(screen.getByText("completed")).toBeInTheDocument();
    expect(screen.getAllByText("100").length).toBeGreaterThan(0);
  });

  it("should render empty state", () => {
    render(<ImportHistoryTable items={[]} />);
    expect(screen.getByText("No import history yet")).toBeInTheDocument();
  });
});
