/** Postal address and time zone at sign-up and on the profile page
 *  (docs/features/account-address-timezone.md).
 *
 *  What matters: the time zone is Eastern time unless the person picks
 *  another — the browser's zone is offered, never applied silently; the
 *  address fields are required (the state too for the US and Canada); both
 *  are sent to the server; a server refusal is shown in its own words; and a
 *  profile with no address says what its emails carry until one is added. */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import React from "react";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";

vi.mock("next/navigation", () => ({
  useRouter: () => ({ replace: vi.fn(), push: vi.fn() }),
}));
vi.mock("@/lib/api/identity", () => ({
  identityApi: {
    countries: vi.fn(),
    status: vi.fn(),
    submitIdentity: vi.fn(),
    sendCode: vi.fn(),
    verifyCode: vi.fn(),
  },
}));
vi.mock("@/lib/api/profile", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/lib/api/profile")>();
  return { ...actual, getMe: vi.fn(), saveProfile: vi.fn() };
});
vi.mock("@/components/billing/PlanCard", () => ({ PlanCard: () => null }));

import { ApiError } from "@/lib/api/client";
import { identityApi } from "@/lib/api/identity";
import { getMe, saveProfile, type Me } from "@/lib/api/profile";
import type { VerificationStatus } from "@/lib/identity";
import {
  MISSING_ADDRESS_NOTICE, addressBody, addressProblem, draftFrom, regionRequired,
} from "@/lib/postalAddress";
import { timezoneNote, type SendApprovalState } from "@/lib/sendApproval";
import {
  DEFAULT_TIMEZONE, TIMEZONES, timezoneOptions, timezoneSuggestion,
} from "@/lib/timezones";
import VerifyPage from "@/app/(app)/onboarding/verify/page";
import ProfilePage from "@/app/(app)/profile/page";

const identity = vi.mocked(identityApi);
const mockedGetMe = vi.mocked(getMe);
const mockedSave = vi.mocked(saveProfile);

const STATUS: VerificationStatus = {
  identity_required: true, identity_complete: false, phone_verified: false,
  phone_required: true, next_step: "identity", personal_country: null, account_type: null,
  company_name: null, company_country: null, phone_number_masked: null, under_review: false,
};
const COUNTRIES = [
  { code: "DE", name: "Germany" }, { code: "GB", name: "United Kingdom" },
  { code: "US", name: "United States" },
];
const ADDRESS = {
  line1: "410 Example Avenue", line2: "Suite 12", city: "Austin", region: "TX",
  postal_code: "78701", country: "US",
};
const ME: Me = {
  id: "u1", email: "owner@example.com", full_name: "Dana Whitfield", plan: "starter",
  postal_address: null, timezone: null, default_timezone: "America/New_York",
  profile_missing: ["postal_address", "timezone"],
};

function wrap(node: React.ReactNode) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(<QueryClientProvider client={client}>{node}</QueryClientProvider>);
}

/** Pretend the browser sits in `zone`. */
function browserIn(zone: string) {
  vi.spyOn(Intl.DateTimeFormat.prototype, "resolvedOptions").mockReturnValue(
    { timeZone: zone } as Intl.ResolvedDateTimeFormatOptions);
}

beforeEach(() => {
  vi.clearAllMocks();
  identity.status.mockResolvedValue(STATUS);
  identity.countries.mockResolvedValue({ countries: COUNTRIES });
  mockedGetMe.mockResolvedValue(ME);
});
afterEach(() => { vi.restoreAllMocks(); });

async function fillIdentity(user: ReturnType<typeof userEvent.setup>,
                            { region = "TX" }: { region?: string } = {}) {
  await user.selectOptions(
    await screen.findByLabelText(/which country are you personally located in/i), "US");
  await user.type(screen.getByLabelText("Address line 1"), "410 Example Avenue");
  await user.type(screen.getByLabelText(/address line 2/i), "Suite 12");
  await user.type(screen.getByLabelText("City"), "Austin");
  await user.type(screen.getByLabelText("Postal code"), "78701");
  await user.selectOptions(screen.getByLabelText("Country"), "US");
  if (region) await user.type(screen.getByLabelText(/state \/ province/i), region);
}

