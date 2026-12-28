/** The Why page: every count is the server's, a failed request never reads as
 *  zero, and a notice is always counted before it can be saved. */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { beforeAll, beforeEach, describe, expect, it, vi } from "vitest";

const api = vi.hoisted(() => ({ get: vi.fn(), post: vi.fn(), put: vi.fn(), patch: vi.fn(), delete: vi.fn() }));
const toast = vi.hoisted(() => vi.fn());
vi.mock("@/lib/api/client", () => ({ apiClient: api, api: vi.fn() }));
vi.mock("@/components/ui/toast", () => ({ useToast: () => toast }));

import { NAV } from "@/components/shell/nav";
import { WhyPage } from "@/components/why/WhyPage";

const reason = (code: string, count: number, extra = {}) => ({
  code, title: `Title ${code}`, explanation: `Because ${code}`, fix: null, count, ...extra });
const row = (i: number, extra = {}) => ({
  message_id: `m${i}`, lead_id: `l${i}`, name: `Person ${i}`, company: "Acme", email: `p${i}@example.com`,
  subject: "Hello", when: "2026-12-20T10:00:00Z", notice_id: null, status: "bounced", reason: "bounce_bad_address",
  reason_title: "t", detail: null, ...extra });
const candidate = (i: number) => ({ ...row(i), status: "sent", mailbox: { label: "sales@example.com" } });
const page = (total: number, make: (i: number) => object, url: string) => {
  const q = new URL(url, "http://x").searchParams;
  const limit = Number(q.get("limit")), offset = Number(q.get("offset"));
  return { total, limit, offset,
    items: Array.from({ length: Math.max(0, Math.min(limit, total - offset)) }, (_, i) => make(offset + i)) };
};
const NOTICE = { id: "n1", title: "Blocked by Microsoft", note: "They <b>refused</b> us.", cause: "sender_blocked",
  count: 87, created_at: "", updated_at: "" };

let report: object;
let notices: object[];
let answer: (path: string) => unknown;

function show() {
  render(<QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
    <WhyPage /></QueryClientProvider>);
}
const section = async (name: string) =>
  within((await screen.findByRole("heading", { level: 2, name })).closest("section")!);
const itemCalls = () => api.get.mock.calls.map(([p]) => p as string).filter((p) => p.startsWith("/why/items"));

beforeAll(() => {
  HTMLDialogElement.prototype.showModal = function showModal() { this.open = true; };
  HTMLDialogElement.prototype.close = function close() { this.open = false; };
});
beforeEach(() => {
  [...Object.values(api), toast].forEach((fn) => fn.mockReset());
  notices = [];
  report = {
    window: { days: 30, from: null, to: "" }, unexplained_total: 0, notices: [],
    groups: [
      { key: "bounced", total: 62, reasons: [
        reason("bounce_bad_address", 60, { fix: "Check the address." }), reason("bounce_unspecified", 2)] },
      { key: "unsent", total: 0, reasons: [] },
      { key: "dropped", total: 0, reasons: [] },
      { key: "unsubscribed", total: 31, reasons: [
        reason("human", 2), reason("click_confirm", 1), reason("no_script", 1), reason("mail_app", 3), reason("reply", 5), reason("automation_suspected", 2),
        reason("unverified_scanner", 10), reason("unverified", 6), reason("call", 1)] },
      { key: "unsubscribe_attempts", total: 1, reasons: [reason("automation_blocked", 1)] },
    ],
  };
  answer = () => undefined;
  api.get.mockImplementation(async (path: string) => {
    const special = answer(path);
    if (special !== undefined) return special;
    if (path.startsWith("/why?")) return report;
    if (path.startsWith("/delivery-notices/candidates")) return page(87, candidate, path);
    if (path.startsWith("/delivery-notices?")) return page(notices.length, (i) => notices[i], path);
    if (path.includes("group=unsubscribe_attempts")) return page(1, (i) => row(i, { message_id: null }), path);
    return page(60, row, path);
  });
  api.post.mockImplementation(async (_path: string, body: { dry_run: boolean; message_ids?: string[] }) => {
    const n = body.message_ids?.length ?? 87;
    return { dry_run: body.dry_run, count: n, matched: n, already_covered: 0,
      message: `${n} ${n === 1 ? "email" : "emails"} ${body.dry_run ? "would be " : ""}added.`,
      sample: [candidate(1)], notice: body.dry_run ? null : NOTICE };
  });
});

