# Find 1,000 good leads without paying per lead

A step-by-step guide for any Vectorae user: build your own lead list from
public sources, import it on a strategy page, and let Vectorae check every
email before anything is sent.

> **What was checked when this was written.** The Vectorae steps (sections 4
> and 5) follow the code in this repository. Steps on outside websites
> (Texas open data, Google Maps, company websites) were **not** clicked
> through: their menus change, so labels may differ slightly. Check each
> source's terms of use before you contact anyone from it.

## Before you start: how much work 1,000 leads is

| Step | Roughly |
|---|---|
| Download and filter a public list (section 1) | 15 minutes |
| Find an email for each business (section 2) | 1–3 minutes per lead, so 15–50 hours for 1,000 |
| Import into Vectorae (section 4) | 5 minutes |
| Email check in Vectorae | Hunter credits: one per lead (the free plan covers only a few a month) |

Finding emails is the slow part. If you have no time, hire a virtual
assistant to do section 2 (marketplaces such as Upwork or Fiverr), and give
them this guide.

**Start with 200–300 leads, not 1,000.** One new Gmail inbox can safely send
only a few dozen cold emails a day while it warms up. Vectorae caps this for
you, so 1,000 leads take weeks to contact anyway.

## 1. Get a list of businesses (free, public)

### Option A: Texas contractor licenses (HVAC, electrical and more)

The Texas Department of Licensing and Regulation (TDLR) publishes everyone it
licenses.

1. Open **https://data.texas.gov** in your browser.
2. In the search box, type **TDLR All Licenses** and press Enter.
3. Click the dataset named **TDLR - All Licenses**.
4. Click **Export** (top right), then choose **CSV**. The file is large:
   every license in Texas.
5. Save it, for example as `TDLR.csv`.

Then turn it into a Vectorae file with the script in this repository (needs
Python 3, no other installs):

```bash
python3 scripts/tdlr_to_vectorae.py TDLR.csv --list-license-types
```

This prints every license type with its count. Pick the ones you want, then:

```bash
python3 scripts/tdlr_to_vectorae.py TDLR.csv -o leads.csv --license-type "A/C" --city Houston --city Dallas --city "San Antonio" --active-only --limit 1000
```

- `--license-type` keeps rows whose type contains that text (repeat it for more types).
- `--city` / `--county` keep those places (repeatable).
- `--active-only` drops expired licenses.
- `--limit` stops at that many leads.

If the script says it cannot find a column, it lists the file's columns. Name
the right one, for example `--column company="BUSINESS NAME"`.

The license data is not expected to have emails, so `leads.csv` will have an
empty **email** column. Fill it in with section 2.

### Option B: Google Maps (any trade, any city)

1. Open **https://maps.google.com**.
2. Search for your trade and city, for example **HVAC contractor Houston TX**.
3. Click the first business in the list on the left.
4. Copy its **name**, **phone** and **website** into your spreadsheet.
5. Repeat for each business, then the next city.

Copy by hand. Automated scraping of Google Maps breaks Google's terms of
service.

Your spreadsheet needs these columns, in this order (row 1 is the header):

```
client_name,email,company,title,phone
```

## 2. Find an email for each business

For each row, try these in order and stop at the first good address:

1. **The company website.** Open it and look at the **Contact**, **About** or
   **Team** page, and the footer. Prefer a named person (owner@, john@) over
   info@.
2. **Google Business Profile.** On the Maps listing, check the website link
   and any listed email.
3. **Search.** Google `"company name" "city" email` or `"owner name" "company name"`.
4. **Hunter (optional).** On hunter.io, **Domain Search** with the company's
   website shows public addresses. The free plan includes a small number of
   searches a month.

Put the owner's name in **client_name**, write **Owner** (or their role) in
**title**, and the address in **email**. Leave a row's email blank if you find
none; the import skips it.

Do not buy or download ready-made "free email lists". They are usually
scraped and out of date. They cause bounces and spam complaints that can get
your Gmail suspended, and you cannot show where the contacts came from.

## 3. Save the file

In Excel or Google Sheets: **File → Download / Save As → CSV (.csv)**. Keep
the header row exactly as above. Extra columns (city, license number) are
fine; Vectorae keeps them with each lead.

## 4. Import into Vectorae

1. Log in and click **Strategies** in the left menu.
2. Click the strategy you want these leads for.
3. Scroll to the **Import History** card and click **Bulk Import**.
4. Choose your CSV file.
5. Check the preview. Rows with a missing or invalid email are marked as
   errors and will not be imported.
6. Click to confirm the import.

Vectorae then does this for you:

- Drops anyone who unsubscribed before, or who is on your do-not-contact or
  customer lists. They are never checked or contacted.
- Checks every other email with Hunter (one Hunter credit each, within your
  spend limit). Good addresses become **verified**, risky ones are
  **flagged**, bad ones are dropped.

Autopilot never contacts leads you import. You launch the sequence yourself
(section 5).

## 5. Start outreach

On the same strategy page:

1. Open **Why isn't this sending?** and fix everything it lists:
   - connect Gmail (**Settings → Integrations**);
   - launch an email sequence for the strategy;
   - approve today's automatic sending (**Send approval**).
2. Launch the sequence. Only **verified** leads are enrolled.

Every message still goes through Vectorae's compliance checks (unsubscribe
link, sender identity, suppression) and waits for your daily send approval.
