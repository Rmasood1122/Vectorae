/** The Doctor page: findings grouped by category with their fix, the repair
 *  button only for managers when something is auto-fixable, and the record of
 *  what the Doctor did. Also covers PR4's per-finding fix action (preview
 *  then a separate explicit apply) for the pipeline-health findings PR2/PR2b
 *  wired, and that the two report-only findings render no button at all
 *  (docs/features/pipeline-health-checks.md). */
import { beforeEach, describe, expect, it, vi } from "vitest";
import React from "react";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";

import { ApiError } from "@/lib/api/client";

vi.mock("@/lib/api/doctor", async (orig) => ({
  ...(await orig<typeof import("@/lib/api/doctor")>()),
  getDoctor: vi.fn(),
  runDoctorFixes: vi.fn(),
  runDoctorFix: vi.fn(),
}));
import { getDoctor, runDoctorFix, runDoctorFixes, type DoctorReport } from "@/lib/api/doctor";
import DoctorPage from "@/app/(app)/doctor/page";

const stuck: DoctorReport = {
  checked_at: "2026-11-09T10:00:00Z",
  status: "critical",
  summary: { critical: 1, warning: 1, info: 0 },
  autofix_enabled: true,
  checks_failed: [],
  can_fix: true,
  findings: [
    { code: "pipeline_stuck", category: "leads", severity: "critical",
      title: "Research for “Fire ITM” has made no progress for 120 minutes.",
      detail: null, fix: "The Doctor restarts it automatically.", link: "/strategies/detail?id=s1",
      count: null, strategy_id: "s1", auto_fix: "resume_stuck_pipeline" },
    { code: "provider_paused_apollo", category: "limits", severity: "warning",
      title: "Apollo (lead search) is paused for about 4 more minute(s).",
      detail: null, fix: "Nothing to do: it resumes by itself.", link: null,
      count: null, strategy_id: null, auto_fix: null },
  ],
  actions: [],
};

/** PR1's six pipeline-health finding codes (seven, counting
 *  leads_recoverable/leads_stranded as the two that share one fix): one
 *  mutating-fixable (leads_recoverable), one report-only (sequences_overlap)
 *  and one pointer-only (smtp_pool_exhausted), both "sending" so the
 *  category grouping itself is also exercised. */
const pipelineHealth: DoctorReport = {
  checked_at: "2026-11-30T10:00:00Z",
  status: "warning",
  summary: { critical: 0, warning: 2, info: 0 },
  autofix_enabled: true,
  checks_failed: [],
  can_fix: true,
  findings: [
    { code: "leads_recoverable", category: "leads", severity: "warning",
      title: "“Fire ITM” has 3 dropped lead(s) that can be recovered.",
      detail: "Dropped by a provider or data failure, not by a person's decision.",
      fix: null, link: "/strategies/detail?id=s2", count: 3, strategy_id: "s2", auto_fix: null },
    { code: "sequences_overlap", category: "sending", severity: "warning",
      title: "“Fire ITM” has 2 active sequences enrolling the same lead(s).",
      detail: "2 lead(s) are enrolled in more than one sequence at once.",
      fix: null, link: "/strategies/detail?id=s2", count: 2, strategy_id: "s2", auto_fix: null },
    { code: "smtp_pool_exhausted", category: "sending", severity: "warning",
      title: "No connected mailbox can send right now.",
      detail: "1 of 2 mailbox(es) are active, and every one is at its daily sending limit "
             + "right now.",
      fix: null, link: "/settings?tab=integrations", count: null, strategy_id: null,
      auto_fix: null },
  ],
  actions: [],
};

function renderPage() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(<QueryClientProvider client={client}><DoctorPage /></QueryClientProvider>);
}

