import { describe, it, expect, vi } from "vitest";
import { render, screen, fireEvent, waitFor } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { BulkImportPanel } from "@/components/strategy/BulkImportPanel";
import * as bulkImportAPI from "@/lib/api/bulkImport";

vi.mock("@/lib/api/bulkImport");
vi.mock("sonner");
vi.mock("@/lib/api/hooks/useImportHistory", () => ({
  useImportHistory: () => ({ data: { total: 0, items: [] }, isLoading: false }),
}));

function renderPanel(onImportSuccess = vi.fn()) {
  const queryClient = new QueryClient();
  render(
    <QueryClientProvider client={queryClient}>
      <BulkImportPanel onImportSuccess={onImportSuccess} />
    </QueryClientProvider>
  );
  return onImportSuccess;
}

describe("BulkImportPanel", () => {
  it("should render import button and open dialog on click", async () => {
    renderPanel();

    const button = screen.getByRole("button", { name: /bulk import/i });
    expect(button).toBeInTheDocument();

    fireEvent.click(button);

    await waitFor(() => {
      expect(screen.getByText(/drag and drop/i)).toBeInTheDocument();
    });
  });

  it("should call onImportSuccess callback after successful import", async () => {
    vi.mocked(bulkImportAPI.uploadBulkImport).mockResolvedValue({
      import_id: "123",
      status: "ready_for_preview",
      filename: "test.csv",
      validation_complete: true,
    } as never);
    vi.mocked(bulkImportAPI.getPreview).mockResolvedValue({
      import_id: "123",
      total_rows: 1,
      valid_rows: 1,
      invalid_rows: 0,
      rows: [],
    } as never);
    vi.mocked(bulkImportAPI.confirmImport).mockResolvedValue({
      import_id: "123",
      status: "processing",
      filename: "test.csv",
    } as never);

    const onImportSuccess = renderPanel();

    fireEvent.click(screen.getByRole("button", { name: /bulk import/i }));

    const input = await waitFor(() => {
      const el = document.getElementById("file-input");
      expect(el).not.toBeNull();
      return el as HTMLInputElement;
    });
    fireEvent.change(input, {
      target: { files: [new File(["a,b"], "test.csv", { type: "text/csv" })] },
    });
    fireEvent.click(screen.getByRole("button", { name: /upload & validate/i }));
    fireEvent.click(await screen.findByRole("button", { name: /confirm & import/i }));

    await waitFor(() => {
      expect(onImportSuccess).toHaveBeenCalledTimes(1);
    });
  });
});
