/** The mailbox planner page, the feedback page and Admin > Product updates. */
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { beforeEach, describe, expect, it, vi } from "vitest";

const api = vi.hoisted(() => ({
  get: vi.fn(), post: vi.fn(), put: vi.fn(), patch: vi.fn(), delete: vi.fn(),
}));
vi.mock("@/lib/api/client", () => ({
  apiClient: api,
  api: (path: string, opts?: { method?: string; body?: unknown }) =>
    (opts?.method === "POST" ? api.post(path, opts.body) : api.get(path)),
}));
vi.mock("@/components/settings/SmtpAccountsCard", () => ({
  SmtpAccountsCard: () => <div>smtp card</div>,
}));

import MailboxesPage from "@/app/(app)/mailboxes/page";
import FeedbackPage from "@/app/(app)/feedback/page";
import AdminProductUpdatesPage from "@/app/(admin)/admin/product-updates/page";
import { countKinds } from "@/lib/api/mailboxPlan";

const quote = {
  capacity_by_week: [25, 50, 75, 100, 125], weekly_emails: 125, limited_by_plan: false,
  replaces_connected: false, monthly_price_cents: 1200, domains: 1, domain_price_cents: 2200,
};
const overview = {
  plan: { name: "Starter", can_send_email: true, weekly_emails: 560, recommended_mailboxes: 5,
    max_leads_per_strategy: 500, max_sequence_steps: 10 },
  sending_days: 5, warm_daily: 25, max_mailboxes: 50, mailboxes_per_domain: 3,
  domain_price_cents: 2200, saved: null, connected: [], quote,
  options: [
    { kind: "existing", label: "A mailbox I already have", note: "Free.", monthly_price_cents: 0 },
    { kind: "fresh", label: "New mailbox, not warmed", note: "Needs warm-up.", monthly_price_cents: 1200 },
    { kind: "prewarmed_8", label: "Pre-warmed", note: "Starts slowly.", monthly_price_cents: 2000 },
  ],
};
let answer: unknown = overview;

function show(page: React.ReactElement) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(<QueryClientProvider client={client}>{page}</QueryClientProvider>);
}

beforeEach(() => {
  Object.values(api).forEach((fn) => fn.mockReset());
  answer = overview;
  api.get.mockImplementation(async (path: string) => {
    if (path.startsWith("/smtp-accounts")) return [];
    if (path.startsWith("/mailbox-plan/quote")) return quote;
    return answer;
  });
});

describe("Mailboxes page", () => {
  it("asks for a name per mailbox and saves only once confirmed", async () => {
    api.put.mockResolvedValue({ ...overview, changed: true });
    show(<MailboxesPage />);
    fireEvent.change(await screen.findByLabelText(/how many more mailboxes/i),
      { target: { value: "2" } });
    fireEvent.change(screen.getByLabelText("Name on mailbox 1"), { target: { value: "Jane Smith" } });
    fireEvent.change(screen.getByLabelText("Name on mailbox 2"), { target: { value: "Tom Lee" } });
    fireEvent.change(screen.getAllByLabelText("Type")[1], { target: { value: "existing" } });
    const save = screen.getByRole("button", { name: "Save mailbox plan" });
    fireEvent.click(screen.getByRole("checkbox"));
    expect(save).toHaveProperty("disabled", true);      // an existing one needs its address
    fireEvent.change(screen.getByLabelText("Its email address"), { target: { value: "tom@example.com" } });
    fireEvent.click(save);
    await screen.findByText(/a summary is on its way/i);
    expect(api.put).toHaveBeenCalledWith("/mailbox-plan", {
      mailboxes: [
        { name: "Jane Smith", kind: "fresh", email: null },
        { name: "Tom Lee", kind: "existing", email: "tom@example.com" }],
      domain: null, names_confirmed: true,
    });
    await waitFor(() => expect(api.get).toHaveBeenCalledWith("/mailbox-plan/quote?fresh=1&existing=1"));
  });

  it("shows prices, the warm-up truth and that nothing is charged", async () => {
    answer = { ...overview, saved: { mailboxes: [{ name: "Jane", kind: "fresh", email: null }], domain: null, saved_at: "" } };
    show(<MailboxesPage />);
    await screen.findByText("$12 a month");
    screen.getByText(/does not warm up a mailbox/i);
    screen.getByText(/saving charges nothing/i);
  });

  it("offers no planner on a plan that cannot send email", async () => {
    answer = { ...overview, plan: { ...overview.plan, can_send_email: false } };
    show(<MailboxesPage />);
    await screen.findByText(/does not include sending email/i);
    expect(screen.queryByRole("button", { name: "Save mailbox plan" })).toBeNull();
  });

  it("does not count a planned mailbox that is already connected", () => {
    expect(countKinds([{ name: "a", kind: "existing", email: "A@example.com" },
      { name: "b", kind: "fresh", email: null }], [{ email: "a@example.com" }])).toEqual({ fresh: 1 });
  });
});

it("feedback is stored as a support ticket", async () => {
  api.post.mockResolvedValue({});
  show(<FeedbackPage />);
  fireEvent.click(screen.getByLabelText("Good"));
  fireEvent.change(screen.getByLabelText(/what works/i), { target: { value: "Lead research is fast." } });
  fireEvent.click(screen.getByRole("button", { name: "Send feedback" }));
  await screen.findByText("Thank you");
  expect(api.post).toHaveBeenCalledWith("/support/tickets",
    { subject: "Feedback: 4 of 5", body: "Lead research is fast." });
});

describe("Admin > Product updates", () => {
  beforeEach(() => {
    HTMLDialogElement.prototype.showModal = function () { this.open = true; };
    HTMLDialogElement.prototype.close = function () { this.open = false; };
    answer = { audience: 12, updates: [{ id: "u1", title: "Faster checks", changed_on: "2026-12-20",
      published_at: null, sent: 0, preview: "Hi," }] };
  });

  it("sends only after a confirmation that says how many people", async () => {
    api.post.mockResolvedValue({});
    show(<AdminProductUpdatesPage />);
    fireEvent.click(await screen.findByRole("button", { name: "Send to everyone" }));
    expect(api.post).not.toHaveBeenCalled();
    screen.getByText("Send to 12 people?");
    fireEvent.click(screen.getAllByRole("button", { name: "Send to everyone" }).at(-1)!);
    await waitFor(() => expect(api.post).toHaveBeenCalledWith("/admin/product-updates/u1/publish"));
  });

  it("keeps Save draft off while a comparison has no source", async () => {
    show(<AdminProductUpdatesPage />);
    await screen.findByText("Faster checks");
    for (const label of ["Title", "What changed", "What it affects",
      "Better than the last version", "Weaker than the last version"]) {
      fireEvent.change(screen.getByLabelText(label), { target: { value: "x" } });
    }
    fireEvent.change(screen.getByLabelText("Changed on"), { target: { value: "2026-12-20" } });
    const save = screen.getByRole("button", { name: "Save draft" });
    expect(save).toHaveProperty("disabled", false);
    fireEvent.change(screen.getByLabelText(/better than competitors/i), { target: { value: "Cheaper" } });
    expect(save).toHaveProperty("disabled", true);
  });
});