describe("Doctor page", () => {
  beforeEach(() => vi.clearAllMocks());

  it("groups findings by category with their fix", async () => {
    vi.mocked(getDoctor).mockResolvedValue(stuck);
    renderPage();
    expect(await screen.findByLabelText("Leads & research")).toHaveTextContent(/no progress/);
    expect(screen.getByLabelText("Limits")).toHaveTextContent(/resumes by itself/);
    expect(screen.getByRole("link", { name: "Fix this" })).toHaveAttribute(
      "href", "/strategies/detail?id=s1");
  });

  it("runs the repairs and shows what the Doctor did", async () => {
    vi.mocked(getDoctor).mockResolvedValue(stuck);
    vi.mocked(runDoctorFixes).mockResolvedValue({
      ...stuck, status: "warning", findings: [stuck.findings[1]],
      actions: [{ id: "a1", code: "resume_stuck_pipeline", outcome: "applied",
                  detail: "Restarted research for “Fire ITM”.", strategy_id: "s1",
                  created_at: "2026-11-09T10:01:00Z" }],
    });
    renderPage();
    fireEvent.click(await screen.findByRole("button", { name: /fix what can be fixed/i }));
    expect(await screen.findByLabelText("What the Doctor did")).toHaveTextContent(/Restarted/);
    await waitFor(() => expect(screen.queryByRole("button")).toBeNull());
  });

  it("hides the repair button from members who cannot run it", async () => {
    vi.mocked(getDoctor).mockResolvedValue({ ...stuck, can_fix: false });
    renderPage();
    await screen.findByLabelText("Leads & research");
    expect(screen.queryByRole("button")).toBeNull();
  });

  it("says so when nothing is wrong", async () => {
    vi.mocked(getDoctor).mockResolvedValue({
      ...stuck, status: "healthy", findings: [], summary: { critical: 0, warning: 0, info: 0 },
    });
    renderPage();
    expect(await screen.findByRole("status")).toHaveTextContent(/Everything is working/);
  });
});

/** PR4: the per-finding fix action for PR1/PR2/PR2b's pipeline-health
 *  findings (docs/features/pipeline-health-checks.md). */
