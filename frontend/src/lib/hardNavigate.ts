/** Leave the app with a full page load.
 *
 *  Used when a session ends: a client-side `router.replace` keeps the whole
 *  JavaScript heap -- module caches, component state, a loop that is still
 *  awaiting a request -- and the next account to sign in on this browser
 *  would inherit it. A real navigation is the one way to be sure none of it
 *  survives. Its own module so tests can replace it (jsdom cannot navigate). */
export function hardNavigate(path: string): void {
  window.location.assign(path);
}
