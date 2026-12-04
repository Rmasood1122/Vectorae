---
id: account-security
title: Account security, sign-in and API keys
audience: customer
last_verified: 2026-12-04
owner: help-center
sources:
  - app/api/auth.py
  - app/services/auth.py
  - app/services/auth_sessions.py
  - app/services/password_reset.py
  - app/config.py
  - app/core/rate_limiting.py
  - app/services/network_guard.py
  - app/services/api_keys.py
  - app/api/api_keys.py
  - app/api/account_security.py
  - app/services/account_security.py
  - app/services/security_audit.py
  - app/services/device_label.py
  - app/services/two_step.py
  - app/api/two_step.py
  - app/api/oauth.py
  - app/integrations/sms.py
  - app/services/email_sender.py
  - app/services/admin_service.py
  - app/services/identity.py
  - app/services/signup_watch.py
  - app/api/admin.py
  - app/api/billing.py
  - frontend/src/app/(auth)/login/page.tsx
  - frontend/src/app/(auth)/forgot-password/page.tsx
  - frontend/src/app/(auth)/reset-password/page.tsx
  - frontend/src/app/(app)/profile/page.tsx
  - frontend/src/components/settings/WebhooksCard.tsx
  - frontend/src/components/settings/SecuritySettings.tsx
  - frontend/src/components/settings/TwoStepSection.tsx
  - frontend/src/components/auth/TwoStepSignIn.tsx
  - docs/features/two-step-verification.md
  - docs/features/account-security-view.md
  - app/api/workspaces.py
  - app/api/webhook_targets.py
  - app/api/share_links.py
  - app/api/smtp_accounts.py
  - app/api/account_data.py
  - app/services/custom_smtp_service.py
  - frontend/src/app/(app)/team/page.tsx
  - frontend/src/components/shell/Shell.tsx
  - frontend/src/lib/storage.ts
  - docs/program/BASELINE.md
---

# Account security, sign-in and API keys

This article covers how signing in works, how long you stay signed in, where your account is signed in and what has happened on it, how to change or reset your password, how to turn on 2-step verification, how personal API keys work, and why an account can be blocked or suspended. It describes the product as it works today, including the security features it does not have yet.

## How does signing in work?

You sign in with your email address and password. Passwords must be at least 8 characters. Vectorae stores only a one-way hash of your password (PBKDF2-SHA256), never the password itself.

If the email or the password is wrong, the message is always "invalid email or password". Vectorae does not say which one was wrong, so nobody can use the sign-in page to find out whether an address has an account.

New accounts must confirm their email address before they can use the app. Accounts created through public sign-up also go through identity onboarding, which includes verifying a mobile phone number. You can put the phone step off for the current browser session, but a verified phone number is required before you can choose a paid plan. (A production deployment with deliberately no text-message service cannot send codes, so it skips this step instead.)

## How many sign-in attempts are allowed?

Sign-in attempts are limited to 10 per 15 minutes. The limit is counted in two ways at once: per network address and per email address. That second count stops someone from guessing one account's password from many different addresses. Both successful and failed attempts count. When you reach the limit, wait for the 15-minute window to pass and try again. The number is a deployment setting; 10 is the default.

## How long do I stay signed in?

The sign-in page has a **Keep me signed in** box, which is ticked by default.

- **Ticked:** you stay signed in for 30 days from your last use. Each time the app refreshes your session, the 30 days start again, so an account you use regularly is not asked to sign in again. An account left unused for 30 days must sign in again.
- **Not ticked:** the session ends when you close the browser, or after 12 hours, whichever comes first.

Behind the scenes, the app uses a short access pass that lasts 15 minutes and renews it automatically. Each renewal can be used only once. If an old, already-used session pass shows up again (which suggests someone copied it), Vectorae signs out that whole session and records the event in the security log.

These durations are deployment settings; the numbers above are the defaults.

## How do I sign out or change my password?

- **Sign out:** use **Log out** in the app's side menu. This ends the session on the server, not just in your browser.
- **Change password:** open **Profile**, go to **Change password**, enter your **Current password**, your **New password** and **Repeat new password**, then press **Change password**. The new password must be different from the current one. If 2-step verification is on for your account, the page then asks for a current code as well; enter it and press **Change password** again. Changing it signs you out on every device, including the one you are using, and you are taken to the sign-in page. It also revokes all your personal API keys, so create new ones afterwards for any integration that needs them.

Password changes are limited to 10 attempts per 15 minutes, so a stolen session cannot be used to guess your old password.

To sign out one other device, or every other device, use **Settings › Security** (next section). To sign out everywhere including this device, change your password (or reset it, below): every session ends, and anything signed in with the old password, on any device, is refused from then on.

## Where is my account signed in, and what has happened on it?

