/** The interface templates (docs/features/ui-templates.md). */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { readFileSync } from "node:fs";
import { beforeEach, describe, expect, it, vi } from "vitest";

const api = vi.hoisted(() => vi.fn());
const toast = vi.hoisted(() => vi.fn());
vi.mock("@/lib/api/client", async (original) => ({ ...(await original<object>()), api, restoreSession: async () => true }));
vi.mock("@/components/ui/toast", () => ({ useToast: () => toast }));
vi.mock("next/navigation", () => ({ usePathname: () => "/leads/", useRouter: () => ({ push: vi.fn(), replace: vi.fn() }) }));
vi.mock("@/components/campaigns/SendApprovalBanner", () => ({ SendApprovalBanner: () => <p>send approval banner</p> }));
vi.mock("@/components/calls/LiveCallBanner", () => ({ LiveCallBanner: () => <p>live call banner</p> }));
vi.mock("@/components/support/ChatWidget", () => ({ ChatWidget: () => <p>support chat</p> }));
vi.mock("@/components/shell/WorkspaceSwitcher", () => ({ WorkspaceSwitcher: () => <p>workspace switcher</p> }));

import { NAV } from "@/components/shell/nav";
import { UiTemplateCard } from "@/components/settings/UiTemplateCard";
import { TABS, mainPageAt, moreGroups, sectionOf } from "@/components/templates/pages";
import { TemplateShell } from "@/components/templates/TemplateShell";
import { TemplateHome } from "@/components/templates/home/TemplateHome";
import { inLine, needsTitle } from "@/components/templates/useNeeds";
import { readQuestion } from "@/components/templates/home/ask";
import { hoursFor, weekDays } from "@/components/templates/home/HomeC";
import { leadState } from "@/components/templates/home/states";
import type { PendingItem } from "@/lib/api/pending";
import { SESSION_ENDED_EVENT } from "@/lib/sessionEvents";
import { UI_TEMPLATES, UI_TEMPLATE_OPTIONS, chooseUiTemplate, showUiTemplate, syncUiTemplate, uiTemplate } from "@/lib/uiTemplate";

const wrap = (ui: React.ReactNode) =>
  render(<QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>{ui}</QueryClientProvider>);
const item = (id: string, extra: Partial<PendingItem> = {}): PendingItem => ({
  id, category: "send_review", title: `Item ${id}`, detail: "", description: "", created_at: null,
  action_url: "/send-reviews", approve: null, ...extra,
});

beforeEach(() => {
  localStorage.clear();
  api.mockReset().mockResolvedValue({});
  toast.mockReset();
});

describe("the choice", () => {
  it("is the original interface until somebody chooses", () => {
    expect(uiTemplate()).toBe("classic");
    localStorage.setItem("vectorae.ui_template", "nonsense");
    expect(uiTemplate()).toBe("classic");
  });

  it("offers every template, with the names the server accepts", () => {
    expect(UI_TEMPLATE_OPTIONS.map((o) => o.value)).toEqual([...UI_TEMPLATES]);
    const server = readFileSync("../app/api/auth.py", "utf8").match(/UI_TEMPLATES = \((.*?)\)/)![1];
    expect(JSON.parse(`[${server}]`)).toEqual([...UI_TEMPLATES]);
  });

  it("is saved to the account, and put back when the save fails", async () => {
    await chooseUiTemplate("d");
    expect(api).toHaveBeenCalledWith("/me/theme/template", { method: "PUT", body: { template: "d" } });
    api.mockRejectedValueOnce(new Error("no"));
    await expect(chooseUiTemplate("f")).rejects.toThrow("no");
    expect(uiTemplate()).toBe("d");
  });

  it("follows the account, but never undoes a choice made while asking", async () => {
    api.mockResolvedValue({ theme: { ui_template: "g" } });
    await syncUiTemplate();
    expect(uiTemplate()).toBe("g");
    const asking = syncUiTemplate();
    showUiTemplate("b");
    await asking;
    expect(uiTemplate()).toBe("b");
  });

  it("is forgotten when the session ends", () => {
    showUiTemplate("e");
    window.dispatchEvent(new Event(SESSION_ENDED_EVENT));
    expect(uiTemplate()).toBe("classic");
  });
});

describe("the picker in Settings", () => {
  it("switches at once and says so when the save fails", async () => {
    render(<UiTemplateCard />);
    expect(screen.getAllByRole("radio")).toHaveLength(9);
    fireEvent.click(screen.getByRole("radio", { name: "Aurora" }));
    await waitFor(() => expect(screen.getByRole("radio", { name: "Aurora" })).toBeChecked());
    api.mockRejectedValueOnce(new Error("Not saved."));
    fireEvent.click(screen.getByRole("radio", { name: "Orbit" }));
    await waitFor(() => expect(toast).toHaveBeenCalledWith("Not saved.", "error"));
    expect(screen.getByRole("radio", { name: "Aurora" })).toBeChecked();
  });
});