describe("sign-up identity form", () => {
  it("preselects Eastern time, even when the browser is somewhere else", async () => {
    browserIn("Europe/Berlin");
    wrap(<VerifyPage />);
    const select = await screen.findByLabelText("Time zone") as HTMLSelectElement;
    expect(select.value).toBe("America/New_York");
  });

  it("offers the browser's zone as one click, and applies it only on that click", async () => {
    browserIn("Europe/Berlin");
    const user = userEvent.setup();
    wrap(<VerifyPage />);
    const select = await screen.findByLabelText("Time zone") as HTMLSelectElement;
    const offer = screen.getByRole("button", { name: /use my browser's time zone \(Europe\/Berlin\)/i });
    expect(select.value).toBe("America/New_York");
    await user.click(offer);
    expect(select.value).toBe("Europe/Berlin");
    expect(screen.queryByRole("button", { name: /use my browser's time zone/i })).toBeNull();
  });

  it("makes no offer when the browser is already on Eastern time", async () => {
    browserIn("America/New_York");
    wrap(<VerifyPage />);
    await screen.findByLabelText("Time zone");
    expect(screen.queryByRole("button", { name: /use my browser's time zone/i })).toBeNull();
  });

  it("marks the address fields required and keeps Continue off until they are filled", async () => {
    const user = userEvent.setup();
    wrap(<VerifyPage />);
    for (const label of ["Address line 1", "City", "Postal code", "Country"]) {
      expect(await screen.findByLabelText(label)).toBeRequired();
    }
    expect(screen.getByLabelText(/address line 2/i)).not.toBeRequired();
    const go = screen.getByRole("button", { name: "Continue" });
    expect(go).toBeDisabled();
    await fillIdentity(user, { region: "" });
    // A US address needs a state.
    expect(screen.getByLabelText("State / province")).toBeRequired();
    expect(go).toBeDisabled();
    await user.type(screen.getByLabelText("State / province"), "TX");
    expect(go).toBeEnabled();
  });

  it("sends the address and the time zone", async () => {
    const user = userEvent.setup();
    identity.submitIdentity.mockResolvedValue({ ...STATUS, identity_complete: true,
                                                next_step: "phone" });
    wrap(<VerifyPage />);
    await fillIdentity(user);
    await user.click(screen.getByRole("button", { name: "Continue" }));
    await waitFor(() => expect(identity.submitIdentity).toHaveBeenCalledTimes(1));
    expect(identity.submitIdentity.mock.calls[0][0]).toEqual({
      personal_country: "US", account_type: "individual", company_name: null,
      company_country: null, postal_address: ADDRESS, timezone: "America/New_York",
    });
  });

  it("shows the server's refusal in its own words", async () => {
    const user = userEvent.setup();
    identity.submitIdentity.mockRejectedValue(
      new ApiError(422, "That is not a time zone we recognise."));
    wrap(<VerifyPage />);
    await fillIdentity(user);
    await user.click(screen.getByRole("button", { name: "Continue" }));
    expect(await screen.findByRole("alert"))
      .toHaveTextContent("That is not a time zone we recognise.");
  });
});

describe("profile page", () => {
  it("says what the emails carry until an address is added, and offers Eastern time", async () => {
    browserIn("Asia/Karachi");
    wrap(<ProfilePage />);
    expect(await screen.findByText(MISSING_ADDRESS_NOTICE)).toBeInTheDocument();
    expect(MISSING_ADDRESS_NOTICE).toBe(
      "Add your postal address — until you do, your emails carry the deployment's default address.");
    expect((screen.getByLabelText("Time zone") as HTMLSelectElement).value)
      .toBe("America/New_York");
  });

  it("shows what is on file and no notice", async () => {
    mockedGetMe.mockResolvedValue({ ...ME, postal_address: ADDRESS, timezone: "Europe/London",
                                    profile_missing: [] });
    identity.countries.mockResolvedValue({ countries: COUNTRIES });
    wrap(<ProfilePage />);
    expect(await screen.findByLabelText("Address line 1")).toHaveValue("410 Example Avenue");
    expect(screen.getByLabelText("State / province")).toHaveValue("TX");
    expect((screen.getByLabelText("Time zone") as HTMLSelectElement).value).toBe("Europe/London");
    expect(screen.queryByText(MISSING_ADDRESS_NOTICE)).toBeNull();
  });

  it("refuses an incomplete address before any request", async () => {
    const user = userEvent.setup();
    wrap(<ProfilePage />);
    await user.click(await screen.findByRole("button", { name: /save address and time zone/i }));
    expect(await screen.findByRole("alert")).toHaveTextContent(/first line of your postal address/i);
    expect(mockedSave).not.toHaveBeenCalled();
  });

  it("saves both, and shows a server refusal", async () => {
    const user = userEvent.setup();
    mockedGetMe.mockResolvedValue({ ...ME, postal_address: ADDRESS, timezone: "America/Chicago",
                                    profile_missing: [] });
    mockedSave.mockRejectedValueOnce(new ApiError(422, "Postal code cannot contain a link."));
    wrap(<ProfilePage />);
    const save = await screen.findByRole("button", { name: /save address and time zone/i });
    await waitFor(() =>
      expect(screen.getByLabelText("Address line 1")).toHaveValue("410 Example Avenue"));
    await user.click(save);
    expect(await screen.findByRole("alert"))
      .toHaveTextContent("Postal code cannot contain a link.");
    expect(mockedSave).toHaveBeenCalledWith({ postal_address: ADDRESS,
                                              timezone: "America/Chicago" });

    mockedSave.mockResolvedValueOnce({ ...ME, postal_address: ADDRESS,
                                       timezone: "America/Chicago", profile_missing: [] });
    await user.click(save);
    expect(await screen.findByText("Saved.")).toBeInTheDocument();
  });
});

describe("pure helpers", () => {
  it("lists Eastern time first and it is the default", () => {
    expect(TIMEZONES[0].value).toBe("America/New_York");
    expect(DEFAULT_TIMEZONE).toBe("America/New_York");
    expect(new Set(TIMEZONES.map((z) => z.value)).size).toBe(TIMEZONES.length);
  });

  it("keeps a stored zone that is not in the list selectable", () => {
    const options = timezoneOptions("America/Indiana/Knox", null, "Europe/London");
    expect(options.map((o) => o.value)).toContain("America/Indiana/Knox");
    expect(options.length).toBe(TIMEZONES.length + 1);
  });

  it("suggests the browser's zone only when it differs", () => {
    browserIn("Asia/Tokyo");
    expect(timezoneSuggestion("America/New_York")).toBe("Asia/Tokyo");
    expect(timezoneSuggestion("Asia/Tokyo")).toBeNull();
  });

  it("checks an address the way the server will", () => {
    expect(addressProblem(draftFrom(null))).toMatch(/first line/);
    expect(addressProblem(draftFrom({ ...ADDRESS, region: null }))).toMatch(/state or province/);
    expect(addressProblem(draftFrom({ ...ADDRESS, region: null, country: "GB" }))).toBeNull();
    expect(regionRequired("ca")).toBe(true);
    expect(addressBody({ ...draftFrom(ADDRESS), line2: "  ", country: "us" }))
      .toEqual({ ...ADDRESS, line2: null });
  });

  it("names the profile as the source of the approval day", () => {
    const state = { timezone: "America/New_York", timezone_source: "account" } as SendApprovalState;
    expect(timezoneNote(state)).toBe(
      "Your day is counted in America/New_York (the time zone on your profile).");
  });
});
