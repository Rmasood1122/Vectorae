/**
 * The product must read plainly.
 *
 * A founder could not tell from his own Pipeline board what "Enriched" meant,
 * or why 453 leads said "Dropped". These tests pin the two things that made
 * that happen: raw database values reaching the screen, and three different
 * files each holding their own copy of the wording.
 */

import { describe, expect, it } from "vitest";

import {
  PLAIN_WORD,
  STAGE_HELP,
  STAGE_LABEL,
  stageHelp,
  stageLabel,
} from "@/lib/plainWords";
import { stageLabel as crmStageLabel } from "@/components/crm/dashboard/primitives";

/** Every value of the API's LeadStatus union (lib/api/types.ts). */
const ALL_STAGES = [
  "sourced", "enriched", "email_found", "verified", "flagged", "dropped",
  "contacted", "replied", "meeting_booked", "opportunity", "closed_won",
  "closed_lost", "disqualified",
] as const;

/** Words a reader still learning English cannot be expected to know. */
const JARGON = [
  "sourced", "enriched", "dropped", "flagged", "provenance", "cadence",
  "enrolment", "enrollment", "deliverability", "suppression", "attribution",
];

describe("every stage has plain words", () => {
  it.each(ALL_STAGES)("%s has a label and a help sentence", (stage) => {
    expect(STAGE_LABEL[stage]?.trim()).toBeTruthy();
    expect(STAGE_HELP[stage]?.trim()).toBeTruthy();
  });

  it("the stages whose raw value meant nothing to a reader were changed", () => {
    // NOT "every label must differ from its raw value". `email_found` ->
    // "Email found" and `meeting_booked` -> "Meeting booked" are already
    // plain English, and forcing them to differ would make them worse. The
    // rule is about the raw values a reader could NOT understand.
    const WERE_UNREADABLE = [
      "sourced", "enriched", "verified", "flagged", "dropped", "contacted",
      "opportunity", "disqualified",
    ] as const;
    for (const stage of WERE_UNREADABLE) {
      const dressedUp = stage.replace(/_/g, " ").toLowerCase();
      expect(STAGE_LABEL[stage].toLowerCase()).not.toBe(dressedUp);
    }
  });

  it("no label uses a word a learner would not know", () => {
    for (const stage of ALL_STAGES) {
      const label = STAGE_LABEL[stage].toLowerCase();
      for (const word of JARGON) {
        expect(label).not.toContain(word);
      }
    }
  });

  it("the three stages that confused a real person now explain themselves", () => {
    expect(STAGE_LABEL.enriched).toBe("Details added");
    expect(STAGE_LABEL.dropped).toBe("Stopped");
    expect(STAGE_LABEL.flagged).toBe("Needs your check");
    // The label must NOT name one cause: `dropped` is also set for an
    // opt-out, the do-not-contact list, a bounce, a duplicate, an exclusion
    // and a GDPR erasure. Saying "no email" would invite the user to find an
    // address by hand and re-import someone who asked not to be contacted.
    expect(STAGE_LABEL.dropped.toLowerCase()).not.toContain("email");
    // The help must offer the real range and point at the lead.
    expect(STAGE_HELP.dropped).toMatch(/several reasons/i);
    expect(STAGE_HELP.dropped).toMatch(/asked not to be contacted/i);
  });

  it("the stage that decides whether mail is sent says so", () => {
    expect(STAGE_LABEL.verified).toBe("Ready to send");
  });

  it("flagged does not promise a stop the send path does not keep", () => {
    // ENROLLABLE_STATUSES = {VERIFIED} blocks ENROLMENT only. A lead enrolled
    // while verified and then flagged still gets its queued steps:
    // outreach_tasks.py:1057 moves FLAGGED -> CONTACTED after a send. So the
    // copy may not say "nothing is sent".
    expect(STAGE_HELP.flagged.toLowerCase()).not.toMatch(/nothing is sent/);
    expect(STAGE_HELP.flagged).toMatch(/can still go out/i);
  });
});

describe("one list, not three", () => {
  it("the CRM table and the shared list are the same function", () => {
    // primitives.tsx used to keep its own copy that capitalised the raw
    // value. If someone re-adds one, these stop matching.
    for (const stage of ALL_STAGES) {
      expect(crmStageLabel(stage)).toBe(stageLabel(stage));
    }
  });
});

describe("an unknown stage never breaks a screen", () => {
  it("falls back to something readable", () => {
    expect(stageLabel("proposal_sent")).toBe("Proposal Sent");
    expect(stageHelp("proposal_sent")).toBe("");
  });
});

describe("the jargon list is usable", () => {
  it("maps each hard word to something simpler", () => {
    for (const [hard, plain] of Object.entries(PLAIN_WORD)) {
      expect(plain.trim()).toBeTruthy();
      expect(plain.toLowerCase()).not.toBe(hard.toLowerCase());
    }
  });
});