Open **Settings** and the **Security** tab.

**Where you're signed in** lists each sign-in to your account, newest first:

- the device: the browser and operating system, worked out from what the browser reported about itself, with that raw text underneath;
- the network address (IP address) the sign-in last came from. This is the address reported by the network path between the device and Vectorae; it can be inaccurate or forged, so treat it as a hint;
- when it was first seen and when it was last active;
- a **This device** badge on the one you are using.

Connected assistants (a Claude or ChatGPT connector you approved) are listed too, by the name they registered with. Tick **Show ended sign-ins** to also see sign-ins that are over, with the reason: signed out, expired, ended by a password change, and so on.

- **Sign out** ends one sign-in, after you confirm. Signing out the device you are using takes you to the sign-in page.
- **Sign out everywhere else** ends every sign-in except the one you are using, connected assistants included.
- A browser or app you sign out this way can keep working for a short while, until its current access pass runs out (see "How long do I stay signed in?"). It cannot renew it. A connected assistant stops immediately.
- Both buttons work only from a sign-in that is itself still active. If Vectorae cannot tell which sign-in you are using, or that sign-in has already been ended, nothing is signed out and you are asked to sign in again and retry. A device that was signed out cannot use the time it has left to sign your other devices out.

Under the list are two charts, **Sign-ins per day** and **Sign-ins by device**. They count only the sign-ins shown in the list above them: one page of the list, and only active sign-ins unless **Show ended sign-ins** is ticked. When the list has more pages, the charts say how many sign-ins they counted out of how many. They are not a full history.

## What does Recent activity show, and what does the Security page not do?

On the same **Security** tab, **Recent activity** lists the security events on your account, newest first: sign-ins, failed sign-ins (a wrong password), sign-outs, password changes and resets, API keys created or revoked, sending mailboxes connected or removed, 2-step verification events (a method switched on or removed, a code accepted or refused, recovery codes used or replaced), connected assistants approved or disconnected, data exports, deletions and similar events. Each one shows the time and, for things you did yourself, the network address and device. For something done by someone else, the entry says who in general terms: **By a member of your workspace**, **By a Vectorae administrator** (for example an administrator re-sending your verification email or turning off your 2-step verification), or **By Vectorae, automatically**. It never shows that person's name, network address or device. Repeated failed sign-ins in a short period are shown as one entry with a count.

What this page does not do:

- It shows a network address, not a city or country. Vectorae does not look up a location for this page.
- The device name comes from what the browser says about itself, which a program can fake. Treat it as a hint, not proof.
- "Last active" is the last time that sign-in renewed its access pass, not the last click.
- In a workspace you see your own sign-ins and your own activity, never another member's. A workspace owner also sees that a team member changed the owner's data (for example, deleted a strategy), without that member's network address or device.
- A personal API key cannot open this page or sign anything out. Requests made with an API key are not listed as sign-ins.
- Signing up, and renewing a sign-in in the background, are not listed as activity.

If you see a sign-in you do not recognise, sign it out, then change your password.

## Can I reset a forgotten password or turn on two-factor sign-in?

You can reset a forgotten password yourself:

1. On the sign-in page, press **Forgot password?**.
2. Enter the email address you sign in with and press **Email me a reset link**.
3. Open the link in the email, enter your **New password** and **Repeat new password** (at least 8 characters), and press **Set new password**.
4. Sign in with the new password.

The link works once and expires after 60 minutes. Asking again within a minute sends nothing and keeps your current link working; asking later sends a new link and the older one stops working. Resetting your password signs you out on every device and revokes all your personal API keys. For your security, the page shows the same message whether or not the address has an account, and nothing is sent to an address without one. Reset requests are limited to 10 per 15 minutes, counted per network address and per email address, and an account gets at most one reset email a minute and at most 5 in 24 hours (after that the page still shows the same message, but no email is sent). A suspended account cannot reset its password. The link lifetime is a deployment setting; 60 minutes is the default.

Two-factor sign-in is available: it is called **2-step verification** and is described in the next sections. Resetting your password does not turn it off. If it is on, the next sign-in still asks for a code.

## How do I turn on 2-step verification?

2-step verification is optional and off until you switch it on. With it on, signing in needs your password and then a code. Open **Settings**, the **Security** tab, and find **2-step verification**. There are three methods. You can switch on any of them, more than one if you like, and use whichever you prefer each time you sign in.

Switching the first method on **signs out every other device and connected app**: only the device you are using stays signed in, and the others (other browsers, the mobile app, a connected Claude or ChatGPT assistant) have to sign in or be connected again, this time with a code. The page says so before you confirm and again afterwards, with how many were signed out, and the email you get says it too. **API keys are not signed out**: they are separate credentials, so review them in **Settings › Integrations** and revoke any you do not recognise. If Vectorae cannot tell which sign-in you are using, it changes nothing and asks you to sign in again and retry.

