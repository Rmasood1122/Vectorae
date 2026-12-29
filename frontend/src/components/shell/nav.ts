import {
  AlarmClock,
  BarChart3,
  Building2,
  CalendarDays,
  CircleHelp,
  ClipboardList,
  DollarSign,
  GraduationCap,
  HandCoins,
  Inbox,
  KanbanSquare,
  LayoutGrid,
  MailQuestion, Mails,
  Megaphone,
  Network,
  Route,
  Settings,
  Stethoscope,
  UserCircle,
  Users,
  Users2,
  Video,
  type LucideIcon,
} from "lucide-react";

export interface NavItem {
  href: string;
  label: string;
  icon: LucideIcon;
  /** A few words under the label, where the menu has room for them. */
  hint?: string;
}

/** Nav sections per project knowledge section H. */
export const NAV: NavItem[] = [
  { href: "/pipeline", label: "Pipeline", icon: KanbanSquare },
  // Global leads list: every lead across all strategies, searchable, with
  // per-lead profile pages. Sits after Pipeline because "who do I have"
  // comes right after "where are they in the funnel".
  { href: "/leads", label: "Leads", icon: Users2 },
  // Part 1 Feature 6: every reply on every channel, threaded by person.
  // Second, next to Pipeline, because those are the two screens opened every
  // morning -- one is "who should I contact", the other is "who is waiting on
  // me". The mobile bar scrolls horizontally, so an eleventh entry costs a
  // swipe rather than a hidden destination.
  { href: "/inbox", label: "Inbox", icon: Inbox },
  // Needs approval: everything on the account that waits for a person, in
  // one place — today's send approval, held messages, copy-check holds,
  // drafted replies, sequence launches (docs/features/needs-approval-tab.md).
  { href: "/pending", label: "Needs approval", icon: ClipboardList },
  // M9. Sits next to Pipeline because they are the same data seen two
  // ways -- the kanban for working a handful of leads by hand, the CRM
  // for the dashboard view and for editing hundreds at a time. Pipeline
  // stays first: it is the screen people open every morning.
  { href: "/crm", label: "CRM", icon: LayoutGrid },
  { href: "/campaigns", label: "Campaigns", icon: Megaphone },
  // How many emails a week, from which mailboxes (docs/features/mailbox-planner.md).
  { href: "/mailboxes", label: "Mailboxes", icon: Mails },
  // Engagement Hub. Placed immediately after Campaigns and in this order
  // because that is the order the work happens in: a campaign produces a
  // booking, a booking produces a meeting. Both sit ABOVE Strategies, which is
  // a screen you visit while setting up and rarely afterwards, whereas these
  // two are opened on the days you have calls.
  { href: "/calendar", label: "Calendar", icon: CalendarDays },
  { href: "/meetings", label: "Meetings", icon: Video },
  { href: "/strategies", label: "Strategies", icon: Route },
  { href: "/analytics", label: "Analytics", icon: BarChart3 },
  // Every bounce, unsent email, dropped lead and unsubscribe, with the reason
  // (app/services/why_report.py). After Analytics: that says how many, this why.
  { href: "/why", label: "Why", icon: CircleHelp, hint: "What failed, and the reason" },
  // Emails whose sending broke off: the owner says whether each one went out
  // (docs/features/interrupted-emails.md).
  { href: "/interrupted", label: "Interrupted", icon: MailQuestion, hint: "Did these emails go out?" },
  // Emails whose time has passed: pick a new time for one or all of them.
  { href: "/overdue", label: "Late emails", icon: AlarmClock, hint: "Give them a new time" },
  // Private LinkedIn network (Growth+ and Pay per meeting). The page itself explains the upgrade.
  { href: "/network", label: "Network", icon: Network },
  // Feature 2. Sits before Settings, not after: Settings is the conventional
  // last item, and burying the tutorials below it is the fastest way to make
  // sure nobody finds them. On mobile this is the 6th of 7 bottom tabs --
  // CRM made it seven, which is tight at 360px but still tappable.
  { href: "/learn", label: "Learn", icon: GraduationCap },
  // Feature Group 8: members, approvals, white label.
  { href: "/team", label: "Team", icon: Users },
  // Part 1 Feature 11: the agency's clients -- separate reporting, separate
  // sending-domain pools, separate invoices. Next to Team because both are
  // "who is this account for", not "what is it doing today".
  { href: "/clients", label: "Clients", icon: Building2 },
  // Commissions: who chatted with and closed each won client, what the
  // client paid, and what each employee is owed (docs/features/commissions.md).
  // Next to Clients: both are about the money the agency's clients bring in.
  { href: "/commissions", label: "Commissions", icon: HandCoins },
  { href: "/usage", label: "Usage", icon: DollarSign },
  // The Doctor: what is stopping leads, sending or research, with the fix
  // (app/services/doctor.py). Next to Usage: both answer "is my account OK".
  { href: "/doctor", label: "Doctor", icon: Stethoscope },
  { href: "/profile", label: "Profile", icon: UserCircle },
  { href: "/settings", label: "Settings", icon: Settings },
];
