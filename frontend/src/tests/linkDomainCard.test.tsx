/** Settings > Integrations > Link domain. */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

const api = vi.hoisted(() => ({ get: vi.fn(), post: vi.fn(), put: vi.fn(), patch: vi.fn(), delete: vi.fn() }));
vi.mock("@/lib/api/client", () => ({ apiClient: api, api: vi.fn() }));

import { LinkDomainCard } from "@/components/settings/LinkDomainCard";

const base = { id: null, sending_domain: "example.com", link_host: null, status: "not_set",
  links_use: "api.example.org", mismatch: true, mailboxes: 2, verified_at: null, last_checked_at: null,
  last_error: null, proof_needed: false, txt_name: "_vectorae.example.com", txt_value: "vectorae-domain-verify=abc123" };
const saved = { ...base, id: "d1", link_host: "links.example.com", status: "pending" };
const show = (items: object[], cname_target: string | null = "api.example.org") => {
  api.get.mockResolvedValue({ cname_target, items });
  render(<QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
    <LinkDomainCard /></QueryClientProvider>);
};
const WARNING = /Your links point to api\.example\.org while your mail comes from example\.com\./;

beforeEach(() => { Object.values(api).forEach((fn) => fn.mockReset()); });

describe("Link domain", () => {
  it("warns about a mismatch, then gives the record and the hosting step", async () => {
    show([base]);
    expect(await screen.findByText(WARNING)).toBeInTheDocument();
    expect(screen.queryByText("CNAME")).toBeNull();
    api.put.mockResolvedValue(saved);
    fireEvent.click(screen.getByRole("button", { name: "Save address" }));
    await screen.findByText("CNAME");
    expect(api.put).toHaveBeenCalledWith("/link-domains",
      { sending_domain: "example.com", link_host: "links.example.com" });
    expect(screen.getByText(/add links\.example\.com as a custom domain/)).toBeInTheDocument();
    const writeText = vi.fn().mockResolvedValue(undefined);
    Object.defineProperty(navigator, "clipboard", { value: { writeText }, configurable: true });
    fireEvent.click(screen.getByRole("button", { name: "Copy points to" }));
    await screen.findByText("Copied");
    expect(writeText).toHaveBeenCalledWith("api.example.org");
  });

  it("shows why a check failed, and says when it works", async () => {
    show([saved]);
    api.post.mockResolvedValueOnce({ ...saved, status: "failed", last_error: "links.example.com did not answer" });
    fireEvent.click(await screen.findByRole("button", { name: "Verify links.example.com" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("links.example.com did not answer");
    expect(screen.getByText("Check failed")).toBeInTheDocument();
    expect(screen.queryByText(/It works/)).toBeNull();
    api.post.mockResolvedValueOnce({ ...saved, status: "verified", mismatch: false, links_use: "links.example.com" });
    fireEvent.click(screen.getByRole("button", { name: "Verify links.example.com" }));
    await screen.findByText(/It works/);
    expect(api.post).toHaveBeenLastCalledWith("/link-domains/d1/verify");
    expect(screen.queryByText(WARNING)).toBeNull();
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("asks for the record that shows whose domain it is, only when it is needed", async () => {
    show([saved]);
    await screen.findByText("CNAME");
    expect(screen.queryByText("TXT")).toBeNull();
    api.post.mockResolvedValueOnce({ ...saved, status: "failed", proof_needed: true,
      last_error: "nothing shows yet that example.com is yours" });
    fireEvent.click(screen.getByRole("button", { name: "Verify links.example.com" }));
    expect(await screen.findByText("TXT")).toBeInTheDocument();
    expect(screen.getByText("_vectorae.example.com")).toBeInTheDocument();
    expect(screen.getByText("vectorae-domain-verify=abc123")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Copy TXT value" })).toBeInTheDocument();
    api.post.mockResolvedValueOnce({ ...saved, status: "verified", mismatch: false });
    fireEvent.click(screen.getByRole("button", { name: "Verify links.example.com" }));
    await screen.findByText(/It works/);
    expect(screen.queryByText("TXT")).toBeNull();
  });

  it("does not claim all is well when the answer never came", async () => {
    api.get.mockRejectedValue(new Error("Not available."));
    render(<QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <LinkDomainCard /></QueryClientProvider>);
    expect(await screen.findByRole("alert")).toHaveTextContent("Not available.");
    expect(screen.queryByText(/No mailbox on a domain/)).toBeNull();
  });

  it("keeps a refused address on screen, and asks before it stops using one", async () => {
    show([saved]);
    const field = await screen.findByLabelText("Address for your links");
    api.put.mockRejectedValue(new Error("The link host must be a name inside example.com."));
    fireEvent.change(field, { target: { value: "links.other.example" } });
    fireEvent.click(screen.getByRole("button", { name: "Save address" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("must be a name inside example.com");
    expect(field).toHaveValue("links.other.example");
    HTMLDialogElement.prototype.showModal = function showModal() { this.open = true; };
    fireEvent.change(field, { target: { value: "links.example.com" } });
    fireEvent.click(screen.getByRole("button", { name: "Stop using links.example.com" }));
    expect(api.delete).not.toHaveBeenCalled();
    api.delete.mockResolvedValue(undefined);
    fireEvent.click(screen.getByRole("button", { name: "Stop using it" }));
    await waitFor(() => expect(api.delete).toHaveBeenCalledWith("/link-domains/d1"));
  });
});
