/** Times typed into a datetime-local field. The field has no zone: what is
 *  typed is the clock time where the browser is. */

const two = (n: number) => String(n).padStart(2, "0");

/** "2026-12-29T15:00", the value a datetime-local field takes. */
export const toLocalInput = (at: Date) =>
  `${at.getFullYear()}-${two(at.getMonth() + 1)}-${two(at.getDate())}T${two(at.getHours())}:${two(at.getMinutes())}`;

/** Null when the field is empty or half filled. */
export function fromLocalInput(value: string): Date | null {
  const at = value ? new Date(value) : null;
  return at && !Number.isNaN(at.getTime()) ? at : null;
}

/** "2026-12-29T15:00:00-05:00", with the offset in force on that day. */
export function toOffsetIso(at: Date): string {
  const minutes = -at.getTimezoneOffset();
  const size = Math.abs(minutes);
  return `${toLocalInput(at)}:${two(at.getSeconds())}${minutes < 0 ? "-" : "+"}${two(Math.floor(size / 60))}:${two(size % 60)}`;
}

/** The next full hour that is at least 30 minutes away. */
export function nextFullHour(now: Date): Date {
  const at = new Date(now.getTime() + 30 * 60_000);
  if (at.getMinutes() || at.getSeconds() || at.getMilliseconds()) at.setHours(at.getHours() + 1, 0, 0, 0);
  return at;
}

/** "Tue, Dec 29, 3:00 PM" */
export const dayAndTime = (at: Date) => at.toLocaleString("en-US", {
  weekday: "short", month: "short", day: "numeric", hour: "numeric", minute: "2-digit",
});

export const localZone = () => Intl.DateTimeFormat().resolvedOptions().timeZone || "your local time";