describe("Doctor page: pipeline-health fix actions", () => {
  beforeEach(() => vi.clearAllMocks());

  it("renders the new pipeline-health finding categories", async () => {
    vi.mocked(getDoctor).mockResolvedValue(pipelineHealth);
    renderPage();

    const leadsSection = await screen.findByLabelText("Leads & research");
    expect(leadsSection).toHaveTextContent(/dropped lead/);
    const sendingSection = screen.getByLabelText("Sending");
    expect(sendingSection).toHaveTextContent(/active sequences enrolling/);
    expect(sendingSection).toHaveTextContent(/No connected mailbox can send/);
  });

  it("previews a fixable finding before applying it, as two separate explicit calls", async () => {
    vi.mocked(getDoctor).mockResolvedValue(pipelineHealth);
    vi.mocked(runDoctorFix)
      .mockResolvedValueOnce({ finding_code: "leads_recoverable", applied: false,
                               dry_run: true, recovered: 3 })
      .mockResolvedValueOnce({ finding_code: "leads_recoverable", applied: true,
                               dry_run: false, recovered: 3 });
    renderPage();

    const action = await screen.findByTestId("fix-action-leads_recoverable");
    fireEvent.click(within(action).getByRole("button", { name: "Preview this fix" }));

    await waitFor(() => expect(runDoctorFix).toHaveBeenCalledTimes(1));
    expect(runDoctorFix).toHaveBeenNthCalledWith(1, "leads_recoverable",
      expect.objectContaining({ dry_run: true, strategy_id: "s2" }));
    expect(await within(action).findByText(/Preview: recovered: 3/)).toBeTruthy();

    // The apply step is a SEPARATE explicit action: no dry_run=false call has
    // happened just from previewing.
    expect(runDoctorFix).not.toHaveBeenCalledWith("leads_recoverable",
      expect.objectContaining({ dry_run: false }));
    fireEvent.click(within(action).getByRole("button", { name: "Apply this fix" }));

    await waitFor(() => expect(runDoctorFix).toHaveBeenCalledTimes(2));
    expect(runDoctorFix).toHaveBeenNthCalledWith(2, "leads_recoverable",
      expect.objectContaining({ dry_run: false, strategy_id: "s2" }));
    expect(await within(action).findByText(/Applied: recovered: 3/)).toBeTruthy();
  });

  it("the smtp pool pointer finding has one check step and never an apply button", async () => {
    vi.mocked(getDoctor).mockResolvedValue(pipelineHealth);
    vi.mocked(runDoctorFix).mockResolvedValueOnce({
      finding_code: "smtp_pool_exhausted", applied: false,
      note: "Report-only: no safe automatic fix exists for a custom SMTP pool.",
      deactivated: [{ id: "a1", email_address: "dead@mail.example.com" }],
      active_but_capped: [],
      reactivate_route: "PATCH /smtp-accounts/{id}", reactivate_body: { is_active: true },
    });
    renderPage();

    const action = await screen.findByTestId("fix-action-smtp_pool_exhausted");
    fireEvent.click(within(action).getByRole("button", { name: "Check mailbox pool" }));

    expect(await within(action).findByText(/dead@mail.example.com/)).toBeTruthy();
    expect(within(action).queryByRole("button", { name: /apply/i })).toBeNull();
    expect(runDoctorFix).toHaveBeenCalledTimes(1);
    expect(runDoctorFix).toHaveBeenCalledWith("smtp_pool_exhausted",
      expect.objectContaining({ dry_run: true, strategy_id: null }));
  });

  it("shows no action button for a report-only finding, with a note explaining why", async () => {
    vi.mocked(getDoctor).mockResolvedValue(pipelineHealth);
    renderPage();

    const sendingSection = await screen.findByLabelText("Sending");
    const overlapItem = within(sendingSection).getByText(/active sequences enrolling/)
      .closest("li") as HTMLElement;
    expect(within(overlapItem).queryByRole("button")).toBeNull();
    expect(overlapItem).toHaveTextContent(/needs a decision/);

    // The pointer-fixable finding in the SAME section does get a button --
    // proving the absence above is deliberate, not a rendering fluke.
    const smtpItem = within(sendingSection).getByText(/No connected mailbox/)
      .closest("li") as HTMLElement;
    expect(within(smtpItem).getByRole("button")).toBeTruthy();
  });

  it("hides every per-finding fix action from members who cannot run one", async () => {
    vi.mocked(getDoctor).mockResolvedValue({ ...pipelineHealth, can_fix: false });
    renderPage();

    await screen.findByLabelText("Leads & research");
    expect(screen.queryByTestId("fix-action-leads_recoverable")).toBeNull();
    expect(screen.queryByTestId("fix-action-smtp_pool_exhausted")).toBeNull();
    // The report-only note is informational, not permission-gated -- it
    // still explains there is deliberately no fix here either way.
    expect(screen.getByLabelText("Sending")).toHaveTextContent(/needs a decision/);
  });

  it("shows a sensible message when the fix call is refused, not a raw error dump", async () => {
    vi.mocked(getDoctor).mockResolvedValue(pipelineHealth);
    vi.mocked(runDoctorFix).mockRejectedValue(new ApiError(
      422,
      "'leads_recoverable' is report-only by product decision; no safe automatic fix "
        + "exists for it.",
      "finding_has_no_fix",
    ));
    renderPage();

    const action = await screen.findByTestId("fix-action-leads_recoverable");
    fireEvent.click(within(action).getByRole("button", { name: "Preview this fix" }));

    const alert = await within(action).findByRole("alert");
    expect(alert).toHaveTextContent(/report-only by product decision/);
    expect(alert.textContent).not.toMatch(/\[object Object\]/);
    // Nothing moved to a preview/apply state on a refusal.
    expect(within(action).queryByRole("button", { name: "Apply this fix" })).toBeNull();
  });
});