- **Authenticator app.** Press **Set up**, confirm your password, then scan the QR code with an authenticator app (Google Authenticator, 1Password, Authy and others), or type the key shown under it. Enter the 6-digit code the app shows and press **Switch on**. Nothing is switched on until that code is accepted, so a mistake while scanning cannot lock you out. The key is shown once.
- **Email code.** Press **Set up** and confirm your password. Vectorae emails a 6-digit code to your account address; enter it and press **Switch on**.
- **Text message code.** Works only if your account has a verified phone number and your deployment has a text-message service. If it has none, the page says "Text-message codes are not set up on this Vectorae deployment" and the button is disabled. Otherwise it works like the email code, sent to your verified number.

Once one method is on, switching on another asks for your password **and** a current code from a method you already have (or a recovery code). This is deliberate: without it, someone who knew your password and had a device still signed in could add a method of their own.

The first time you switch a method on, Vectorae shows **10 recovery codes**. Each one signs you in once if you lose your phone or cannot receive a code. They are shown once and cannot be shown again: copy or download them, tick **I saved these codes**, then press **Done**. Vectorae stores only a fingerprint of each one.

## How do I sign in with 2-step verification on?

1. Enter your email and password as usual.
2. The page asks for a code. It starts on your default method; use the links under the field to switch to another method or to **Use a recovery code**.
3. For an email or text message code, press **Send code** first. You can ask again after 60 seconds.
4. Press **Verify and sign in**.

The rules, so you know what to expect:

- An authenticator code works once. A code from the 30 seconds before or after the current one is accepted, to allow for a clock that is slightly off.
- An emailed or texted code works once and for 10 minutes. Only the newest code works.
- After your password is accepted you have about 5 minutes to enter a code. After 5 wrong codes, or when the time is up, you start again with your password.
- After 10 wrong codes within 15 minutes at sign-in, sign-in codes are refused for that account for 15 minutes, then work again. During that pause a correct code and a recovery code are refused too. Nobody is locked out permanently.
- Wrong codes entered on a device that is already signed in (for example while creating an API key) are counted separately, with the same numbers. They pause actions that need a code on signed-in devices. They never stop you signing in.
- After 3 wrong codes Vectorae emails your account address to say so, at most once an hour. The email contains no code. If it was not you, someone knows your password: change it.
- At most 10 codes an hour are emailed or texted to one account. Past that, a sign-in code is still sent only when it is asked for from a network address your account has signed in from, with a code, in the last 90 days: up to 2 an hour for each such address, and up to 20 codes an hour for the account in all. This keeps some codes for you when someone who knows your password uses up the rest. From an address you have never signed in from, you then wait until the hour moves on; the authenticator app and recovery codes are not sent, so they still work. Asking for a code in one sign-in attempt does not cancel the code sent for another.
- A wrong password gets the same "invalid email or password" message whether or not 2-step verification is on.

## How do I change or turn off 2-step verification?

In **Settings › Security**, under **2-step verification**: **Create new recovery codes** replaces the old set (the old codes stop working), **Remove** switches one method off, **Make default** chooses which method the sign-in page offers first, and **Turn off 2-step verification** removes it completely and deletes your authenticator key and recovery codes. Each of these, **Make default** included, asks for your password and a current code (or a recovery code). Vectorae emails your account address whenever 2-step verification is switched on or off, a method is added or removed, or new recovery codes are created. The email never contains a code.

