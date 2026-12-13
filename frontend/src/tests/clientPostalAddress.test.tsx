/** A client's own CAN-SPAM postal address, set from the client list
 *  (docs/features/client-postal-address.md).
 *
 *  The columns, the service, `PATCH /clients/{id}` and the typed API client
 *  all shipped with migration 0121, but no screen ever sent `postal_address`
 *  for a client, so every client's mail printed the agency's address -- or,
 *  with none on the account, the one deployment-wide `SENDER_IDENTITY`
 *  string shared by every account on the deployment (GAP-OPS-04).
 *
 *  What matters here: the address is editable AFTER creation, not only at
 *  creation -- that is the GAP-OUT-14 defect (`booking_url` is accepted once
 *  and can never be corrected), and an address that is wrong in every sent
 *  email is worse than a missing booking link; a blank address sends no
 *  field at all, so a client keeps the behaviour it has today; a half-filled
 *  one is refused before any request; and the row states which address the
 *  client's emails actually print. */
import { afterEach, describe, expect, it, vi } from "vitest";
import React from "react";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";

vi.mock("@/lib/api/clients", () => ({
  listClients: vi.fn(),
  createClient: vi.fn(),
  updateClient: vi.fn(),
  getClientBilling: vi.fn(),
  addClientDomain: vi.fn(),
  removeClientDomain: vi.fn(),
}));
vi.mock("@/lib/api/identity", () => ({
  identityApi: { countries: vi.fn() },
}));
vi.mock("@/components/ui/toast", () => ({ useToast: () => vi.fn() }));

import {
  createClient, listClients, updateClient, type ClientDraft,
} from "@/lib/api/clients";
import { identityApi } from "@/lib/api/identity";
import { addressIsEmpty, clientFooterNotice, type ClientWorkspace } from "@/lib/clients";
import { draftFrom } from "@/lib/postalAddress";
import ClientsPage from "@/app/(app)/clients/page";

const mockedList = vi.mocked(listClients);
const mockedCreate = vi.mocked(createClient);
const mockedUpdate = vi.mocked(updateClient);
const mockedCountries = vi.mocked(identityApi.countries);

const COUNTRIES = [{ code: "US", name: "United States" }];
const ADDRESS = {
  line1: "2897 N. Druid Hills Rd. #299", line2: null, city: "Atlanta",
  region: "GA", postal_code: "30329", country: "US",
};

function client(over: Partial<ClientWorkspace> = {}): ClientWorkspace {
  return {
    id: "c1", name: "Example Media Group", slug: "example-media-group",
    status: "active", contact_name: null, contact_email: null, billing_email: null,
    billing_reference: null, monthly_fee_cents: 0, per_meeting_fee_cents: 0,
    currency: "USD", notes: null, sending_domains: [], strategy_count: 1,
    archived_at: null, created_at: null, postal_address: null, postal_line: null,
    ...over,
  };
}

function renderPage() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={qc}><ClientsPage /></QueryClientProvider>,
  );
}

afterEach(() => vi.clearAllMocks());

describe("clientFooterNotice", () => {
  it("names the line a client's own emails print", () => {
    expect(clientFooterNotice(client({ postal_line: "Example, 1 Peachtree St, Atlanta, GA 30303, US" })))
      .toContain("Example, 1 Peachtree St, Atlanta, GA 30303, US");
  });

  it("says whose address is used when the client has none", () => {
    const notice = clientFooterNotice(client());
    expect(notice).toContain("no address of its own");
    // Must name the fallback chain, or an agency reads "no address" as "no
    // address is printed" -- the footer always prints something.
    expect(notice).toContain("account");
    expect(notice).toContain("deployment");
  });
});

describe("addressIsEmpty", () => {
  it("is true for an untouched draft", () => {
    expect(addressIsEmpty(draftFrom(null))).toBe(true);
  });

  it("is false once any field carries a value, whitespace aside", () => {
    expect(addressIsEmpty({ ...draftFrom(null), city: "Atlanta" })).toBe(false);
    expect(addressIsEmpty({ ...draftFrom(null), city: "   " })).toBe(true);
  });
});

describe("creating a client", () => {
  it("sends no postal_address at all when every field is blank", async () => {
    mockedList.mockResolvedValue({ clients: [], note: "", unassigned_strategies: 0 } as never);
    mockedCountries.mockResolvedValue({ countries: COUNTRIES } as never);
    mockedCreate.mockResolvedValue(client() as never);
    const user = userEvent.setup();
    renderPage();

    await user.click(await screen.findByRole("button", { name: /Add a client/ }));
    await user.type(screen.getByLabelText("Client name"), "Example Media Group");
    await user.click(screen.getByRole("button", { name: "Add" }));

    await waitFor(() => expect(mockedCreate).toHaveBeenCalledTimes(1));
    const body = mockedCreate.mock.calls[0][0] as ClientDraft;
    expect(body.name).toBe("Example Media Group");
    expect("postal_address" in body).toBe(false);
  });

  it("refuses a half-filled address before any request", async () => {
    mockedList.mockResolvedValue({ clients: [], note: "", unassigned_strategies: 0 } as never);
    mockedCountries.mockResolvedValue({ countries: COUNTRIES } as never);
    const user = userEvent.setup();
    renderPage();

    await user.click(await screen.findByRole("button", { name: /Add a client/ }));
    await user.type(screen.getByLabelText("Client name"), "Example Media Group");
    await user.type(screen.getByLabelText("City"), "Atlanta");
    await user.click(screen.getByRole("button", { name: "Add" }));

    expect(await screen.findByRole("alert")).toBeTruthy();
    expect(mockedCreate).not.toHaveBeenCalled();
  });
});

describe("an existing client's address", () => {
  it("can be set after creation, which is the whole point", async () => {
    mockedList.mockResolvedValue(
      { clients: [client()], note: "", unassigned_strategies: 0 } as never,
    );
    mockedCountries.mockResolvedValue({ countries: COUNTRIES } as never);
    mockedUpdate.mockResolvedValue(client({ postal_address: ADDRESS }) as never);
    const user = userEvent.setup();
    renderPage();

    await user.click(await screen.findByRole("button", { name: "Set a postal address" }));
    await user.type(screen.getByLabelText("Address line 1"), ADDRESS.line1);
    await user.type(screen.getByLabelText("City"), ADDRESS.city);
    await user.type(screen.getByLabelText(/^State \/ province/), ADDRESS.region);
    await user.type(screen.getByLabelText("Postal code"), ADDRESS.postal_code);
    await user.selectOptions(screen.getByLabelText("Country"), ADDRESS.country);
    await user.click(screen.getByRole("button", { name: "Save address" }));

    await waitFor(() => expect(mockedUpdate).toHaveBeenCalledTimes(1));
    expect(mockedUpdate.mock.calls[0][0]).toBe("c1");
    expect(mockedUpdate.mock.calls[0][1]).toEqual({ postal_address: ADDRESS });
  });

  it("says Change, not Set, once the client has one", async () => {
    mockedList.mockResolvedValue(
      {
        clients: [client({ postal_address: ADDRESS, postal_line: "Example, Atlanta, GA" })],
        note: "", unassigned_strategies: 0,
      } as never,
    );
    mockedCountries.mockResolvedValue({ countries: COUNTRIES } as never);
    renderPage();

    expect(await screen.findByRole("button", { name: "Change postal address" })).toBeTruthy();
    expect(screen.getByText(/Example, Atlanta, GA/)).toBeTruthy();
  });
});