describe("the menu", () => {
  it("reaches every page of the app", () => {
    const reachable = new Set([...TABS.map((t) => t.href), ...moreGroups().flatMap((g) => g.items.map((i) => i.href))]);
    expect(NAV.filter((n) => !reachable.has(n.href))).toEqual([]);
    expect(moreGroups().map((g) => g.title)).not.toContain("Other");
  });

  it("knows a main page from a page under it", () => {
    expect(mainPageAt("/leads/")?.pose).toBe("people");
    expect(mainPageAt("/leads/detail/")).toBeUndefined();
    expect(sectionOf("/leads/detail/")?.pose).toBe("people");
    expect(sectionOf("/analytics")).toBeUndefined();
  });

  it.each(["a", "b", "c", "d"] as const)("%s keeps everything the classic frame carries", (template) => {
    const signOut = vi.fn();
    const view = wrap(<TemplateShell template={template} nav={NAV.filter((n) => n.href !== "/crm")} mark={<i />} onSignOut={signOut}><p>the page</p></TemplateShell>);
    for (const text of ["the page", "send approval banner", "live call banner", "support chat"]) expect(screen.getByText(text)).toBeInTheDocument();
    expect(document.documentElement.dataset.ui).toBe(template);
    expect(screen.getByRole("heading", { level: 1, name: "People" })).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "More pages" }));
    const more = within(screen.getByRole("navigation", { name: "More pages" }));
    expect(more.getByText("workspace switcher")).toBeInTheDocument();
    expect(more.queryByRole("link", { name: "CRM" })).toBeNull(); // hidden in Settings
    fireEvent.click(more.getByRole("button", { name: "Log out" }));
    expect(signOut).toHaveBeenCalledOnce();
    view.unmount();
    expect(document.documentElement.dataset.ui).toBeUndefined();
  });
});

describe("the home screens", () => {
  const pending = (items: PendingItem[]) => api.mockImplementation(async (path: string) =>
    (path === "/pending" ? { items, categories: [], summary: { total: items.length, by_category: {} } }
      : path.startsWith("/meetings") ? [] : { campaigns: [] }));

  it("approves through the route the server named, and shows a refusal", async () => {
    const approve = { method: "POST", path: "/send-reviews/1/approve", body: {} };
    pending([item("1", { approve })]);
    wrap(<TemplateHome template="a" />);
    fireEvent.click(await screen.findByRole("button", { name: "Approve: Item 1" }));
    await waitFor(() => expect(api).toHaveBeenCalledWith(approve.path, { method: "POST", body: {} }));
    api.mockRejectedValueOnce(new Error("Already decided."));
    fireEvent.click(await screen.findByRole("button", { name: "Approve: Item 1" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Already decided.");
  });

  it("offers no approve button when the server names no route", async () => {
    pending([item("1", { category: "linkedin_task", approve_blocked: "You send this yourself." })]);
    wrap(<TemplateHome template="a" />);
    expect(await screen.findByText("You send this yourself.")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Approve/ })).toBeNull();
    expect(screen.getByRole("link", { name: "Open LinkedIn tasks" })).toBeInTheDocument();
  });

  it("never says all clear when the list could not be loaded", async () => {
    api.mockRejectedValue(new Error("down"));
    wrap(<TemplateHome template="d" />);
    expect(await screen.findByRole("alert")).toHaveTextContent("could not be loaded");
    expect(screen.queryByText("All clear")).toBeNull();
  });

  it("puts a later item at the back, not away", () => {
    expect(inLine([item("1"), item("2"), item("3")], ["1", "2"]).map((i) => i.id)).toEqual(["3", "1", "2"]);
    expect([0, 1, 4].map(needsTitle)).toEqual(["All clear", "1 thing needs you", "4 things need you"]);
  });

  it("reads questions without a model, and treats the rest as a name", () => {
    const kind = (q: string) => readQuestion(q)?.kind;
    expect(["who replied?", "What calls do I have?", "pause sending", "what needs me", "who did you find"].map(kind))
      .toEqual(["replies", "meetings", "sending", "needs", "people"]);
    expect(readQuestion("find Dana Whitfield?")).toEqual({ kind: "find", text: "Dana Whitfield" });
    expect(readQuestion("   ")).toBeNull();
  });

  it("places a lead only on a state its record supports", () => {
    const at = (raw: object) => leadState({ enrichment_json: { raw } });
    expect(at({ state: "TX", country: "US" })).toBe("TX");
    expect(at({ state: "Texas" })).toBe("TX");
    expect(at({ state: "CA" })).toBeNull(); // Canada, or California?
    expect(at({ state: "Georgia", country: "GE" })).toBeNull();
    expect(at({ organization: { state: "Ohio", country: "United States" } })).toBe("OH");
    expect(leadState({ enrichment_json: null })).toBeNull();
  });

  it("shows the working week, a booked weekend day, and every booked hour", () => {
    const now = new Date(2026, 11, 23, 12);
    const call = (d: number, h: number) => ({ start_at: new Date(2026, 11, d, h).toISOString() });
    expect(weekDays(now, 0, []).map((d) => d.getDate())).toEqual([21, 22, 23, 24, 25]);
    expect(weekDays(now, 0, [call(26, 10)]).map((d) => d.getDate())).toEqual([21, 22, 23, 24, 25, 26]);
    expect(weekDays(now, 1, []).map((d) => d.getDate())).toEqual([28, 29, 30, 31, 1]);
    expect(hoursFor([call(22, 7), call(22, 19)])).toEqual([7, 8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19]);
  });
});

it("wears a template only while the app is open", () => {
  act(() => showUiTemplate("h"));
  expect(document.documentElement.dataset.ui).toBeUndefined();
});
