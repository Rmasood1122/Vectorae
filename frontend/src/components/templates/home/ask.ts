/** H, Ask: turns a typed question into one of the answers the screen knows.
 *  Word matching in the browser, no model call: nothing typed here is sent
 *  anywhere except a name, which searches the person's own leads. */

export type Answer =
  | { kind: "needs" | "replies" | "meetings" | "people" | "sending" }
  | { kind: "find"; text: string };

export const QUESTIONS: { text: string; answer: Answer }[] = [
  { text: "What needs me?", answer: { kind: "needs" } },
  { text: "Who replied?", answer: { kind: "replies" } },
  { text: "What calls do I have?", answer: { kind: "meetings" } },
  { text: "What is being sent?", answer: { kind: "sending" } },
  { text: "Who did you find?", answer: { kind: "people" } },
];

const RULES: [RegExp, Exclude<Answer, { kind: "find" }>["kind"]][] = [
  [/\b(pause|stop|resume|sending|sent|send|campaigns?|emails?|emailing)\b/, "sending"],
  [/\b(repl(y|ies|ied)|answer(ed)?|respon(d|ded|se))\b/, "replies"],
  [/\b(calls?|meetings?|calendar|booked|bookings?)\b/, "meetings"],
  [/\b(needs?|todo|to do|today|approve|approvals?|waiting|next)\b/, "needs"],
  [/\b(people|leads?|contacts?|prospects?|who)\b/, "people"],
];

export function readQuestion(raw: string): Answer | null {
  const text = raw.trim();
  if (!text) return null;
  const lower = text.toLowerCase();
  const rule = RULES.find(([pattern]) => pattern.test(lower));
  if (rule) return { kind: rule[1] };
  // Anything else is treated as a name or a company: "Dana", "find Acme".
  const name = text.replace(/^(find|show( me)?|search( for)?|open)\s+/i, "").replace(/[?.!]+$/, "").trim();
  return { kind: "find", text: name || text };
}