const write = (title: string, note: string) => {
  fireEvent.change(screen.getByLabelText("Title"), { target: { value: title } });
  fireEvent.change(screen.getByLabelText("What happened"), { target: { value: note } });
};

describe("the counts", () => {
  it("is in the menu with a few words of explanation", () => {
    expect(NAV.find((n) => n.href === "/why")).toMatchObject({ label: "Why", hint: expect.any(String) });
  });

  it("shows each total and each reason with what it means and what to do", async () => {
    show();
    const bounced = await section("Bounced");
    expect(bounced.getByText("62")).toBeInTheDocument();
    expect(bounced.getByText("60")).toBeInTheDocument();
    expect(bounced.getByText("Because bounce_bad_address")).toBeInTheDocument();
    expect(bounced.getByText(/Check the address\./)).toBeInTheDocument();
    expect((await section("Not sent")).getByText("None in the last 30 days.")).toBeInTheDocument();
  });

  it("splits unsubscribes by who asked, and the split adds up", async () => {
    show();
    const who = within((await section("Unsubscribed")).getByLabelText("Who unsubscribed"));
    const read = (label: string) => Number(who.getByText(label).nextElementSibling!.textContent);
    const parts = { "A person, on the page": 4, "Mail app button": 3, "In a reply": 5, "Suspected AI or bot": 2,
      "From before checks existed": 16, "On a call, by your team, or another way": 1 };
    for (const [label, n] of Object.entries(parts)) expect(read(label)).toBe(n);
    expect(Object.values(parts).reduce((a, b) => a + b)).toBe(31);
  });

  it("says a failed request failed, and shows no zero", async () => {
    answer = (path) => { if (path.startsWith("/why?")) throw new Error("The report is not available."); return undefined; };
    show();
    expect(await screen.findByRole("alert")).toHaveTextContent("The report is not available.");
    expect(screen.queryByText("0")).toBeNull();
    expect(screen.queryByText(/^None/)).toBeNull();
    answer = () => undefined;
    fireEvent.click(screen.getByRole("button", { name: "Try again" }));
    await section("Bounced");
  });

  it("asks again for another period, and shows no old number while it waits", async () => {
    show();
    await section("Bounced");
    answer = (path) => (path === "/why?days=all" ? new Promise(() => undefined) : undefined);
    fireEvent.click(screen.getByRole("radio", { name: "All time" }));
    await screen.findByLabelText("Loading");
    expect(screen.queryByText("62")).toBeNull();
  });

  it("pages through a reason with the real total", async () => {
    show();
    fireEvent.click(await screen.findByRole("button", { name: "Show 60 emails: Title bounce_bad_address" }));
    await screen.findByText("1 to 25 of 60 emails");
    fireEvent.click(screen.getByRole("button", { name: /^Next page/ }));
    await screen.findByText("26 to 50 of 60 emails");
    expect(itemCalls().at(-1)).toBe(
      "/why/items?group=bounced&reason=bounce_bad_address&days=30&limit=25&offset=25");
  });
});

