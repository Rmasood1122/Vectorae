/** Settings > Security (docs/features/account-security-view.md).
 *
 *  Founder requirement: every client can see where, when and on which device
 *  their account was signed in, and can check the activity. What matters here:
 *    * each sign-in shows device, address, first seen, last active, and the
 *      one this browser is using is marked "This device";
 *    * "Sign out" asks first, then calls the API with that sign-in's id; the
 *      server's own sentence (success or refusal) is what the person reads;
 *    * signing out THIS device ends the session here (SESSION_ENDED_EVENT);
 *    * both lists are paged with an explicit limit and offset (M-97);
 *    * page state is reset when the session ends (M-105).
 */
import { beforeAll, beforeEach, describe, expect, it, vi } from "vitest";
import React from "react";
import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";

vi.mock("@/lib/api/accountSecurity", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/lib/api/accountSecurity")>();
  return {
    ...actual,
    listSignIns: vi.fn(),
    listActivity: vi.fn(),
    revokeSignIn: vi.fn(),
    revokeOtherSignIns: vi.fn(),
  };
});

// The two sign-in charts are loaded lazily (recharts stays out of the
// Settings bundle). Here they are stand-ins that show the props they were
// given, so these tests assert WHAT the page charts -- the drawing itself is
// covered in analyticsOverviewCharts.test.tsx.
vi.mock("@/components/analytics/signInCharts.lazy", () => ({
  LazySignInsPerDayChart: (props: { days: unknown; timezone?: string; partial?: unknown }) => (
    <div data-testid="per-day-chart">{JSON.stringify(props)}</div>
  ),
  LazySignInsByDeviceDonut: (props: { devices: unknown; partial?: unknown }) => (
    <div data-testid="by-device-chart">{JSON.stringify(props)}</div>
  ),
}));

import { ApiError } from "@/lib/api/client";
import {
  ACTIVITY_PAGE_SIZE,
  SIGN_INS_PAGE_SIZE,
  activityDetailText,
  lifetimeWords,
  listActivity,
  listSignIns,
  revokeOtherSignIns,
  revokeSignIn,
  type ActivityItem,
  type SignIn,
  type SignInPage,
} from "@/lib/api/accountSecurity";
import { SESSION_ENDED_EVENT } from "@/lib/sessionEvents";
import {
  RecentActivity,
  SecuritySettings,
  SignedInDevices,
} from "@/components/settings/SecuritySettings";

const mockedSignIns = vi.mocked(listSignIns);
const mockedActivity = vi.mocked(listActivity);
const mockedRevoke = vi.mocked(revokeSignIn);
const mockedRevokeOthers = vi.mocked(revokeOtherSignIns);

beforeAll(() => {
  // jsdom does not implement the modal half of <dialog>.
  HTMLDialogElement.prototype.showModal = function showModal(this: HTMLDialogElement) {
    this.setAttribute("open", "");
  };
  HTMLDialogElement.prototype.close = function close(this: HTMLDialogElement) {
    this.removeAttribute("open");
  };
});

function signIn(over: Partial<SignIn> = {}): SignIn {
  return {
    id: "fam-1", kind: "sign_in", connector_name: null, device: "Chrome on Windows",
    user_agent: "Mozilla/5.0 (Windows NT 10.0) Chrome/131.0.0.0 Safari/537.36",
    ip: "203.0.113.5", first_seen_at: "2026-12-01T09:00:00+00:00",
    last_active_at: "2026-12-02T10:00:00+00:00", current: false, active: true,
    ended_at: null, ended_reason: null, ended_label: null, ...over,
  };
}

function signInPage(items: SignIn[], over: Partial<SignInPage> = {}): SignInPage {
  return {
    items, total: items.length, limit: SIGN_INS_PAGE_SIZE, offset: 0, current_known: true,
    access_token_lifetime_seconds: 900, ...over,
  };
}

function event(over: Partial<ActivityItem> = {}): ActivityItem {
  return {
    id: "ev-1", action: "auth.signed_in", label: "Signed in",
    at: "2026-12-02T10:00:00+00:00", by_you: true, ip: "203.0.113.5",
    device: "Chrome on Windows", details: {}, actor: "you", ...over,
  };
}

