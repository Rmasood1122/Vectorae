/** 2-step verification screens (docs/features/two-step-verification.md).
 *
 *  Founder requirement: "Add 2-step verification" with "all options -- the
 *  user can use any". What matters here:
 *    * Settings > Security shows the status and switches each method on:
 *      the authenticator app with a QR code and a manual key, email and text
 *      message with a code that was sent;
 *    * the recovery codes are shown ONCE, cannot be dismissed before "I saved
 *      these codes" is ticked, and are gone afterwards;
 *    * regenerating, removing a method and turning it off ask for the password
 *      and a current code;
 *    * the sign-in page shows the code step when the server asks for it, lets
 *      the person switch method, send a code (with the cool-down), or use a
 *      recovery code, and shows the server's own sentence for a wrong code, a
 *      lockout and an expired sign-in;
 *    * inputs are labelled, use autocomplete="one-time-code", and errors are
 *      announced; no secret is written to storage; state is dropped when the
 *      session ends (M-105).
 */
import { beforeEach, describe, expect, it, vi } from "vitest";
import React from "react";
import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";

const replace = vi.fn();
vi.mock("next/navigation", () => ({ useRouter: () => ({ replace, push: vi.fn() }) }));

vi.mock("@/lib/api/twoStep", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/lib/api/twoStep")>();
  return {
    ...actual,
    getTwoStepStatus: vi.fn(),
    startTotp: vi.fn(),
    confirmTotp: vi.fn(),
    startSentMethod: vi.fn(),
    confirmSentMethod: vi.fn(),
    sendActionCode: vi.fn(),
    setPreferredMethod: vi.fn(),
    regenerateRecoveryCodes: vi.fn(),
    removeTwoStepMethod: vi.fn(),
    turnOffTwoStep: vi.fn(),
    sendLoginCode: vi.fn(),
    completeTwoStepLogin: vi.fn(),
  };
});

const login = vi.fn();
vi.mock("@/lib/api/auth", () => ({
  login: (...a: unknown[]) => login(...a),
  me: vi.fn(),
  isUnverifiedError: () => false,
}));
vi.mock("@/lib/api/client", async (orig) => {
  const real = await orig<typeof import("@/lib/api/client")>();
  return { ...real, restoreSession: vi.fn().mockResolvedValue(false) };
});

import { ApiError } from "@/lib/api/client";
import * as twoStep from "@/lib/api/twoStep";
import type { TwoStepChallenge, TwoStepStatus } from "@/lib/api/twoStep";
import { SESSION_ENDED_EVENT } from "@/lib/sessionEvents";
import { TwoStepSignIn } from "@/components/auth/TwoStepSignIn";
import { TwoStepStepUp, type TwoStepCodeValue } from "@/components/settings/TwoStepCodeFields";
import { TwoStepVerification } from "@/components/settings/TwoStepSection";
import LoginPage from "@/app/(auth)/login/page";

const api = vi.mocked(twoStep);

const PASSWORD = "pw-for-test-only";
const SECRET = "JBSWY3DPEHPK3PXP";
const URI = `otpauth://totp/Vectorae:a%40example.com?secret=${SECRET}&issuer=Vectorae`;
const CODES = Array.from({ length: 10 }, (_, i) => `abcd-efgh-jkmn-pqr${i}`);
const SOON = () => new Date(Date.now() + 60_000).toISOString();

function method(over: Partial<TwoStepStatus["methods"]["totp"]> = {}) {
  return { enabled: false, enabled_at: null, available: true, unavailable_reason: null,
           destination: null, ...over };
}

function status(over: Partial<TwoStepStatus> = {}): TwoStepStatus {
  return {
    enabled: false,
    methods: {
      totp: method(),
      email: method({ destination: "a*****@example.com" }),
      sms: method({ available: false,
                    unavailable_reason: "Text-message codes are not set up on this Vectorae deployment." }),
    },
    preferred: null, recovery_codes_remaining: 0, locked_until: null,
    code_ttl_seconds: 600, resend_cooldown_seconds: 60, ...over,
  };
}