If you lose every method and your recovery codes, ask an administrator of your Vectorae deployment. An administrator can turn 2-step verification off for your account. That signs your account out everywhere, emails you, and is shown in your security activity as done by a Vectorae administrator (Vectorae's own record names which administrator; your activity page does not). An administrator who has 2-step verification on must enter their own current code to do this. You then sign in with your password and switch 2-step verification on again.

## What does 2-step verification not protect?

- **API keys are separate credentials.** Switching 2-step verification on does not sign out or revoke an API key, and a key is never asked for a code. Revoke the keys you do not want. While 2-step verification is on, an API key cannot create another key, invite a workspace member, change a member's role or change your password.
- **A connected assistant you approve afterwards** (Claude or ChatGPT) is asked for a code once, when you approve it, and then keeps working without one until you disconnect it.
- **What does ask for a current code** while 2-step verification is on: signing in, changing any 2-step setting, creating an API key, approving a connected assistant, inviting someone to your workspace, changing a member's role, and changing your password. Other actions do not, so someone using a device where you are still signed in can do them: adding a webhook, creating a share link, adding a sending mailbox or changing its password, registering a phone for push notifications, pre-authorizing sending, connecting Slack or choosing its channel, connecting a CRM and syncing leads to it, and creating a client workspace or its sending domain. Downloading your data and deleting your account ask for your password, not a code.
- **A device that is already signed in is not asked for a code on every action.** If a signed-in device is stolen or infected, sign it out from **Where you're signed in** and change your password.
- **A device you sign out can keep working for a short while** (15 minutes by default), until its current access pass runs out (see "How long do I stay signed in?").
- **Text message codes are the weakest method.** A phone number can be moved to another SIM card without your phone. Prefer the authenticator app.
- **Email codes are only as safe as your mailbox.** Anyone who can read your email can read the code, and can also reset your password.

## Why am I told I'm using a VPN?

On production deployments, Vectorae blocks sign-up and sign-in from VPNs, proxies, Tor and hosting or data-centre networks. You then see:

"It looks like you're connecting through a VPN, proxy or hosting network. Please disable your VPN or proxy and try again from your normal network."

Turn off your VPN or proxy and try again from your normal connection. If you see "We couldn't verify your network just now. Please try again in a minute.", the network check itself was unavailable; wait a minute and retry.

Administrators can turn this blocking off, or allow specific network addresses, for example an office connection that is wrongly classed as a hosting network. By default, if the outside service that checks addresses is down, sign-in is allowed rather than blocked.

## Why can't I create an account?

Public sign-up can be closed or limited by your deployment:

- If sign-up is closed, you see "Sign-up is closed on this Vectorae deployment. Ask your administrator for an account."
- If sign-up is limited to certain email domains, addresses from other domains see "Sign-up on this Vectorae deployment is limited to approved email domains. Ask your administrator for an account."

By default sign-up is open to any email domain. Existing accounts can always sign in.

## Can administrators see who signed up and from where?

Yes. Only administrators can see other people's sign-ups; your own sign-up address is also in your account data download. Every sign-up is recorded with the email address, the time and the IP address it came from. Shortly afterwards Vectorae looks up the country of that address and emails every other administrator the new account's email, address and country; administrators using the Android app also get a push notification with the email and country. If the background job queue is unavailable at that moment, that sign-up gets no country lookup and no alert, but it is still listed under Admin › Sign-ups. Whoever runs your deployment can turn the messages off by setting `SIGNUP_ALERTS_ENABLED=false` and restarting; sign-ups are still recorded.

- **Admin › Sign-ups** lists sign-ups newest first, 50 per page: accounts created and attempts that were refused (for example a sign-up blocked for coming through a VPN, where VPN blocking is on). Each row shows the email and address, and the country once it has been looked up. Refused attempts show no country.
- **Admin › Users** shows, for each account, the address and country it signed up from, the country the person stated during onboarding, and their company and its country. For accounts created before sign-up recording began, the country shown is the one detected at the identity step; accounts created before identity onboarding existed show a dash.

When an account is deleted, the email, address and country on its sign-up record are cleared.

## How do personal API keys work?

API keys let tools such as Zapier, Make or your own scripts act as you through the Vectorae API.

1. Open **Settings** and the **Integrations** tab.
2. In the **API keys** card, type a **Name** and press **Create key**. If 2-step verification is on for your account, the card then asks for a current code; enter it and press **Create key** again.
3. Copy the key straight away. It is shown once and never again ("Copy it now — it will not be shown again.").

Facts about keys:

- A key starts with `lpk_`. Vectorae stores only a fingerprint (hash) of it, so it cannot show it to you later.
- A key acts as you on the normal API, but it never works on administrator pages, even if your account is an administrator.
- A key cannot download your whole account's data; that needs a signed-in person and a password.
- A key is not asked for a 2-step verification code, and cannot change your 2-step verification settings. While 2-step verification is on, a key also cannot create another key.
- Changing or resetting your password revokes every key.
- You can have at most 10 active keys. Revoke one before creating another.
- Use **Revoke** to disable a key immediately. Revoke any key you no longer need.

## What happens if my account is suspended?

An administrator can suspend an account. While it is suspended, every request from it is refused with "account suspended", and all of its active campaigns are paused. You cannot sign in: after the right password, the sign-in page says the account is suspended, and no sign-in code is sent. (With a wrong password the page says "invalid email or password", as for any account.) When the administrator lifts the suspension, the campaigns that were paused because of it become active again. Contact support if you think your account was suspended by mistake.

## Related
- [Getting started](03-getting-started.md)
- [Privacy, data retention and deletion](21-privacy-data-retention-deletion.md)
- [Workspaces and agency mode](24-workspaces-and-agency-mode.md)
- [CRM and integrations](16-crm-and-integrations.md)
- [Troubleshooting](27-troubleshooting.md)
- [Known limitations](29-known-limitations.md)