function wrap(node: React.ReactNode) {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  return render(<QueryClientProvider client={client}>{node}</QueryClientProvider>);
}

const THIS = signIn({ id: "fam-here", device: "Safari on iPhone", ip: "203.0.113.9", current: true });
const OTHER = signIn({ id: "fam-other" });

beforeEach(() => {
  vi.clearAllMocks();
  mockedSignIns.mockResolvedValue(signInPage([THIS, OTHER]));
  mockedActivity.mockResolvedValue({ items: [], total: 0, limit: ACTIVITY_PAGE_SIZE, offset: 0 });
});

describe("Where you're signed in", () => {
  it("lists each sign-in with device, address and times, and marks this device", async () => {
    wrap(<SignedInDevices />);
    const list = await screen.findByRole("list", { name: "Sign-ins" });
    const rows = within(list).getAllByRole("listitem");
    expect(rows).toHaveLength(2);
    expect(within(rows[0]).getByText("Safari on iPhone")).toBeInTheDocument();
    expect(within(rows[0]).getByText("This device")).toBeInTheDocument();
    expect(within(rows[0]).getByText(/Address 203\.0\.113\.9/)).toBeInTheDocument();
    expect(within(rows[0]).getByText(/First seen/)).toBeInTheDocument();
    expect(within(rows[0]).getByText(/Last active/)).toBeInTheDocument();
    expect(within(rows[1]).queryByText("This device")).not.toBeInTheDocument();
    expect(within(rows[1]).getByText(/Mozilla\/5\.0 \(Windows NT 10\.0\)/)).toBeInTheDocument();
  });

  it("says the address can be inaccurate or forged, next to it", async () => {
    wrap(<SignedInDevices />);
    const section = await screen.findByRole("region", { name: /Where you.re signed in/ });
    expect(within(section).getByText(
      /reported by the network path and can be inaccurate or forged/i)).toBeInTheDocument();
  });

  it("charts the sign-ins it has loaded, per day and by device", async () => {
    mockedSignIns.mockResolvedValue(signInPage([
      THIS,
      OTHER,
      signIn({ id: "fam-3", first_seen_at: "2026-12-02T08:00:00+00:00" }),
      signIn({ id: "fam-4", kind: "connector", connector_name: "Claude", device: "Unknown device",
               first_seen_at: "2026-12-02T12:00:00+00:00" }),
    ]));
    wrap(<SignedInDevices />);
    const charts = await screen.findByRole("group", { name: "Sign-in charts" });
    const perDay = JSON.parse(within(charts).getByTestId("per-day-chart").textContent ?? "{}");
    expect(perDay.days.reduce((sum: number, d: { count: number }) => sum + d.count, 0)).toBe(4);
    expect(perDay.days).toHaveLength(2);
    expect(perDay.partial).toEqual({ shown: 4, total: 4 });
    expect(typeof perDay.timezone).toBe("string");
    const byDevice = JSON.parse(within(charts).getByTestId("by-device-chart").textContent ?? "{}");
    expect(byDevice.devices).toEqual([
      { device: "Chrome on Windows", count: 2 },
      { device: "Claude", count: 1 },
      { device: "Safari on iPhone", count: 1 },
    ]);
    // Nothing more was fetched for the charts.
    expect(mockedSignIns).toHaveBeenCalledTimes(1);
    expect(within(charts).getByText(/count only the 4 active sign-ins listed above/i))
      .toBeInTheDocument();
  });

  it("says the charts are one page of a longer list, never a total (M-97)", async () => {
    mockedSignIns.mockResolvedValue(signInPage([THIS, OTHER], { total: 57 }));
    wrap(<SignedInDevices />);
    const charts = await screen.findByRole("group", { name: "Sign-in charts" });
    expect(within(charts).getByText(
      /count only the 2 active sign-ins listed above, out of 57\. They are not a full history/i))
      .toBeInTheDocument();
    for (const id of ["per-day-chart", "by-device-chart"]) {
      expect(JSON.parse(within(charts).getByTestId(id).textContent ?? "{}").partial)
        .toEqual({ shown: 2, total: 57 });
    }
  });

  it("draws no chart when there is nothing to count", async () => {
    mockedSignIns.mockResolvedValue(signInPage([]));
    wrap(<SignedInDevices />);
    expect(await screen.findByText("No active sign-ins.")).toBeInTheDocument();
    expect(screen.queryByRole("group", { name: "Sign-in charts" })).not.toBeInTheDocument();
  });

  it("asks for an explicit page of active sign-ins", async () => {
    wrap(<SignedInDevices />);
    await screen.findByRole("list", { name: "Sign-ins" });
    expect(mockedSignIns).toHaveBeenCalledWith(
      { limit: SIGN_INS_PAGE_SIZE, offset: 0, activeOnly: true });
  });

  it("states the access-token lag with the server's own figure", async () => {
    mockedSignIns.mockResolvedValue(
      signInPage([THIS], { access_token_lifetime_seconds: 1800 }));
    wrap(<SignedInDevices />);
    // The card's own description, and both confirmation texts, use it.
    const mentions = await screen.findAllByText(/keep working for up\s+to 30 minutes/);
    expect(mentions.length).toBeGreaterThanOrEqual(1);
    expect(document.body.textContent).not.toMatch(/15 minutes/);
  });

  it("names a connected assistant", async () => {
    mockedSignIns.mockResolvedValue(signInPage([
      signIn({ id: "fam-c", kind: "connector", connector_name: "Claude", device: "Unknown device" }),
    ]));
    wrap(<SignedInDevices />);
    const list = await screen.findByRole("list", { name: "Sign-ins" });
    expect(within(list).getByText("Claude")).toBeInTheDocument();
    expect(within(list).getByText("Connected assistant")).toBeInTheDocument();
  });

  it("signs a device out only after the person confirms, and shows the server's sentence", async () => {
    const message = "Signed out. A device that was signed out can keep working for up to 15 minutes.";
    mockedRevoke.mockResolvedValue({
      status: "revoked", current: false, message, access_token_lifetime_seconds: 900,
    });
    const user = userEvent.setup();
    wrap(<SignedInDevices />);
    await user.click(await screen.findByRole("button", {
      name: /Sign out Chrome on Windows, address 203\.0\.113\.5/ }));
    expect(mockedRevoke).not.toHaveBeenCalled();
    const dialog = screen.getByRole("dialog", { name: "Sign out this sign-in?" });
    expect(within(dialog).getByText(/203\.0\.113\.5/)).toBeInTheDocument();
    await user.click(within(dialog).getByRole("button", { name: "Sign out" }));
    await waitFor(() => expect(mockedRevoke).toHaveBeenCalledWith("fam-other"));
    expect(await screen.findByRole("status")).toHaveTextContent(message);
    // The list is read again after a change.
    await waitFor(() => expect(mockedSignIns.mock.calls.length).toBeGreaterThan(1));
  });

  it("cancelling the confirmation signs nothing out", async () => {
    const user = userEvent.setup();
    wrap(<SignedInDevices />);
    await user.click(await screen.findByRole("button", { name: /Sign out Chrome on Windows/ }));
    const dialog = screen.getByRole("dialog", { name: "Sign out this sign-in?" });
    await user.click(within(dialog).getByRole("button", { name: "Cancel" }));
    expect(mockedRevoke).not.toHaveBeenCalled();
  });

  it("shows the server's refusal text", async () => {
    mockedRevoke.mockRejectedValue(
      new ApiError(404, "That sign-in was not found on your account.", "session_not_found"));
    const user = userEvent.setup();
    wrap(<SignedInDevices />);
    await user.click(await screen.findByRole("button", { name: /Sign out Chrome on Windows/ }));
    await user.click(within(screen.getByRole("dialog", { name: "Sign out this sign-in?" }))
      .getByRole("button", { name: "Sign out" }));
    expect(await screen.findByRole("alert"))
      .toHaveTextContent("That sign-in was not found on your account.");
  });

  it("signing out this device ends the session here", async () => {
    mockedRevoke.mockResolvedValue({
      status: "revoked", current: true, message: "Signed out.",
      access_token_lifetime_seconds: 900,
    });
    const ended = vi.fn();
    window.addEventListener(SESSION_ENDED_EVENT, ended);
    try {
      const user = userEvent.setup();
      wrap(<SignedInDevices />);
      await user.click(await screen.findByRole("button", {
        name: /Sign out Safari on iPhone \(this device\)/ }));
      const dialog = screen.getByRole("dialog", { name: "Sign out this device?" });
      expect(within(dialog).getByText(/taken to the sign-in page/)).toBeInTheDocument();
      await user.click(within(dialog).getByRole("button", { name: "Sign out" }));
      await waitFor(() => expect(ended).toHaveBeenCalledTimes(1));
      expect(mockedRevoke).toHaveBeenCalledWith("fam-here");
    } finally {
      window.removeEventListener(SESSION_ENDED_EVENT, ended);
    }
  });

  it("signing out another device does not end this session", async () => {
    mockedRevoke.mockResolvedValue({
      status: "revoked", current: false, message: "Signed out.",
      access_token_lifetime_seconds: 900,
    });
    const ended = vi.fn();
    window.addEventListener(SESSION_ENDED_EVENT, ended);
    try {
      const user = userEvent.setup();
      wrap(<SignedInDevices />);
      await user.click(await screen.findByRole("button", { name: /Sign out Chrome on Windows/ }));
      await user.click(within(screen.getByRole("dialog", { name: "Sign out this sign-in?" }))
        .getByRole("button", { name: "Sign out" }));
      await screen.findByRole("status");
      expect(ended).not.toHaveBeenCalled();
    } finally {
      window.removeEventListener(SESSION_ENDED_EVENT, ended);
    }
  });

  it("signs out everywhere else after a confirmation", async () => {
    const message = "Ended 2 other sign-ins, connected assistants included.";
    mockedRevokeOthers.mockResolvedValue({
      status: "revoked", signed_out: 2, message, access_token_lifetime_seconds: 900,
    });
    const user = userEvent.setup();
    wrap(<SignedInDevices />);
    await screen.findByRole("list", { name: "Sign-ins" });
    await user.click(screen.getByRole("button", { name: "Sign out everywhere else" }));
    expect(mockedRevokeOthers).not.toHaveBeenCalled();
    const dialog = screen.getByRole("dialog", { name: "Sign out everywhere else?" });
    expect(within(dialog).getByText(/This device stays signed in/)).toBeInTheDocument();
    await user.click(within(dialog).getByRole("button", { name: "Sign out everywhere else" }));
    await waitFor(() => expect(mockedRevokeOthers).toHaveBeenCalledTimes(1));
    expect(await screen.findByRole("status")).toHaveTextContent(message);
  });

  it("shows the refusal when this device cannot be identified", async () => {
    mockedSignIns.mockResolvedValue(signInPage([OTHER], { current_known: false }));
    mockedRevokeOthers.mockRejectedValue(new ApiError(
      409, "We could not tell which sign-in this request came from, so nothing was signed out.",
      "current_session_unknown"));
    const user = userEvent.setup();
    wrap(<SignedInDevices />);
    expect(await screen.findByText(/none is marked/)).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Sign out everywhere else" }));
    await user.click(within(screen.getByRole("dialog", { name: "Sign out everywhere else?" }))
      .getByRole("button", { name: "Sign out everywhere else" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(/nothing was signed out/);
  });

  it("shows ended sign-ins, with the reason and no Sign out button, when asked", async () => {
    const user = userEvent.setup();
    wrap(<SignedInDevices />);
    await screen.findByRole("list", { name: "Sign-ins" });
    mockedSignIns.mockResolvedValue(signInPage([
      signIn({ id: "fam-gone", active: false, ended_reason: "logout", ended_label: "Signed out",
               ended_at: "2026-12-02T11:00:00+00:00" }),
    ]));
    await user.click(screen.getByRole("checkbox", { name: "Show ended sign-ins" }));
    await waitFor(() => expect(mockedSignIns).toHaveBeenLastCalledWith(
      { limit: SIGN_INS_PAGE_SIZE, offset: 0, activeOnly: false }));
    const list = await screen.findByRole("list", { name: "Sign-ins" });
    expect(await within(list).findByText("Signed out")).toBeInTheDocument();
    expect(within(list).queryByRole("button", { name: /Sign out/ })).not.toBeInTheDocument();
  });

  it("pages with an explicit offset and says how many there are", async () => {
    mockedSignIns.mockResolvedValue(signInPage([THIS, OTHER], { total: 45 }));
    const user = userEvent.setup();
    wrap(<SignedInDevices />);
    expect(await screen.findByText("Showing 1–2 of 45")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Previous" })).toBeDisabled();
    await user.click(screen.getByRole("button", { name: "Next" }));
    await waitFor(() => expect(mockedSignIns).toHaveBeenLastCalledWith(
      { limit: SIGN_INS_PAGE_SIZE, offset: SIGN_INS_PAGE_SIZE, activeOnly: true }));
  });

  it("goes back to the first page and drops its messages when the session ends", async () => {
    mockedSignIns.mockResolvedValue(signInPage([THIS, OTHER], { total: 45 }));
    const user = userEvent.setup();
    wrap(<SignedInDevices />);
    await user.click(await screen.findByRole("button", { name: "Next" }));
    await waitFor(() => expect(mockedSignIns).toHaveBeenLastCalledWith(
      expect.objectContaining({ offset: SIGN_INS_PAGE_SIZE })));
    await user.click(screen.getAllByRole("button", { name: /Sign out Chrome on Windows/ })[0]);
    expect(screen.getByRole("dialog", { name: "Sign out this sign-in?" })).toBeInTheDocument();
    act(() => { window.dispatchEvent(new Event(SESSION_ENDED_EVENT)); });
    await waitFor(() => expect(mockedSignIns).toHaveBeenLastCalledWith(
      { limit: SIGN_INS_PAGE_SIZE, offset: 0, activeOnly: true }));
    expect(screen.queryByRole("dialog", { name: "Sign out this sign-in?" }))
      .not.toBeInTheDocument();
  });

  it("shows the server's error when the list cannot be loaded", async () => {
    mockedSignIns.mockRejectedValue(new ApiError(429, "Too many requests, slow down."));
    wrap(<SignedInDevices />);
    expect(await screen.findByRole("alert")).toHaveTextContent("Too many requests, slow down.");
  });
});

describe("Recent activity", () => {
  it("lists events with label, time, address and device", async () => {
    mockedActivity.mockResolvedValue({
      items: [
        event({ id: "a", label: "A sign-in failed (wrong password)", action: "auth.sign_in_failed",
                details: { attempts: 4 } }),
        event({ id: "b", label: "A strategy was deleted", by_you: false, ip: null, device: null,
                actor: "member" }),
      ],
      total: 2, limit: ACTIVITY_PAGE_SIZE, offset: 0,
    });
    wrap(<RecentActivity />);
    const list = await screen.findByRole("list", { name: "Security events" });
    const rows = within(list).getAllByRole("listitem");
    expect(within(rows[0]).getByText(/A sign-in failed \(wrong password\)/)).toBeInTheDocument();
    expect(within(rows[0]).getByText(/4 attempts/)).toBeInTheDocument();
    expect(within(rows[0]).getByText(/Address 203\.0\.113\.5 · Chrome on Windows/)).toBeInTheDocument();
    expect(within(rows[1]).getByText(/By a member of your workspace/)).toBeInTheDocument();
    expect(within(rows[1]).queryByText(/Address/)).not.toBeInTheDocument();
    expect(mockedActivity).toHaveBeenCalledWith({ limit: ACTIVITY_PAGE_SIZE, offset: 0 });
  });

  it("says who did it: a Vectorae administrator is not a member of your workspace", async () => {
    // Security-page check S1: an admin action on the customer's account was
    // shown as "By a member of your workspace".
    mockedActivity.mockResolvedValue({
      items: [
        event({ id: "a", action: "auth.two_step_admin_reset",
                label: "An administrator turned off 2-step verification",
                by_you: false, ip: null, device: null, actor: "admin" }),
        event({ id: "s", label: "Your account data was exported", by_you: false, ip: null,
                device: null, actor: "system" }),
        event({ id: "m", label: "A strategy was deleted", by_you: false, ip: null,
                device: null, actor: "member" }),
        // An answer from a server that predates `actor`.
        { ...event({ id: "old", by_you: false, ip: null, device: null }), actor: undefined } as unknown as ActivityItem,
      ],
      total: 4, limit: ACTIVITY_PAGE_SIZE, offset: 0,
    });
    wrap(<RecentActivity />);
    const rows = within(await screen.findByRole("list", { name: "Security events" }))
      .getAllByRole("listitem");
    expect(within(rows[0]).getByText(/By a Vectorae administrator/)).toBeInTheDocument();
    expect(within(rows[0]).queryByText(/member of your workspace/)).not.toBeInTheDocument();
    expect(within(rows[0]).queryByText(/Address/)).not.toBeInTheDocument();
    expect(within(rows[1]).getByText(/By Vectorae, automatically/)).toBeInTheDocument();
    expect(within(rows[2]).getByText(/By a member of your workspace/)).toBeInTheDocument();
    expect(within(rows[3]).getByText(/By a member of your workspace/)).toBeInTheDocument();
  });

  it("pages with an explicit offset", async () => {
    mockedActivity.mockResolvedValue({
      items: [event()], total: 61, limit: ACTIVITY_PAGE_SIZE, offset: 0,
    });
    const user = userEvent.setup();
    wrap(<RecentActivity />);
    expect(await screen.findByText("Showing 1–1 of 61")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Next" }));
    await waitFor(() => expect(mockedActivity).toHaveBeenLastCalledWith(
      { limit: ACTIVITY_PAGE_SIZE, offset: ACTIVITY_PAGE_SIZE }));
  });

  it("says so when there is nothing, and shows the server's error text", async () => {
    wrap(<RecentActivity />);
    expect(await screen.findByText("No security events on record yet.")).toBeInTheDocument();
    mockedActivity.mockRejectedValue(new ApiError(403, "API keys are not accepted here."));
    wrap(<RecentActivity />);
    expect(await screen.findByRole("alert")).toHaveTextContent("API keys are not accepted here.");
  });
});

describe("the Security tab", () => {
  it("is two labelled sections, so another can be added beside them", async () => {
    wrap(<SecuritySettings />);
    expect(await screen.findByRole("region", { name: /Where you.re signed in/ })).toBeInTheDocument();
    expect(screen.getByRole("region", { name: "Recent activity" })).toBeInTheDocument();
  });
});

describe("helpers", () => {
  it("lifetimeWords reads the figure it is given", () => {
    expect(lifetimeWords(900)).toBe("15 minutes");
    expect(lifetimeWords(1800)).toBe("30 minutes");
    expect(lifetimeWords(60)).toBe("60 seconds");
    expect(lifetimeWords(0)).toBe("a short while");
    expect(lifetimeWords(Number.NaN)).toBe("a short while");
  });

  it("activityDetailText prints only what it knows", () => {
    expect(activityDetailText(event({ details: {} }))).toBeNull();
    expect(activityDetailText(event({ details: { attempts: 1 } }))).toBeNull();
    expect(activityDetailText(event({ details: { attempts: 3, more_addresses: true } })))
      .toBe("3 attempts · from more than one address");
    expect(activityDetailText(event({ details: { sessions_revoked: 1, api_keys_revoked: 2 } })))
      .toBe("1 sign-in ended · 2 API keys revoked");
    expect(activityDetailText(event({ details: { surprise: "raw value" } }))).toBeNull();
  });
});
