/** Fired on `window` whenever this tab's session ends or is replaced: sign
 *  out, a refused refresh (401), a password change, account deletion, a
 *  password reset, and a sign-in (which replaces whoever was signed in).
 *  Dispatched by lib/api/client.ts `announceSessionEnded`.
 *
 *  Everything that holds one account's data in memory listens for it -- the
 *  React Query cache (components/providers/QueryProvider.tsx), the /auth/me
 *  cache (lib/stores/authStore.ts) and the app shell, which leaves for
 *  /login -- so the next account to sign in on this browser never sees the
 *  previous one's rows. Its own module so the shell can listen without
 *  importing the API client. */
export const SESSION_ENDED_EVENT = "vectorae:session-ended";
