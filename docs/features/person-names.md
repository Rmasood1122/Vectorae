# Person names vs company names

## What it does

`app/services/person_names.py` holds one judgement used in two places:

| Function | Answers |
|---|---|
| `person_name(raw)` | a registry string → a display name (`'SMITH, JOHN A'` → `'John A Smith'`) |
| `looks_like_company(name)` | does this read as an organisation, not a person? |
| `greeting_name(full_name)` | the first name to greet, or `""` when there is nobody to greet |

## Why

Two faults, both from live rows (GAP-LV-03).

**1. Any comma was read as `LAST, FIRST`.** Registries write people that way,
but they write companies with a trailing legal form. The swap produced:

```
'TEXADIA HOME TECHNOLOGIES, LLC'  ->  'Llc Texadia Home Technologies'
'SOLAR2SK, LLC'                   ->  'Llc Solar2sk'
'ACME HVAC, INC'                  ->  'Inc Acme Hvac'
```

That string becomes `Lead.full_name`, which is both the greeting source and
the string the email finder searches on (`app/workers/lead_tasks.py`
`find_missing_emails_impl`), so the damage is a bad greeting *and* a wasted
lookup.

**2. The greeting came straight off `full_name`.** The `lead.first_name`
merge token was `(lead.full_name or "").split(" ")[0]`. There is no
`first_name` column on `leads`, so every company name in `full_name`
produced a greeting: `'Mccarthy Building Companies Inc.'` → **"Hi
Mccarthy"**.

Fixing (1) alone would not help any lead already stored, nor the CSV-import
and Apollo paths, which is why both are fixed together.

## The rules

- A trailing comma part made only of legal forms (`LLC`, `Inc.`, `L.L.C.`,
  `Ltd`, …) is **not swapped**: the parts join in the order given, so
  `'TEXADIA HOME TECHNOLOGIES, LLC'` → `'Texadia Home Technologies LLC'`.
  The legal form is **kept**. An earlier draft of this change stripped it,
  which left `'SOLAR2SK, LLC'` as `'Solar2sk'` — faithful-looking, with no
  evidence of being a company, so it greeted "Hi Solar2sk". The surviving
  `LLC` is exactly what `looks_like_company` reads.
- Exactly two parts, neither a legal form → `LAST, FIRST`, swapped as before.
- Three or more parts → joined in the order given. No rule says which is the
  surname, so none is guessed.
- `greeting_name` returns `""` for anything `looks_like_company` accepts.

`""` is safe, not degraded: `message_personalization` *"degrades an empty
lead field to a brief, not an empty variable"*, and a variable it cannot
fill raises so the caller fails the send. A company therefore never becomes
`"Hi <company word>"` and never becomes `"Hi ,"`.

`looks_like_company` errs **wide** on purpose: a false positive costs one
greeting (the slot becomes a model brief); a false negative mails "Hi
Mccarthy" to a building contractor.

## Where it lives, and why

Its own module, because the dataset lead source and message personalization
both need it and neither should import the other.
`app/services/domain_lookup.py` re-exports `person_name` so its existing
callers (`dataset_lead_source`, `scripts/tdlr_to_vectorae.py`) and tests are
untouched — the `app/core/config.py` shim pattern (M-31). Do not re-point
those imports.

## Tests

`tests/test_person_names.py` (48 cases): people still reorder; seven company
shapes strip instead of swapping; `looks_like_company` on six companies and
five people; `greeting_name` on people and on seven unnameable inputs; the
`lead.first_name` merge token itself; and the `domain_lookup` shim identity.
