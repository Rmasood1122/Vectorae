# A found domain must be in the lead's own country

## What it does

When the dataset path looks a company's domain up by name, the domain is
accepted only if **both** hold:

1. the organisation Hunter matched really is this business (`names_match`,
   unchanged), **and**
2. the domain's suffix is not another country's (`geography_allows`, new).

A lead with no country on file is **refused**, not assumed to be local.

## Why

GAP-LV-04, from a live row: a Dallas-county contractor was matched to
`jandmelectrical.co.uk` and an address was minted on it. Executed against
the real matcher:

```
'J & M Electrical Services LLC' vs 'J and M Electrical' (jandmelectrical.co.uk) -> True
```

The matcher is not wrong — the distinctive words *are* the same set. It
compares **names**, and nothing compared **places**. Wrong company, outside
the strategy's US-only scope, with no GDPR basis recorded.

The row also carried `country: null`, so no geography check was possible
even in principle. That had its own cause: `scripts/tdlr_to_vectorae.py`
threw the state away while parsing the city —
`city_of('HOUSTON TX 77002') -> 'Houston'` — and emitted no state column at
all, while `business_dataset.normalise` infers `country = "US"` only from a
recognised state code. So every converted row arrived unplaceable.

Both halves ship together because fixing only the check would refuse every
converted row as `geography_unknown`: correct, and useless.

## The rules

| Lead country | Domain suffix | Result |
|---|---|---|
| `us` | `.com`, `.net`, `.us`, `.plumbing`, … | accepted |
| `us` | `.io`, `.ai`, `.co`, `.me` | accepted — ccTLDs sold as generic |
| `us` | `.co.uk`, `.uk`, `.com.au`, `.de`, `.ca` | `geography_mismatch` |
| `gb` / `uk` | `.co.uk` | accepted — same country |
| none, but the **strategy** declares locations | one of those countries' | accepted |
| none, but the **strategy** declares locations | another country's | `geography_mismatch` |
| none, and the strategy declares none either | anything | accepted — see below |

- The **last label** names the country, so `example.uk` and `example.co.uk`
  are judged the same way.
- New gTLDs are allowed on purpose: contractors really do use `.plumbing`.
- `GB` (ISO 3166) and `.uk` (the TLD) are treated as the same country.
- The rule is "same country", not "must be American".
- The order of authority is **the lead, then the strategy, then nothing**. A
  lead that knows where it is is never overridden by the ICP.
- A strategy spanning several countries allows each of them: inheriting only
  the first would refuse the others' own domains. Locations are free text a
  person typed, so a US state name or code anywhere in an entry ("Dallas TX",
  "Texas") means the US.

## Founder decision, 2026-11-21: trust the Strategy

A lead with no country on file and no strategy locations either is now
**allowed**, where it was previously refused as `geography_unknown`. That
recovers the leads a registry row's missing state would otherwise cost
outright, and it is the weaker of the two compliance positions: such a lead
can be mailed with no geography established anywhere.

Because of that, the basis actually used is **recorded on the lead** rather
than left implicit:

```python
enrichment_json["domain_lookup"]["geography"] = {"basis": "lead", "country": "us"}
# or {"basis": "strategy", "countries": ["us"]}
# or {"basis": "none", "country": None}   <- nothing was checked
```

`basis: "none"` is the case this decision allows through. It is written so
that an audit can find those leads, rather than having to infer them from an
absence.

The refusal reason is written to
`enrichment_json["domain_lookup"]["result"]`, so `geography_mismatch`,
`geography_unknown`, a name `rejected` and `not_found` stay tellable apart
on the row.

## The trade-off, stated plainly

This finds **fewer** domains, and therefore fewer emails. That is the
intended direction: the module's own rule is that *"a missed match costs one
lead; a wrong match emails a stranger"*, and a lead with no geography has no
basis to record under GDPR/CASL.

**Operationally:** existing dataset records imported through the converter
have no state, so until the dataset is re-imported `geography_unknown` will
be the dominant rejection reason for them. The state is not recoverable from
`raw_json` for those rows — the converter had already stripped it before the
row was stored — so a re-import is the fix, not a backfill. Rows imported
straight from Socrata (`business_address_city_state_zip`) were never
affected.

Refusing an unplaceable lead is a compliance default, not a law of nature.
If the founders want unplaceable leads to proceed under the strategy's own
declared geography instead, that is a product decision and a one-line change
to `geography_allows`.

## Tests

`tests/test_domain_geography.py` (38 cases): the converter emits a
`city_state_zip` the importer can parse, and the converted row yields
`state="tx"`, `country="US"`; `lead_country` on explicit codes, country
words, a state code and nothing at all; `geography_allows` on the live
`.co.uk` fault, six generic/US suffixes, seven foreign ones, three
generically-used ccTLDs, a matching foreign country, and an unknown country
(refused even for a `.com`); and the stage itself — a foreign domain is not
written to the lead, a local one still is, and the three refusal reasons
stay distinct.
