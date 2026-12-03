/** `useToast()` (components/ui/toast.tsx) returns the context's default --
 *  a no-op -- unless a <ToastProvider> is mounted above it. `AppLayout`
 *  (app/(app)/layout.tsx) wrapped every page in <Shell> alone, so every
 *  caller of this hook (59 files: Settings' Microsoft 365 "Connect" button,
 *  campaigns, leads, pipeline, send-approval, ...) had its error/success
 *  toast silently swallowed app-wide -- clicking "Connect" on an
 *  unconfigured provider raised a 503, the page caught it and called
 *  toast(err.message, "error"), and nothing happened.
 *
 *  This is a DIFFERENT toast system from sonner's toast(): app/layout.tsx
 *  already fixed that one by mounting <Toaster> (see its own comment there),
 *  but that fix does not cover this hook -- ToastProvider has no renderer
 *  anywhere in the app. */
import { describe, expect, it, vi } from "vitest";
import React from "react";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

vi.mock("@/components/shell/Shell", () => ({
  Shell: ({ children }: { children: React.ReactNode }) => <>{children}</>,
}));

import AppLayout from "@/app/(app)/layout";
import { useToast } from "@/components/ui/toast";

function ToastButton() {
  const toast = useToast();
  return (
    <button
      onClick={() =>
        toast("Microsoft 365 is not configured on the server: set MICROSOFT_CLIENT_ID and MICROSOFT_CLIENT_SECRET.", "error")
      }
    >
      Connect
    </button>
  );
}

describe("AppLayout mounts a ToastProvider", () => {
  it("shows a toast pushed by a page nested inside it", async () => {
    render(
      <AppLayout>
        <ToastButton />
      </AppLayout>,
    );
    await userEvent.click(screen.getByRole("button", { name: "Connect" }));
    expect(
      await screen.findByText(
        "Microsoft 365 is not configured on the server: set MICROSOFT_CLIENT_ID and MICROSOFT_CLIENT_SECRET.",
      ),
    ).toBeInTheDocument();
  });
});