describe("a notice", () => {
  it("for one email is counted first, then saved", async () => {
    show();
    fireEvent.click(await screen.findByRole("button", { name: "Show 60 emails: Title bounce_bad_address" }));
    fireEvent.click(await screen.findByRole("button", { name: "Add a notice for the email to Person 3" }));
    fireEvent.click(screen.getByRole("button", { name: "Count the emails first" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Write a short title.");
    expect(api.post).not.toHaveBeenCalled();
    write("Blocked", "Microsoft refused us.");
    fireEvent.click(screen.getByRole("button", { name: "Count the emails first" }));
    await screen.findByText("1 email would be added.");
    const text = { title: "Blocked", note: "Microsoft refused us.", cause: "sender_blocked", message_ids: ["m3"] };
    expect(api.post.mock.calls).toEqual([["/delivery-notices", { ...text, dry_run: true }]]);
    fireEvent.click(screen.getByRole("button", { name: "Save notice for 1 email" }));
    await waitFor(() => expect(toast).toHaveBeenCalledWith("1 email added.", "success"));
    expect(api.post).toHaveBeenLastCalledWith("/delivery-notices", { ...text, dry_run: false });
  });

  it("is offered only for an email the server would accept", async () => {
    const states = ["failed", "cancelled", "scheduled", "rejected_downstream", "awaiting_review"];
    report = { ...report, groups: [{ key: "unsent", total: 5, reasons: [reason("overdue", 5)] }] };
    answer = (path) => (path.includes("group=unsent") ? page(5, (i) => row(i, { status: states[i] }), path) : undefined);
    show();
    fireEvent.click(await screen.findByRole("button", { name: "Show 5 messages: Title overdue" }));
    await screen.findByText("1 to 5 of 5 messages");
    const names = (role: string, name: RegExp) => screen.getAllByRole(role, { name }).map((e) => e.getAttribute("aria-label"));
    expect(names("button", /^Add a notice for the email/)).toEqual(
      ["Add a notice for the email to Person 0", "Add a notice for the email to Person 3"]);
    expect(names("checkbox", /^Tick the email/)).toEqual(
      ["Tick the email to Person 0: Hello", "Tick the email to Person 3: Hello"]);
    expect(screen.getByLabelText(/Tick all 2 on this page/)).toBeInTheDocument();
  });

  it("covers the ticked rows, kept while moving between pages", async () => {
    show();
    fireEvent.click(await screen.findByRole("button", { name: "Show 60 emails: Title bounce_bad_address" }));
    fireEvent.click(await screen.findByRole("checkbox", { name: /email to Person 2:/ }));
    fireEvent.click(screen.getByRole("button", { name: /^Next page/ }));
    fireEvent.click(await screen.findByRole("checkbox", { name: /email to Person 30:/ }));
    expect(screen.getByText("2 emails ticked")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Add a notice for them" }));
    write("Blocked", "Refused.");
    fireEvent.click(screen.getByRole("button", { name: "Count the emails first" }));
    await screen.findByText("2 emails would be added.");
    expect(api.post.mock.calls[0][1].message_ids).toEqual(["m2", "m30"]);
  });

  it("covers a group chosen by filter, and a changed text must be counted again", async () => {
    show();
    const box = await section("Notices");
    fireEvent.click(box.getByRole("button", { name: "Add a notice" }));
    fireEvent.change(box.getByLabelText("Sent from"), { target: { value: "microsoft" } });
    fireEvent.change(box.getByLabelText("First day"), { target: { value: "2026-12-01" } });
    fireEvent.change(box.getByLabelText("Last day"), { target: { value: "2026-12-20" } });
    fireEvent.click(box.getByLabelText("Marked as sent"));
    fireEvent.click(box.getByRole("button", { name: "Show emails" }));
    await box.findByText("87 emails match");
    fireEvent.click(box.getByRole("button", { name: "Add a notice for every match" }));
    write("Blocked", "Refused.");
    fireEvent.click(screen.getByRole("button", { name: "Count the emails first" }));
    await screen.findByText("87 emails would be added.");
    expect(within(screen.getByLabelText("Sample of the emails")).getByText("Person 1")).toBeInTheDocument();
    write("Blocked", "Refused for five days.");
    expect(screen.queryByRole("button", { name: /^Save notice/ })).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Count the emails first" }));
    fireEvent.click(await screen.findByRole("button", { name: "Save notice for 87 emails" }));
    await waitFor(() => expect(toast).toHaveBeenCalledWith("87 emails added.", "success"));
    expect(api.post.mock.calls.map(([, body]) => body.dry_run)).toEqual([true, true, false]);
    expect(api.post.mock.calls[2][1].filter).toEqual({
      sending_host_contains: "microsoft", sent_from: "2026-12-01", sent_to: "2026-12-20",
      statuses: ["bounced", "rejected_downstream", "failed", "sent"] });
  });

  it("cannot be saved when nothing would be added, and a refusal stays on screen", async () => {
    show();
    fireEvent.click(await screen.findByRole("button", { name: "Show 60 emails: Title bounce_bad_address" }));
    fireEvent.click(await screen.findByRole("button", { name: "Add a notice for the email to Person 3" }));
    write("Blocked", "Refused.");
    api.post.mockResolvedValueOnce({ count: 0, message: "Nothing was added.", sample: [], notice: null });
    fireEvent.click(screen.getByRole("button", { name: "Count the emails first" }));
    await screen.findByText("Nothing was added.");
    expect(screen.getByRole("button", { name: "Count the emails first" })).toBeDisabled();
    write("Blocked", "Refused again.");
    api.post.mockRejectedValueOnce(new Error("One of these is still waiting."));
    fireEvent.click(screen.getByRole("button", { name: "Count the emails first" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("One of these is still waiting.");
  });

  it("is counted apart, shown as text, and can be edited, emptied and deleted", async () => {
    notices = [NOTICE];
    report = { ...report, notices: [{ ...NOTICE, count: 12 }] };
    show();
    const box = await section("Notices");
    await box.findByText("87 emails");
    expect(box.getByText("12")).toBeInTheDocument();
    expect(box.getByText(/12 of them in the last 30 days/)).toBeInTheDocument();
    expect(box.getByText("They <b>refused</b> us.")).toBeInTheDocument();
    expect(box.getByText(/does not send anything again, and it does not change your safety limits/)).toBeInTheDocument();
    api.patch.mockResolvedValue(NOTICE);
    fireEvent.click(box.getByRole("button", { name: "Edit: Blocked by Microsoft" }));
    fireEvent.change(screen.getByLabelText("Title"), { target: { value: "Blocked" } });
    fireEvent.click(screen.getByRole("button", { name: "Save changes" }));
    await waitFor(() => expect(api.patch).toHaveBeenCalledWith("/delivery-notices/n1",
      { title: "Blocked", note: NOTICE.note, cause: "sender_blocked" }));
    api.delete.mockResolvedValue({});
    fireEvent.click(await box.findByRole("button", { name: "Show emails: Blocked by Microsoft" }));
    fireEvent.click(await box.findByRole("button", { name: "Remove the email to Person 0 from this notice" }));
    expect(api.delete).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "Remove email" }));
    await waitFor(() => expect(api.delete).toHaveBeenCalledWith("/delivery-notices/n1/messages/m0"));
    fireEvent.click(await box.findByRole("button", { name: "Delete: Blocked by Microsoft" }));
    fireEvent.click(screen.getByRole("button", { name: "Delete notice" }));
    await waitFor(() => expect(api.delete).toHaveBeenLastCalledWith("/delivery-notices/n1"));
  });
});

describe("a blocked attempt", () => {
  it("unsubscribes the person only after a confirmation", async () => {
    show();
    fireEvent.click(await screen.findByRole("button", { name: "Show 1 person: Title automation_blocked" }));
    fireEvent.click(await screen.findByRole("button", { name: "Unsubscribe this person: Person 0" }));
    expect(api.post).not.toHaveBeenCalled();
    api.post.mockRejectedValueOnce(new Error("Your role is read-only."));
    fireEvent.click(screen.getByRole("button", { name: "Unsubscribe" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Your role is read-only.");
    api.post.mockResolvedValueOnce({ already_unsubscribed: false });
    fireEvent.click(screen.getByRole("button", { name: "Unsubscribe" }));
    await waitFor(() => expect(toast).toHaveBeenCalledWith("Person 0 is unsubscribed.", "success"));
    expect(api.post).toHaveBeenLastCalledWith("/why/unsubscribe-attempts/l0/honour");
  });
});
