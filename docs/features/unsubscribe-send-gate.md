# No email leaves without a working unsubscribe link

GAP-OUT-34, GAP-OUT-35, GAP-DELIV-03. Branch `claude/quirky-shannon-yy1bby`. Not merged, not deployed.
Always on. There is no switch that skips it.

## Deploy the API before the worker

The worker asks the API about every link. A new worker beside an old API gets HTTP 404 and
**holds every email** until the API is updated. Nothing is lost, and the emails go out by
themselves afterwards, but deploy `leadpilot-api` first and `leadpilot-worker` second. If
the API is rolled back, roll the worker back too. Render deploys both on one merge (M-35),
so a short hold is normal then.

The migration (0148) must have run before the worker starts. The API runs it on boot.

## What is checked

`app/services/unsubscribe_gate.py`, on every email a campaign, a reply draft or a meeting
follow-up sends:

1. **`preflight`**, before the message is claimed: make the link, open it.
2. **`arm`**, after the last edit to the text: our link is in it, for this lead.
3. **`check_wire`**, in the Gmail, Microsoft 365 and SMTP channels, on the exact bytes: a
   link the reader can see in the text and in the HTML part, both one-click headers
   (R-L2), one and the same token in all of them, https, and the host we expect.

Opening the link is `GET {host}/unsubscribe-check/{token}`. The API reads the token with its
own keys and answers `{"ok": true}`. It looks nobody up and changes nothing. That catches a
page that is down and a worker whose encryption key differs from the API's (GAP-SEC-09).
An operator can switch off this one request with `unsubscribe_live_check_enabled`. The
other checks stay.

An email that reaches a channel with no clearance from steps 1 and 2 is refused
(`not_cleared`), so a new send path cannot skip the gate by forgetting it.

### "A link the reader can see"

`app/services/visible_links.py` reads the HTML: the link must be an anchor with text in it (an
image alone does not count), and not hidden by an attribute or an inline style
(`display:none`, zero size, zero opacity, text in the colour of its own background). Rules
in a `<style>` block are **not** evaluated.

### Text that lost its link

- **Approved text** is sent as approved. If a reviewer removed the footer, our legal footer
  (postal address and checked link) is put back under it and stored. If they deleted only
  the link, the rest of the old footer is replaced, so the address is printed once.
- **Approved text with another contact's link** (pasted from another email) goes back to
  the review queue with the words as approved and the reason, and its owner is told once.
  They delete the link and approve again; the right one is added. It used to wait for ever,
  because approved text could not be edited again.
- **A meeting follow-up draft** used to go out with no unsubscribe link at all. It now gets
  the footer, an anchor when its HTML shows the link as plain text, and a text part when it
  has only HTML.
- **Text a model just wrote** is held and written again at the next try.

## What happens when a check fails

The message goes back to `scheduled` with `messages.error` starting
`unsubscribe_check_failed: `. It is never sent and never failed for good. The next try is
after 15 minutes, doubling up to 6 hours. A fault in the text waits 24 hours.

| Code | What it means | What to do |
|---|---|---|
| `page_down` | the API did not answer, or answered 5xx | restore the API |
| `api_outdated` | our API answered 404 | deploy the API, then the worker |
| `key_mismatch` | the API answered 400 | give both services the same `ENCRYPTION_KEY` and `LINK_TOKEN_KEY` |
| `not_https` | the public address is not https | set `PUBLIC_BASE_URL` or `LINK_BASE_URL` on both services |
| `live_check_failed` | it answered as something else | see the text |

### Who is told

When **our own** page fails, all email waits, so (`app/services/unsubscribe_outage.py`):

- the owner of each account with waiting email gets **one** notification per outage, not one
  per email, and at most one in 6 hours when the page comes and goes. An outage that starts
  sooner and lasts is told when the 6 hours are up;
- `GET /health` turns `degraded` and shows `unsubscribe_page` with the code and the start.
  The field is there only while an outage lasts;
- the outage ends with the next check that works. While one is on record every dispatch
  sweep asks again, so it does not wait for the next email.

The record is in Redis. With Redis down, each process keeps its own copy.

## Links on the sender's own domain

Mail from `someone@example.com` with links on another domain looks borrowed. Settings >
Integrations > **Link domain** lists every sending domain, warns when the two do not match,
and lets the owner choose a host inside it, such as `links.example.com`. While that host is
verified and working, the unsubscribe link, its header, the open pixel and tracked links
use it. OAuth redirect addresses never do (GAP-DELIV-02).

### Steps for the operator

1. The owner saves `links.example.com` in Settings and presses **Verify**.
2. If the page asks for it, add the **TXT** record it shows, at `_vectorae.example.com`.
   Keep it there.
3. Add the **CNAME** record it shows, from `links.example.com` to the API's public host.
4. In Render, on the **API** service, add `links.example.com` as a custom domain. This gets
   the certificate. Without it the check fails although DNS is right.
5. Press **Verify** again.

Keep the records after you stop using a host: emails already delivered still point at it.

### Whose domain it is

The API answers for every account on any host, so a working host proves nothing about its
owner. A mailbox proves little by itself: it is an address and a server somebody typed.
One of these is needed first:

- a connected Google mailbox on the domain;
- a connected Microsoft mailbox whose **sign-in name** is on the domain;
- an SMTP mailbox on the domain that can log in now, at Google, at Microsoft, or at a server
  inside the domain itself. A login at any other server is not accepted, because the user
  chose that server. Mailboxes at other hosts, Namecheap Private Email among them, need
  the TXT record;
- the TXT record, whose value belongs to one account.

The TXT record is the stronger proof. It takes a host back from an account that verified it
without one. An account whose own record is still published keeps the host.

### When a verified host stops working

One bad answer holds that email and is counted. Failures less than 5 minutes apart count
once. After 3 in a row, new emails use the deployment's own host again and Settings says
"Check failed". The existing mailbox-health sweep
(`leadpilot.deliverability.refresh_mailbox_health`, about every 4 hours) asks again until it
answers, and then the host is used again. Nobody has to press anything.

## Known limits

- The bytes check runs inside three channels. Nine older test files drive a channel directly
  with a bare email that no campaign could send; `tests/conftest.py`
  (bare_mail_in_channel_tests) lets those files alone past it. Three of them are sealed.
- Nothing was sent to a real mailbox, and no real host was verified.
- One more HTTP request per email. A down page is remembered for 60 seconds.

## Evidence

```
python3 -m pytest tests/test_unsubscribe_gate.py tests/test_link_domains.py tests/test_status_public.py -q
```
With a local API, PostgreSQL 16, Redis and a local SMTP server, the real send task sent one
email after asking the running API. With the API stopped, two emails were held and one
notification was queued. After the restart both went out.