const ON = status({
  enabled: true, preferred: "totp", recovery_codes_remaining: 8,
  methods: {
    totp: method({ enabled: true, enabled_at: "2026-12-01T09:00:00+00:00" }),
    email: method({ enabled: true, enabled_at: "2026-12-01T09:05:00+00:00",
                    destination: "a*****@example.com" }),
    sms: method({ available: false, unavailable_reason: "Text-message codes are not set up." }),
  },
});

function wrap(node: React.ReactNode) {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  return render(<QueryClientProvider client={client}>{node}</QueryClientProvider>);
}

function storedText(): string {
  return JSON.stringify({ ...localStorage }) + JSON.stringify({ ...sessionStorage });
}

beforeEach(() => {
  vi.clearAllMocks();
  localStorage.clear();
  sessionStorage.clear();
  api.getTwoStepStatus.mockResolvedValue(status());
});

describe("Settings > Security > 2-step verification", () => {
  it("shows that it is off, every method, and why one cannot be used", async () => {
    wrap(<TwoStepVerification />);
    const section = await screen.findByRole("region", { name: /2-step verification/i });
    await within(section).findByRole("list", { name: /2-step verification methods/i });
    expect(within(section).getByText("Off")).toBeInTheDocument();
    expect(within(section).getByRole("button", { name: /set up authenticator app/i })).toBeEnabled();
    expect(within(section).getByRole("button", { name: /set up email code/i })).toBeEnabled();
    expect(within(section).getByRole("button", { name: /set up text message code/i })).toBeDisabled();
    expect(within(section).getByText(/text-message codes are not set up/i)).toBeInTheDocument();
    // What switching it on does is said on the screen before anything is
    // switched on. Security review M1 reversed the old sentence ("does not
    // sign out the devices that are already signed in"): it now signs out
    // every other device and connected app, and API keys are NOT signed out.
    expect(within(section).getByText(/signs out every other device and connected app/i))
      .toBeInTheDocument();
    expect(within(section).getByText(/API keys are separate credentials and\s+are not signed out/i))
      .toBeInTheDocument();
    expect(within(section).getByRole("link", { name: /review your api keys/i }))
      .toHaveAttribute("href", "/settings?tab=integrations");
  });

  it("switches the authenticator app on: password, QR code and key, code, recovery codes once", async () => {
    const user = userEvent.setup();
    api.startTotp.mockResolvedValue({
      secret: SECRET, otpauth_uri: URI, issuer: "Vectorae", account: "a@example.com",
      digits: 6, period_seconds: 30, expires_in_seconds: 600 });
    api.confirmTotp.mockResolvedValue({ status: "enabled", method: "totp", recovery_codes: CODES,
                                        other_sign_ins_ended: 3 });
    wrap(<TwoStepVerification />);
    await user.click(await screen.findByRole("button", { name: /set up authenticator app/i }));
    // Said BEFORE the password is typed, too.
    expect(screen.getByRole("form", { name: /set up authenticator app/i }))
      .toHaveTextContent(/signs out every other device and connected app/i);
    await user.type(screen.getByLabelText(/confirm your password/i), PASSWORD);
    await user.click(screen.getByRole("button", { name: "Continue" }));
    expect(api.startTotp).toHaveBeenCalledWith(PASSWORD);

    // The QR code is drawn here, from the URI, and the key can be typed instead.
    expect(await screen.findByTitle(/QR code for your authenticator app/i)).toBeInTheDocument();
    expect(screen.getByLabelText("Authenticator key")).toHaveTextContent(SECRET);
    const code = screen.getByLabelText(/6-digit code from the app/i);
    expect(code).toHaveAttribute("autocomplete", "one-time-code");
    expect(code).toHaveAttribute("inputmode", "numeric");
    await user.type(code, "123456");
    await user.click(screen.getByRole("button", { name: "Switch on" }));
    expect(api.confirmTotp).toHaveBeenCalledWith("123456");

    const list = await screen.findByRole("list", { name: "Recovery codes" });
    // M1: the person is told what happened to the other devices, and that
    // API keys were left alone, with a link to them.
    const told = screen.getByRole("group", { name: /save your recovery codes/i });
    expect(within(told).getByRole("status")).toHaveTextContent(
      /3 other devices and connected apps were signed out and must sign in again/i);
    expect(within(told).getByRole("status")).toHaveTextContent(/API keys were not signed out/i);
    expect(within(told).getByRole("link", { name: /review your api keys/i }))
      .toHaveAttribute("href", "/settings?tab=integrations");
    expect(within(list).getAllByRole("listitem")).toHaveLength(10);
    // The key is gone from the screen once the method is on.
    expect(screen.queryByLabelText("Authenticator key")).not.toBeInTheDocument();
    const done = screen.getByRole("button", { name: "Done" });
    expect(done).toBeDisabled();
    await user.click(screen.getByLabelText(/I saved these codes/i));
    await user.click(done);
    expect(screen.queryByRole("list", { name: "Recovery codes" })).not.toBeInTheDocument();
    expect(screen.queryByText(CODES[0])).not.toBeInTheDocument();
    expect(screen.getByRole("status")).toHaveTextContent(/2-step verification is on/i);
    expect(storedText()).not.toContain(SECRET);
    expect(storedText()).not.toContain(CODES[0]);
    expect(storedText()).not.toContain(PASSWORD);
  });

  it("recovery codes can be copied and downloaded", async () => {
    const user = userEvent.setup();
    const writeText = vi.fn().mockResolvedValue(undefined);
    Object.defineProperty(navigator, "clipboard", { value: { writeText }, configurable: true });
    const createObjectURL = vi.fn(() => "blob:codes");
    Object.assign(URL, { createObjectURL, revokeObjectURL: vi.fn() });
    // jsdom cannot follow a download link; the click itself is what is asserted.
    const clicked = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});
    api.startSentMethod.mockResolvedValue({ status: "sent", method: "email",
      destination: "a*****@example.com", expires_at: SOON(), resend_available_at: SOON() });
    api.confirmSentMethod.mockResolvedValue({ status: "enabled", method: "email",
      recovery_codes: CODES });
    wrap(<TwoStepVerification />);
    await user.click(await screen.findByRole("button", { name: /set up email code/i }));
    await user.type(screen.getByLabelText(/confirm your password/i), PASSWORD);
    await user.click(screen.getByRole("button", { name: "Continue" }));
    expect(api.startSentMethod).toHaveBeenCalledWith("email", PASSWORD);
    expect(await screen.findByText(/was sent to a\*+@example\.com/i)).toBeInTheDocument();
    await user.type(screen.getByLabelText("6-digit code"), "654321");
    await user.click(screen.getByRole("button", { name: "Switch on" }));
    expect(api.confirmSentMethod).toHaveBeenCalledWith("email", "654321");
    await screen.findByRole("list", { name: "Recovery codes" });
    await user.click(screen.getByRole("button", { name: "Copy" }));
    expect(writeText).toHaveBeenCalledWith(CODES.join("\n"));
    await user.click(screen.getByRole("button", { name: "Download" }));
    expect(createObjectURL).toHaveBeenCalledTimes(1);
    expect(clicked).toHaveBeenCalledTimes(1);
    clicked.mockRestore();
  });

  it("a second method shows no new recovery codes", async () => {
    const user = userEvent.setup();
    api.getTwoStepStatus.mockResolvedValue(status({
      enabled: true, preferred: "totp", recovery_codes_remaining: 10,
      methods: { ...status().methods, totp: method({ enabled: true }) } }));
    api.startSentMethod.mockResolvedValue({ status: "sent", method: "email",
      destination: "a*****@example.com", expires_at: SOON(), resend_available_at: SOON() });
    api.confirmSentMethod.mockResolvedValue({ status: "enabled", method: "email" });
    wrap(<TwoStepVerification />);
    await user.click(await screen.findByRole("button", { name: /set up email code/i }));
    // Security review H1: once 2-step is on, adding a method needs a current
    // code as well as the password -- Continue stays disabled without one.
    const form = screen.getByRole("form", { name: /set up email code/i });
    expect(form).toHaveTextContent(/already on, so adding a method needs your password and a current code/i);
    await user.type(screen.getByLabelText(/confirm your password/i), PASSWORD);
    const go = within(form).getByRole("button", { name: "Continue" });
    expect(go).toBeDisabled();
    await user.type(within(form).getByLabelText(/6-digit code from your authenticator app/i), "111222");
    await user.click(go);
    expect(api.startSentMethod).toHaveBeenCalledWith(
      "email", PASSWORD, { method: "totp", code: "111222" });
    await user.type(await screen.findByLabelText("6-digit code"), "654321");
    await user.click(screen.getByRole("button", { name: "Switch on" }));
    expect(await screen.findByRole("status")).toHaveTextContent(/email code is now on/i);
    expect(screen.queryByRole("list", { name: "Recovery codes" })).not.toBeInTheDocument();
  });

  it("shows the server's refusal when adding a method is tried without a valid code", async () => {
    const user = userEvent.setup();
    api.getTwoStepStatus.mockResolvedValue(status({
      enabled: true, preferred: "totp", recovery_codes_remaining: 10,
      methods: { ...status().methods, totp: method({ enabled: true }) } }));
    api.startSentMethod.mockRejectedValueOnce(new ApiError(
      400, "That code is not right. Check it and try again.", "two_step_code_invalid"));
    wrap(<TwoStepVerification />);
    await user.click(await screen.findByRole("button", { name: /set up email code/i }));
    const form = screen.getByRole("form", { name: /set up email code/i });
    await user.type(screen.getByLabelText(/confirm your password/i), PASSWORD);
    await user.type(within(form).getByLabelText(/6-digit code from your authenticator app/i), "000000");
    await user.click(within(form).getByRole("button", { name: "Continue" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("That code is not right.");
    expect(api.confirmSentMethod).not.toHaveBeenCalled();
  });

  it("changing the default method asks for the password and a current code", async () => {
    const user = userEvent.setup();
    api.getTwoStepStatus.mockResolvedValue(ON);
    api.setPreferredMethod.mockResolvedValue({ preferred: "email" });
    wrap(<TwoStepVerification />);
    await user.click(await screen.findByRole("button", { name: /make email code the default/i }));
    expect(api.setPreferredMethod).not.toHaveBeenCalled();
    const form = screen.getByRole("form", { name: /make email code the default/i });
    await user.type(within(form).getByLabelText("Password"), PASSWORD);
    await user.type(within(form).getByLabelText(/6-digit code from your authenticator app/i), "111222");
    await user.click(within(form).getByRole("button", { name: "Confirm" }));
    expect(api.setPreferredMethod).toHaveBeenCalledWith(
      "email", { password: PASSWORD, method: "totp", code: "111222" });
    expect(await screen.findByRole("status")).toHaveTextContent(/email code is now offered first/i);
  });

  it("says which of the two locks is running, and that the other is not affected", async () => {
    const later = new Date(Date.now() + 10 * 60_000).toISOString();
    api.getTwoStepStatus.mockResolvedValue({ ...ON, locked_until: later,
                                            sign_in_locked_until: null });
    const first = wrap(<TwoStepVerification />);
    expect(await screen.findByText(/changes that need a\s+code are paused until/i)).toBeInTheDocument();
    expect(screen.getByText(/signing in is not affected/i)).toBeInTheDocument();
    first.unmount();
    api.getTwoStepStatus.mockResolvedValue({ ...ON, locked_until: null,
                                            sign_in_locked_until: later });
    wrap(<TwoStepVerification />);
    expect(await screen.findByText(/signing in with a\s+code is paused until/i)).toBeInTheDocument();
    expect(screen.getByText(/change your password/i)).toBeInTheDocument();
  });

  it("says so when no other device was signed in", async () => {
    const { signedOutSentence } = await import("@/components/settings/TwoStepSection");
    expect(signedOutSentence(0)).toMatch(/nothing else was signed out/i);
    expect(signedOutSentence(1)).toMatch(/^1 other device or connected app was signed out/);
  });

  it("announces the server's sentence for a wrong password or code and switches nothing on", async () => {
    const user = userEvent.setup();
    api.startTotp.mockRejectedValueOnce(new ApiError(400, "Your password is incorrect.",
                                                    "two_step_password_incorrect"));
    wrap(<TwoStepVerification />);
    await user.click(await screen.findByRole("button", { name: /set up authenticator app/i }));
    await user.type(screen.getByLabelText(/confirm your password/i), "wrong-for-test");
    await user.click(screen.getByRole("button", { name: "Continue" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Your password is incorrect.");
    expect(screen.queryByTitle(/QR code/i)).not.toBeInTheDocument();
  });

  it("turning it off asks for the password and a current code", async () => {
    const user = userEvent.setup();
    api.getTwoStepStatus.mockResolvedValue(ON);
    api.turnOffTwoStep.mockResolvedValue({ status: "disabled", enabled: false,
                                          methods_removed: ["totp", "email"] });
    wrap(<TwoStepVerification />);
    expect(await screen.findByText(/recovery codes left: 8/i)).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: /turn off 2-step verification/i }));
    const form = screen.getByRole("form", { name: /turn off 2-step verification/i });
    const confirm = within(form).getByRole("button", { name: "Confirm" });
    expect(confirm).toBeDisabled();
    await user.type(within(form).getByLabelText("Password"), PASSWORD);
    const code = within(form).getByLabelText(/6-digit code from your authenticator app/i);
    expect(code).toHaveAttribute("autocomplete", "one-time-code");
    await user.type(code, "111222");
    await user.click(confirm);
    expect(api.turnOffTwoStep).toHaveBeenCalledWith(
      { password: PASSWORD, method: "totp", code: "111222" });
    expect(await screen.findByRole("status")).toHaveTextContent(/2-step verification is off/i);
  });

  it("new recovery codes can be proved with an emailed code, and replace the old ones", async () => {
    const user = userEvent.setup();
    api.getTwoStepStatus.mockResolvedValue(ON);
    api.sendActionCode.mockResolvedValue({ status: "sent", method: "email",
      destination: "a*****@example.com", expires_at: SOON(), resend_available_at: SOON() });
    api.regenerateRecoveryCodes.mockResolvedValue({ recovery_codes: CODES });
    wrap(<TwoStepVerification />);
    await user.click(await screen.findByRole("button", { name: /create new recovery codes/i }));
    const form = screen.getByRole("form", { name: /create new recovery codes/i });
    expect(within(form).getByText(/codes you saved before will stop working/i)).toBeInTheDocument();
    await user.type(within(form).getByLabelText("Password"), PASSWORD);
    await user.selectOptions(within(form).getByLabelText("Verify with"), "email");
    await user.click(within(form).getByRole("button", { name: "Send code" }));
    expect(api.sendActionCode).toHaveBeenCalledWith("email");
    // The cool-down is on the button.
    expect(await within(form).findByRole("button", { name: /send again \(wait/i })).toBeDisabled();
    await user.type(within(form).getByLabelText(/6-digit code from the email/i), "333444");
    await user.click(within(form).getByRole("button", { name: "Confirm" }));
    expect(api.regenerateRecoveryCodes).toHaveBeenCalledWith(
      { password: PASSWORD, method: "email", code: "333444" });
    expect(await screen.findByRole("list", { name: "Recovery codes" })).toBeInTheDocument();
  });

  it("removing one method names it and sends the proof", async () => {
    const user = userEvent.setup();
    api.getTwoStepStatus.mockResolvedValue(ON);
    api.removeTwoStepMethod.mockResolvedValue({ status: "method_removed", enabled: true,
                                               methods_removed: ["email"] });
    wrap(<TwoStepVerification />);
    await user.click(await screen.findByRole("button", { name: /remove email code/i }));
    const form = screen.getByRole("form", { name: /remove email code/i });
    await user.type(within(form).getByLabelText("Password"), PASSWORD);
    await user.selectOptions(within(form).getByLabelText("Verify with"), "recovery");
    await user.type(within(form).getByLabelText("Recovery code"), CODES[0]);
    await user.click(within(form).getByRole("button", { name: "Confirm" }));
    expect(api.removeTwoStepMethod).toHaveBeenCalledWith(
      "email", { password: PASSWORD, method: "recovery", code: CODES[0] });
    expect(await screen.findByRole("status")).toHaveTextContent(/still on/i);
  });

  it("drops what is on screen when the session ends", async () => {
    const user = userEvent.setup();
    api.startTotp.mockResolvedValue({
      secret: SECRET, otpauth_uri: URI, issuer: "Vectorae", account: "a@example.com",
      digits: 6, period_seconds: 30, expires_in_seconds: 600 });
    wrap(<TwoStepVerification />);
    await user.click(await screen.findByRole("button", { name: /set up authenticator app/i }));
    await user.type(screen.getByLabelText(/confirm your password/i), PASSWORD);
    await user.click(screen.getByRole("button", { name: "Continue" }));
    expect(await screen.findByLabelText("Authenticator key")).toHaveTextContent(SECRET);
    act(() => { window.dispatchEvent(new Event(SESSION_ENDED_EVENT)); });
    await waitFor(() => expect(screen.queryByLabelText("Authenticator key")).not.toBeInTheDocument());
    expect(screen.queryByText(SECRET)).not.toBeInTheDocument();
  });
});

describe("step-up fields on another screen", () => {
  it("load the account's methods and send a code on request", async () => {
    const user = userEvent.setup();
    api.getTwoStepStatus.mockResolvedValue({ ...ON, preferred: "email" });
    api.sendActionCode.mockResolvedValue({ status: "sent", method: "email",
      destination: "a*****@example.com", expires_at: SOON(), resend_available_at: SOON() });
    function Host() {
      const [value, setValue] = React.useState<TwoStepCodeValue>({ method: "totp", code: "" });
      return <><TwoStepStepUp value={value} onChange={setValue} /><output>{value.method}:{value.code}</output></>;
    }
    render(<Host />);
    const group = await screen.findByRole("group", { name: "2-step verification" });
    await user.click(await within(group).findByRole("button", { name: "Send code" }));
    expect(api.sendActionCode).toHaveBeenCalledWith("email");
    expect(await within(group).findByRole("status")).toHaveTextContent(/a\*+@example\.com/);
    await user.type(within(group).getByLabelText(/6-digit code from the email/i), "909090");
    expect(screen.getByText("email:909090")).toBeInTheDocument();
  });
});

describe("the code step of signing in", () => {
  const challenge: TwoStepChallenge = {
    two_factor_required: true, challenge: "challenge-for-tests",
    methods: ["totp", "email", "sms"], preferred: "totp",
  };
  const USER = { id: "u1", email: "a@example.com" } as never;

  function mount(over: Partial<TwoStepChallenge> = {}) {
    const onSignedIn = vi.fn();
    const onRestart = vi.fn();
    render(<TwoStepSignIn challenge={{ ...challenge, ...over }} onSignedIn={onSignedIn}
                          onRestart={onRestart} />);
    return { onSignedIn, onRestart };
  }

  it("starts on the preferred method with a labelled one-time-code input", async () => {
    const user = userEvent.setup();
    api.completeTwoStepLogin.mockResolvedValue(USER);
    const { onSignedIn } = mount();
    const input = screen.getByLabelText(/6-digit code from your authenticator app/i);
    expect(input).toHaveAttribute("autocomplete", "one-time-code");
    expect(screen.queryByRole("button", { name: "Send code" })).not.toBeInTheDocument();
    await user.type(input, "123456");
    await user.click(screen.getByRole("button", { name: /verify and sign in/i }));
    expect(api.completeTwoStepLogin).toHaveBeenCalledWith("challenge-for-tests", "totp", "123456");
    await waitFor(() => expect(onSignedIn).toHaveBeenCalledWith(USER));
    expect(storedText()).not.toContain("challenge-for-tests");
    expect(storedText()).not.toContain("123456");
  });

  it.each([["email", /use email code/i, /6-digit code from the email/i],
           ["sms", /use text message code/i, /6-digit code from the text message/i]] as const)(
    "switching to %s sends a code and shows the cool-down", async (name, link, label) => {
      const user = userEvent.setup();
      api.sendLoginCode.mockResolvedValue({ status: "sent", method: name,
        destination: "m*****", expires_at: SOON(), resend_available_at: SOON() });
      api.completeTwoStepLogin.mockResolvedValue(USER);
      const { onSignedIn } = mount();
      await user.click(screen.getByRole("button", { name: link }));
      await user.click(screen.getByRole("button", { name: "Send code" }));
      expect(api.sendLoginCode).toHaveBeenCalledWith("challenge-for-tests", name);
      expect(await screen.findByRole("status")).toHaveTextContent(/a code was sent to m\*+/i);
      expect(screen.getByRole("button", { name: /send again \(wait/i })).toBeDisabled();
      await user.type(screen.getByLabelText(label), "777888");
      await user.click(screen.getByRole("button", { name: /verify and sign in/i }));
      expect(api.completeTwoStepLogin).toHaveBeenCalledWith("challenge-for-tests", name, "777888");
      await waitFor(() => expect(onSignedIn).toHaveBeenCalled());
    });

  it("a recovery code can be used instead", async () => {
    const user = userEvent.setup();
    api.completeTwoStepLogin.mockResolvedValue(USER);
    mount();
    await user.click(screen.getByRole("button", { name: /use a recovery code/i }));
    const input = screen.getByLabelText("Recovery code");
    expect(input).toHaveAttribute("autocomplete", "one-time-code");
    await user.type(input, CODES[2]);
    await user.click(screen.getByRole("button", { name: /verify and sign in/i }));
    expect(api.completeTwoStepLogin).toHaveBeenCalledWith("challenge-for-tests", "recovery", CODES[2]);
  });

  it("a wrong code is announced, the field is emptied and the step stays", async () => {
    const user = userEvent.setup();
    api.completeTwoStepLogin.mockRejectedValueOnce(
      new ApiError(400, "That code is not right. Check it and try again.", "two_step_code_invalid"));
    const { onRestart, onSignedIn } = mount();
    const input = screen.getByLabelText(/6-digit code from your authenticator app/i);
    await user.type(input, "000000");
    await user.click(screen.getByRole("button", { name: /verify and sign in/i }));
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("That code is not right. Check it and try again.");
    expect(input).toHaveValue("");
    expect(input).toHaveAttribute("aria-invalid", "true");
    expect(input).toHaveAttribute("aria-describedby", alert.id);
    expect(onRestart).not.toHaveBeenCalled();
    expect(onSignedIn).not.toHaveBeenCalled();
  });

  it("a lockout shows the server's sentence and how long to wait", async () => {
    const user = userEvent.setup();
    api.completeTwoStepLogin.mockRejectedValueOnce(
      new ApiError(429, "Too many wrong codes. Try again later.", "two_step_locked", 840));
    mount();
    await user.type(screen.getByLabelText(/6-digit code/i), "000000");
    await user.click(screen.getByRole("button", { name: /verify and sign in/i }));
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "Too many wrong codes. Try again later. (wait 14 minutes)");
  });

  it("an expired sign-in goes back to the password step with the server's sentence", async () => {
    const user = userEvent.setup();
    api.completeTwoStepLogin.mockRejectedValueOnce(new ApiError(
      400, "This sign-in has expired or was already used. Sign in again.",
      "two_step_challenge_invalid"));
    const { onRestart } = mount();
    await user.type(screen.getByLabelText(/6-digit code/i), "123456");
    await user.click(screen.getByRole("button", { name: /verify and sign in/i }));
    await waitFor(() => expect(onRestart).toHaveBeenCalledWith(
      "This sign-in has expired or was already used. Sign in again."));
  });

  it("a refused send (limit reached) is announced", async () => {
    const user = userEvent.setup();
    api.sendLoginCode.mockRejectedValueOnce(new ApiError(
      429, "Too many codes were sent to this account in the last hour.", "two_step_send_limit", 120));
    mount({ preferred: "email" });
    await user.click(screen.getByRole("button", { name: "Send code" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(/too many codes were sent.*wait 2 minutes/i);
  });
});

describe("the sign-in page", () => {
  const challenge: TwoStepChallenge = {
    two_factor_required: true, challenge: "challenge-for-tests", methods: ["totp"],
    preferred: "totp",
  };

  async function enterPassword() {
    const user = userEvent.setup();
    window.history.replaceState(null, "", "/login");
    render(<LoginPage />);
    await user.type(await screen.findByLabelText(/email/i), "a@example.com");
    await user.type(screen.getByLabelText(/^password/i), PASSWORD);
    await user.click(screen.getByRole("button", { name: /^sign in$/i }));
    return user;
  }

  it("shows the code step when the server asks for it, then signs in", async () => {
    login.mockRejectedValueOnce(new twoStep.TwoStepRequiredError(challenge));
    api.completeTwoStepLogin.mockResolvedValue({
      email: "a@example.com", email_verified: true, identity_required: false,
      identity_complete: true, phone_verified: true, has_active_plan: true, is_admin: false,
    } as never);
    const user = await enterPassword();
    expect(login).toHaveBeenCalledWith("a@example.com", PASSWORD, true);
    expect(await screen.findByRole("heading", { name: "2-step verification" })).toBeInTheDocument();
    expect(screen.queryByLabelText(/^password/i)).not.toBeInTheDocument();
    expect(replace).not.toHaveBeenCalled();
    await user.type(screen.getByLabelText(/6-digit code/i), "123456");
    await user.click(screen.getByRole("button", { name: /verify and sign in/i }));
    await waitFor(() => expect(replace).toHaveBeenCalledTimes(1));
    expect(storedText()).not.toContain("challenge-for-tests");
  });

  it("returns to an empty password step when the sign-in has expired", async () => {
    login.mockRejectedValueOnce(new twoStep.TwoStepRequiredError(challenge));
    api.completeTwoStepLogin.mockRejectedValueOnce(new ApiError(
      400, "This sign-in has expired or was already used. Sign in again.",
      "two_step_challenge_invalid"));
    const user = await enterPassword();
    await user.type(await screen.findByLabelText(/6-digit code/i), "123456");
    await user.click(screen.getByRole("button", { name: /verify and sign in/i }));
    expect(await screen.findByRole("alert")).toHaveTextContent(/expired or was already used/i);
    expect(screen.getByLabelText(/^password/i)).toHaveValue("");
    expect(replace).not.toHaveBeenCalled();
  });

  // Security review M2: a suspended account is refused at sign-in itself
  // (after the password), with the API's fixed 403 "account suspended".
  it("tells a suspended account so in a sentence, at the password step", async () => {
    login.mockRejectedValueOnce(new ApiError(403, "account suspended"));
    await enterPassword();
    expect(await screen.findByRole("alert")).toHaveTextContent(
      /this account is suspended, so it cannot be signed in to/i);
    expect(screen.queryByRole("heading", { name: "2-step verification" })).not.toBeInTheDocument();
    expect(replace).not.toHaveBeenCalled();
  });

  it("goes back to the password step when the account is suspended before the code", async () => {
    login.mockRejectedValueOnce(new twoStep.TwoStepRequiredError(challenge));
    api.completeTwoStepLogin.mockRejectedValueOnce(new ApiError(403, "account suspended"));
    const user = await enterPassword();
    await user.type(await screen.findByLabelText(/6-digit code/i), "123456");
    await user.click(screen.getByRole("button", { name: /verify and sign in/i }));
    expect(await screen.findByRole("alert")).toHaveTextContent(/this account is suspended/i);
    expect(screen.getByLabelText(/^password/i)).toHaveValue("");
    expect(replace).not.toHaveBeenCalled();
  });
});
