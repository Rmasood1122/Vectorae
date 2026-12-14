"""A catalogue of open-government lead sources the dataset importer can read.

Spec: docs/features/open-data-lead-sources.md.

WHY THIS EXISTS
Lead sourcing is dataset-only (`business_dataset.choose_source`), and until
now the only data was one hand-converted Texas licence CSV. Every row this
module names is already reachable by the code that exists: each entry is a
Socrata (SODA2) endpoint, which `business_dataset.iter_socrata` already pages,
with an EXPLICIT column mapping, which `business_dataset.import_rows` already
takes as `override`. So this module adds no fetcher, no provider client, no
paid API and no scraping -- it is a list of endpoints and the mapping each one
needs, plus the provenance that must travel with its rows.

WHAT AN ENTRY PROMISES, AND WHAT IT DOES NOT
  * `measured_*` is a COUNT RUN AGAINST THE LIVE ENDPOINT on `measured_on`,
    with `$select=count(*)` and `$where=<column> IS NOT NULL`. It is the row
    count and the fill of the columns this entry maps -- not a guess, and not
    a quality claim: a non-null phone may still be wrong or disconnected.
  * `licence` and `attribution` are what the portal's own catalogue entry
    states. They are a builder's reading, NOT legal advice, and no lawyer has
    reviewed them (the same standing caveat as
    docs/features/open-places-sources.md).
  * Nothing here says a number may be CALLED. GAP-CALL-01 is open; the call
    sheet's own source rules decide that, not this catalogue.

THE BUSINESS-PHONE RULE (founder decision 2026-12-06) IS APPLIED HERE
A column that does not say whose phone it is ("contact_phone",
"primarycontactphonenumber") is NOT mapped, even where it is 99% filled, and
the entry says so in `notes`. Naming such a column is the operator's own
statement that it is a business line (docs/features/licence-registry-sources.md);
a catalogue entry cannot make that statement on their behalf. An owner's or a
personal column ("owner_telephone", "cellphone", "manager_phone",
"storage_phone") is never mapped at all, and `business_dataset.map_columns`
refuses one anyway.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Mapping
from urllib.parse import urlencode

__all__ = [
    "OpenDataSource",
    "SOURCES",
    "UnknownSource",
    "by_key",
    "dedupe_key",
    "keys",
    "provenance",
]

#: Written into every imported row so each record carries where it came from.
#: Read back from `business_records.raw_json`; `business_dataset.normalise`
#: keeps every non-empty source column, so these travel with the row.
PROVENANCE_PREFIX = "vectorae_source"

#: The title asserted for a licensed business's named contact, on the founder
#: decision of 2026-12-12 ("treat the licence holder as the owner").
#:
#: It is needed because NONE of these sources carries a job title -- checked
#: against the live Socrata catalogue, where every role-looking column turned
#: out to be something else (a personal phone, an owner's *name*, a legal
#: form, a childcare headcount, petroleum meter categories). Licence
#: registries record licensees, not job titles. And `lead_status`'s
#: `gate_automatic_verification` holds a title-less lead at FLAGGED while only
#: VERIFIED leads are ever enrolled, so without a title every imported row is
#: unmailable.
#:
#: Why this exact word, measured not chosen by ear: `lead_scoring.seniority`
#: reads titles, and the more literal "Licence holder" / "Licensee" match no
#: pattern in it, so they score 0.3 -- the KNOWN-JUNIOR value, below a blank
#: title's 0.4 (MEMORY.md M-53). The honest-sounding string would have ranked
#: every imported lead as junior. "Owner" scores 1.0.
#:
#: It is an assertion and never something a registry said, so
#: `provenance` records it on every row and `scripts/tdlr_to_vectorae.py`
#: already makes the same assertion for Texas.
ASSUMED_OWNER_TITLE = "Owner"

#: The pseudo-column the asserted title is carried in. Like the provenance
#: keys it reaches `business_dataset.normalise` as if it were a source column,
#: and the name says plainly that we put it there. It deliberately matches no
#: alias in `COLUMN_ALIASES["title"]`, so `business_dataset.title_from_raw`
#: cannot read it back as a title the source gave.
ASSUMED_TITLE_COLUMN = "vectorae_assumed_title"


class UnknownSource(KeyError):
    """No catalogue entry has that key."""


@dataclass(frozen=True)
class OpenDataSource:
    """One open-data endpoint, with the mapping and provenance it needs.

    `columns` maps a `business_dataset` field to the source's own column name.
    It is passed to `import_rows(..., override=...)` whole, so no column is
    ever guessed for a catalogued source: a portal that renames a column makes
    the field go missing, which the import's own counters show, rather than
    silently reading a different column.
    """

    key: str
    name: str
    jurisdiction: str
    domain: str
    dataset_id: str
    columns: Mapping[str, str]
    licence: str
    commercial_use: str
    measured_rows: int
    measured_on: str
    measured_fill: Mapping[str, int]
    attribution: str | None = None
    attribution_link: str | None = None
    where: str | None = None
    share_alike: bool = False
    #: The title to assert for this source's named contact, or None to assert
    #: none. Every catalogued source is a licence or registration record, so
    #: the registrant IS the licence holder; a future source whose registrant
    #: is not the owner (a complaints or inspection file, say) sets None and
    #: its rows then hold at FLAGGED for a person to judge.
    assumed_title: str | None = ASSUMED_OWNER_TITLE
    notes: str = ""
    tags: tuple[str, ...] = field(default_factory=tuple)

    @property
    def url(self) -> str:
        """The SODA2 resource endpoint `iter_socrata` pages."""
        return f"https://{self.domain}/resource/{self.dataset_id}.json"

    @property
    def query_url(self) -> str:
        """`url` with this entry's `$where` filter, if it has one.

        `business_dataset.socrata_page_url` keeps every query parameter it does
        not own ($limit, $offset, $order), so the filter survives paging.
        """
        if not self.where:
            return self.url
        return f"{self.url}?{urlencode({'$where': self.where})}"

    @property
    def dataset_name(self) -> str:
        """The `business_datasets.name` an import of this source uses.

        It carries the key so a re-import finds the same dataset row and
        upserts into it rather than creating a second copy.
        """
        return f"{self.name} [{self.key}]"

    def fill_percent(self, column_field: str) -> float | None:
        """The measured fill of one mapped field, as a percentage, or None
        when it was not measured."""
        got = self.measured_fill.get(column_field)
        if got is None or not self.measured_rows:
            return None
        # Two places, not one: 161,677 of 161,749 is 99.96%, and rounding that
        # to 100% would claim a complete column that is not complete.
        return round(100 * got / self.measured_rows, 2)


def _m(**columns: str) -> Mapping[str, str]:
    return MappingProxyType(dict(columns))


def _fill(**counts: int) -> Mapping[str, int]:
    return MappingProxyType(dict(counts))


# Every count below was run against the live endpoint on this date.
_MEASURED = "2026-12-12"

# Public-record licence registries and business-licence rolls. Each is
# published by the authority named in `attribution` under the licence named.
SOURCES: tuple[OpenDataSource, ...] = (
    OpenDataSource(
        key="tx_tdlr_all_licences",
        name="Texas TDLR - All Licenses",
        jurisdiction="TX",
        domain="data.texas.gov",
        dataset_id="7358-krk7",
        columns=_m(external_key="license_number", business_name="business_name",
                   contact_name="owner_name", industry="license_type",
                   city_state_zip="business_city_state_zip", county="business_county",
                   phone="business_telephone"),
        licence="Texas public records; no licence stated on the portal entry",
        commercial_use="Public record published for reuse; no stated field-of-use limit",
        measured_rows=976_150, measured_on=_MEASURED,
        measured_fill=_fill(business_name=965_666, phone=100_340,
                            city_state_zip=127_563, county=955_465),
        attribution="Texas Department of Licensing and Regulation",
        attribution_link="https://www.tdlr.texas.gov/",
        notes=("The same registry the hand-converted CSV came from, read live instead. "
               "`owner_telephone` is an owner's line and is never mapped; "
               "`business_telephone` is filled on 10.28% of rows, so this source is for "
               "email outreach, not calling. THE BIG CAVEAT: only 13.07% of rows carry "
               "a city/state/zip, so 849,000 of them get NO state -- a state-worded ICP "
               "location matches almost none of this source, and such a lead is mailable "
               "with no country established anywhere (MEMORY.md M-57, GAP-LV-17). "
               "`business_county` IS filled on 97.88%, and "
               "`business_dataset.filter_clauses` matches a location against the county "
               "as well as the city and the state (`_location_clause`, which also drops "
               "a trailing ' county'), so word the ICP location as the COUNTY ALONE for "
               "this source -- 'Travis County'. 'Travis County, Texas' will NOT work: "
               "the parts of one location string are ANDed, so it demands a state these "
               "rows do not have. The biggest source in the catalogue by rows and the "
               "weakest by contactable detail."),
        tags=("trades", "contractors", "statewide"),
    ),
    OpenDataSource(
        key="tx_tabc_licences",
        name="Texas TABC License Information",
        jurisdiction="TX",
        domain="data.texas.gov",
        dataset_id="7hf9-qc9f",
        columns=_m(external_key="license_id", business_name="trade_name",
                   industry="license_type", city="city", state="state",
                   postal_code="zip", county="county"),
        licence="Texas public records; no licence stated on the portal entry",
        commercial_use="Public record published for reuse; no stated field-of-use limit",
        measured_rows=129_362, measured_on=_MEASURED,
        measured_fill=_fill(business_name=118_697),
        attribution="Texas Alcoholic Beverage Commission",
        attribution_link="https://www.tabc.texas.gov/",
        notes=("The `phone` column exists and was measured EMPTY on every one of the "
               "129,362 rows, so it is not mapped."),
        tags=("hospitality", "statewide"),
    ),
    OpenDataSource(
        key="wa_lni_contractors",
        name="Washington L&I Contractor License Data - General",
        jurisdiction="WA",
        domain="data.wa.gov",
        dataset_id="m8qx-ubtq",
        columns=_m(external_key="contractorlicensenumber", business_name="businessname",
                   contact_name="primaryprincipalname",
                   industry="contractorlicensetypecodedesc", city="city", state="state",
                   postal_code="zip", phone="phonenumber"),
        licence="Open Data Commons Public Domain Dedication and License (PDDL)",
        commercial_use="Public-domain dedication; commercial reuse allowed",
        measured_rows=161_749, measured_on=_MEASURED,
        measured_fill=_fill(business_name=161_749, phone=161_677),
        attribution="Washington State Department of Labor & Industries",
        attribution_link="https://secure.lni.wa.gov/verify/",
        notes=("The best-filled source in this catalogue: 100% business name and 99.95% "
               "business phone, refreshed daily."),
        tags=("trades", "contractors", "statewide"),
    ),
    OpenDataSource(
        key="wa_dol_trade_licences",
        name="Washington DOL Business Licenses (trades)",
        jurisdiction="WA",
        domain="data.wa.gov",
        dataset_id="ucdg-xgbj",
        columns=_m(external_key="license_number", business_name="business_name",
                   industry="license_type", city="business_city", state="business_state",
                   postal_code="business_postal_code", phone="phone_number"),
        licence="Open Data Commons Open Database License (ODbL) 1.0",
        commercial_use="Commercial reuse allowed; attribution and share-alike apply",
        measured_rows=38_749, measured_on=_MEASURED,
        measured_fill=_fill(business_name=38_749, phone=38_246),
        attribution="Washington State Department of Licensing",
        attribution_link="https://dol.wa.gov/",
        share_alike=True,
        notes=("ODbL: keep this source in its own dataset and do not merge its rows with "
               "another licence's, for the reason given in "
               "docs/features/open-places-sources.md. `bond_company_phone_number` is the "
               "bonding company's line, not the business's, and is not mapped."),
        tags=("trades", "statewide", "share-alike"),
    ),
    OpenDataSource(
        key="or_ccb_contractors",
        name="Oregon CCB Active Licenses",
        jurisdiction="OR",
        domain="data.oregon.gov",
        dataset_id="g77e-6bhs",
        columns=_m(external_key="license_number", business_name="full_name",
                   contact_name="rmi_name", industry="license_type", city="city",
                   state="state", postal_code="zip_code", county="county_name",
                   phone="phone_number"),
        licence="Public Domain (U.S. Government), as stated on the portal entry",
        commercial_use="Public domain; commercial reuse allowed",
        measured_rows=56_756, measured_on=_MEASURED,
        measured_fill=_fill(business_name=56_756, phone=56_739),
        attribution="Oregon Construction Contractors Board",
        attribution_link="https://www.oregon.gov/ccb/",
        notes=("`full_name` is the licensed entity's name, which for a registered "
               "contractor is the business. `fax_number` is not mapped."),
        tags=("trades", "contractors", "statewide"),
    ),
    OpenDataSource(
        key="or_bcd_contractors",
        name="Oregon BCD Active Contractor/Individual Licenses",
        jurisdiction="OR",
        domain="data.oregon.gov",
        dataset_id="vhbr-cuaq",
        columns=_m(external_key="licnbr", business_name="dba", contact_name="full_name",
                   industry="profession", city="city", state="state",
                   postal_code="zipcode", county="county"),
        licence="Public Domain, as stated on the portal entry",
        commercial_use="Public domain; commercial reuse allowed",
        measured_rows=46_916, measured_on=_MEASURED,
        measured_fill=_fill(contact_name=46_916),
        attribution="Oregon Building Codes Division",
        attribution_link="https://www.oregon.gov/bcd/",
        notes="The file carries no phone column at all, so these leads need enrichment.",
        tags=("trades", "contractors", "statewide"),
    ),
    OpenDataSource(
        key="ny_dol_contractor_registry",
        name="New York DOL Contractor Registry Certificate",
        jurisdiction="NY",
        domain="data.ny.gov",
        dataset_id="i4jv-zkey",
        columns=_m(external_key="certificate_number", business_name="business_name",
                   industry="business_type", city="city", state="state",
                   postal_code="zip_code", phone="phone"),
        licence="New York State Open Data terms; no licence stated on the portal entry",
        commercial_use="Published for public reuse; no stated field-of-use limit",
        measured_rows=15_489, measured_on=_MEASURED,
        measured_fill=_fill(business_name=15_489, phone=15_471),
        attribution="New York State Department of Labor",
        attribution_link="https://dol.ny.gov/",
        notes="99.9% phone fill, refreshed daily.",
        tags=("trades", "contractors", "statewide"),
    ),
    OpenDataSource(
        key="ny_mold_contractors",
        name="New York Mold Contractor Licenses",
        jurisdiction="NY",
        domain="data.ny.gov",
        dataset_id="ikqx-ispy",
        columns=_m(external_key="license_number", business_name="business_name",
                   industry="license_type", city="city", state="state",
                   postal_code="zip_code", phone="phone"),
        licence="New York State Open Data terms; no licence stated on the portal entry",
        commercial_use="Published for public reuse; no stated field-of-use limit",
        measured_rows=2_555, measured_on=_MEASURED,
        measured_fill=_fill(business_name=2_555, phone=2_504),
        attribution="New York State Department of Labor",
        attribution_link="https://dol.ny.gov/",
        tags=("trades", "remediation", "statewide"),
    ),
    OpenDataSource(
        key="ny_elevator_contractors",
        name="New York Elevator Contractor Licenses",
        jurisdiction="NY",
        domain="data.ny.gov",
        dataset_id="jrac-r9vc",
        columns=_m(external_key="license_number", business_name="business_name",
                   industry="license_type", city="city", state="state",
                   postal_code="zip_code", phone="phone"),
        licence="New York State Open Data terms; no licence stated on the portal entry",
        commercial_use="Published for public reuse; no stated field-of-use limit",
        measured_rows=303, measured_on=_MEASURED,
        measured_fill=_fill(business_name=303, phone=283),
        attribution="New York State Department of Labor",
        attribution_link="https://dol.ny.gov/",
        tags=("trades", "contractors", "statewide"),
    ),
    OpenDataSource(
        key="nyc_dob_licences",
        name="New York City DOB License Info",
        jurisdiction="NYC",
        domain="data.cityofnewyork.us",
        dataset_id="t8hj-ruu2",
        columns=_m(external_key="license_number", business_name="business_name",
                   industry="license_type", city="license_business_city",
                   state="business_state", postal_code="business_zip_code",
                   phone="business_phone_number", email="business_email"),
        licence="NYC Open Data terms of use; no licence stated on the portal entry",
        commercial_use="Published for public reuse; no stated field-of-use limit",
        measured_rows=103_388, measured_on=_MEASURED,
        measured_fill=_fill(business_name=81_001, phone=78_493, email=41_973),
        attribution="New York City Department of Buildings",
        attribution_link="https://www.nyc.gov/site/buildings/",
        notes=("The only catalogued source with a BUSINESS email column: 40.6% of rows "
               "carry one, which skips the domain lookup and the email finder entirely. "
               "21.7% of rows have no business name and are skipped by `normalise` "
               "unless the licensee's own name is there."),
        tags=("trades", "contractors", "city", "has-email"),
    ),
    OpenDataSource(
        key="nyc_dcwp_licences",
        name="New York City DCWP Issued Licenses",
        jurisdiction="NYC",
        domain="data.cityofnewyork.us",
        dataset_id="w7w3-xahh",
        columns=_m(external_key="license_nbr", business_name="business_name",
                   industry="business_category", city="address_city",
                   state="address_state", postal_code="address_zip"),
        licence="NYC Open Data terms of use; no licence stated on the portal entry",
        commercial_use="Published for public reuse; no stated field-of-use limit",
        measured_rows=74_928, measured_on=_MEASURED,
        measured_fill=_fill(business_name=74_927),
        attribution="New York City Department of Consumer and Worker Protection",
        attribution_link="https://www.nyc.gov/site/dca/",
        notes=("`contact_phone` is filled on 72.5% of rows and is NOT mapped: the header "
               "does not say whose line it is, and only an operator may name such a "
               "column (see this module's docstring)."),
        tags=("local-business", "city"),
    ),
    OpenDataSource(
        key="seattle_business_licences",
        name="Seattle Active Business License Tax Certificate",
        jurisdiction="Seattle, WA",
        domain="cos-data.seattle.gov",
        dataset_id="wnbq-64tb",
        columns=_m(external_key="city_account_number", business_name="business_legal_name",
                   industry="naics_description", city="city", state="state",
                   postal_code="zip", phone="business_phone"),
        licence="Public Domain, as stated on the portal entry",
        commercial_use="Public domain; commercial reuse allowed",
        measured_rows=85_896, measured_on=_MEASURED,
        measured_fill=_fill(business_name=85_896, phone=85_466),
        attribution="City of Seattle",
        attribution_link="https://www.seattle.gov/",
        notes=("Every active business in the city, with an NAICS description as the "
               "industry -- so an ICP worded in NAICS terms filters it well."),
        tags=("local-business", "city", "naics"),
    ),
    OpenDataSource(
        key="seattle_tree_services",
        name="Seattle Tree Service Provider Registry",
        jurisdiction="Seattle, WA",
        domain="cos-data.seattle.gov",
        dataset_id="uy6s-ine5",
        columns=_m(external_key="assigned_tsp_number", business_name="business_name",
                   industry="tree_services_provided", phone="phone_number",
                   email="email_address", domain="website"),
        licence="Public Domain, as stated on the portal entry",
        commercial_use="Public domain; commercial reuse allowed",
        measured_rows=115, measured_on=_MEASURED,
        measured_fill=_fill(business_name=115, phone=112, email=113, domain=81),
        attribution="City of Seattle",
        attribution_link="https://www.seattle.gov/sdci",
        notes=("Small but the most complete row shape in the catalogue: name, phone, "
               "email and website on nearly every row."),
        tags=("trades", "city", "has-email"),
    ),
    OpenDataSource(
        key="nola_occupational_licences",
        name="New Orleans Occupational Business Licenses",
        jurisdiction="New Orleans, LA",
        domain="data.nola.gov",
        dataset_id="hjcd-grvu",
        columns=_m(external_key="businesslicensenumber", business_name="businessname",
                   contact_name="ownername", industry="businesstype", city="city",
                   state="state", postal_code="zip", phone="phonenumber"),
        licence="City of New Orleans open data; no licence stated on the portal entry",
        commercial_use="Published for public reuse; no stated field-of-use limit",
        measured_rows=38_238, measured_on=_MEASURED,
        measured_fill=_fill(business_name=26_346, phone=31_804),
        attribution="City of New Orleans",
        attribution_link="https://data.nola.gov/",
        notes=("Only 68.9% of rows carry a business name; the rest are sole traders "
               "whose `ownername` is used instead."),
        tags=("local-business", "city"),
    ),
    OpenDataSource(
        key="mdmont_vehicle_repair",
        name="Montgomery County MD Motor Vehicle Repair and Towing",
        jurisdiction="Montgomery County, MD",
        domain="data.montgomerycountymd.gov",
        dataset_id="dngn-wp3e",
        columns=_m(external_key="registration_no", business_name="corporation_name",
                   industry="registration_type", city="city", state="state",
                   postal_code="zip", phone="business_tel_no"),
        licence="Public Domain, as stated on the portal entry",
        commercial_use="Public domain; commercial reuse allowed",
        measured_rows=2_497, measured_on=_MEASURED,
        measured_fill=_fill(business_name=1_877, phone=2_442),
        attribution="Montgomery County, Maryland",
        attribution_link="https://data.montgomerycountymd.gov/",
        notes="`storage_phone` is the storage lot's line, not the business's, and is not mapped.",
        tags=("auto", "county"),
    ),
    OpenDataSource(
        key="ct_business_registry_active",
        name="Connecticut Business Registry - active businesses",
        jurisdiction="CT",
        domain="data.ct.gov",
        dataset_id="n7gp-d28j",
        columns=_m(external_key="accountnumber", business_name="name",
                   industry="naics_code", city="billingcity", state="billingstate",
                   postal_code="billingpostalcode", email="business_email_address"),
        licence="Public Domain, as stated on the portal entry",
        commercial_use="Public domain; commercial reuse allowed",
        measured_rows=451_141, measured_on=_MEASURED,
        measured_fill=_fill(business_name=451_141, email=441_077, industry=439_956,
                            city=440_747),
        where="status='Active'",
        attribution="Connecticut Secretary of the State",
        attribution_link="https://business.ct.gov/",
        notes=("Every count is over the ACTIVE slice `where` selects -- 451,141 of the "
               "1,312,751 rows the endpoint holds; the rest are forfeited, dissolved, "
               "withdrawn, revoked or cancelled. Measured over all rows the email fill "
               "looks like 62%, and over the active slice it is 97.8%: a dead company "
               "is what has no email, so filtering first is what makes this source "
               "worth reading. The biggest email-bearing source in the catalogue. "
               "`business_email_address` is the address the FILER gave the registry, "
               "which may be an accountant's or a registered agent's rather than the "
               "business's -- treat it as a lead to verify, not a confirmed contact. "
               "Industry is `naics_code` (a NAICS title and code, 439,956 active rows, "
               "measured 2026-12-14), NOT `business_type`: that column is the legal "
               "form (LLC, Stock, Non-Stock), which no strategy's industry term matches, "
               "so the first 4,000 rows imported under it sourced nothing."),
        tags=("registry", "statewide", "has-email"),
    ),
    OpenDataSource(
        key="il_asbestos_contractors",
        name="Illinois IDPH Asbestos Licensed Contractors",
        jurisdiction="IL",
        domain="illinois-edp.data.socrata.com",
        dataset_id="kt5u-9dcu",
        columns=_m(external_key="contractor_id_numb", business_name="contractor_name",
                   contact_name="contact_person", city="city", state="state",
                   postal_code="zip", county="county", phone="phone", email="email"),
        licence="Illinois open data; no licence stated on the portal entry",
        commercial_use="Published for public reuse; no stated field-of-use limit",
        measured_rows=148, measured_on=_MEASURED,
        measured_fill=_fill(business_name=148, phone=148, email=138),
        attribution="Illinois Department of Public Health",
        attribution_link="https://dph.illinois.gov/",
        notes="`fax` is not mapped.",
        tags=("trades", "remediation", "statewide", "has-email"),
    ),
    OpenDataSource(
        key="de_water_well_contractors",
        name="Delaware Water Well Contractors / Pump Installers",
        jurisdiction="DE",
        domain="data.delaware.gov",
        dataset_id="2dnk-irgr",
        columns=_m(external_key="licensenumber", business_name="orgname",
                   industry="licensesubtype", phone="workphone", email="emailaddress"),
        licence="Delaware open data; no licence stated on the portal entry",
        commercial_use="Published for public reuse; no stated field-of-use limit",
        measured_rows=114, measured_on=_MEASURED,
        measured_fill=_fill(business_name=114, phone=114, email=105),
        attribution="State of Delaware",
        attribution_link="https://data.delaware.gov/",
        notes=("`workaddress` is one free-text field, not a city/state/zip triple, so no "
               "location is mapped and these rows carry no state. A strategy that "
               "declares no ICP locations will take them anyway (MEMORY.md M-57)."),
        tags=("trades", "statewide", "has-email"),
    ),
    OpenDataSource(
        key="de_wastewater_licensees",
        name="Delaware On-Site Wastewater Treatment Licensees",
        jurisdiction="DE",
        domain="data.delaware.gov",
        dataset_id="56uc-mvju",
        columns=_m(external_key="licensenumber", business_name="companyname",
                   contact_name="displayname", industry="licensesubtype",
                   phone="companyphone", email="companyemailaddress"),
        licence="Public Domain, as stated on the portal entry",
        commercial_use="Public domain; commercial reuse allowed",
        measured_rows=629, measured_on=_MEASURED,
        measured_fill=_fill(business_name=629, phone=629, email=490),
        attribution="State of Delaware",
        attribution_link="https://data.delaware.gov/",
        notes=("`cellphone` is a personal line and is never mapped; "
               "`business_dataset.map_columns` would refuse it."),
        tags=("trades", "statewide", "has-email"),
    ),
    OpenDataSource(
        key="md_scale_service_companies",
        name="Maryland Registered Service Companies - Scales",
        jurisdiction="MD",
        domain="opendata.maryland.gov",
        dataset_id="xweb-u7gn",
        columns=_m(business_name="company_name", city="city", state="st",
                   postal_code="zip", phone="telephone"),
        licence="Maryland open data; no licence stated on the portal entry",
        commercial_use="Published for public reuse; no stated field-of-use limit",
        measured_rows=41, measured_on=_MEASURED,
        measured_fill=_fill(business_name=41, phone=41),
        attribution="Maryland Department of Agriculture",
        attribution_link="https://opendata.maryland.gov/",
        notes=("No licence-number column, so `normalise` hashes the whole row for the "
               "external key: a row whose any value changes imports as a new record."),
        tags=("trades", "statewide"),
    ),
    OpenDataSource(
        key="md_meter_service_companies",
        name="Maryland Registered Service Companies - Meters",
        jurisdiction="MD",
        domain="opendata.maryland.gov",
        dataset_id="fbmu-4aj2",
        columns=_m(business_name="company_name", city="city", state="st",
                   phone="telephone"),
        licence="Maryland open data; no licence stated on the portal entry",
        commercial_use="Published for public reuse; no stated field-of-use limit",
        measured_rows=45, measured_on=_MEASURED,
        measured_fill=_fill(business_name=45, phone=45),
        attribution="Maryland Department of Agriculture",
        attribution_link="https://opendata.maryland.gov/",
        notes="Same hashed external key as the scales list.",
        tags=("trades", "statewide"),
    ),
    OpenDataSource(
        key="md_plant_dealers",
        name="Maryland Plant Brokers, Dealers and Nurseries",
        jurisdiction="MD",
        domain="opendata.maryland.gov",
        dataset_id="9t97-wp3a",
        columns=_m(business_name="company_name", industry="business_type",
                   county="county"),
        licence="Maryland open data; no licence stated on the portal entry",
        commercial_use="Published for public reuse; no stated field-of-use limit",
        measured_rows=3_983, measured_on=_MEASURED,
        measured_fill=_fill(business_name=3_983),
        attribution="Maryland Department of Agriculture",
        attribution_link="https://opendata.maryland.gov/",
        notes=("`contact_phone` is filled on 80.6% of rows and is NOT mapped: the header "
               "does not say whose line it is."),
        tags=("landscaping", "statewide"),
    ),
    OpenDataSource(
        key="mo_county_clerk_licences",
        name="Missouri County Clerk License Information",
        jurisdiction="MO",
        domain="data.mo.gov",
        dataset_id="hbmv-rqk9",
        columns=_m(external_key="license_number", business_name="dba_name",
                   contact_name="licensee_name", industry="license_type", city="city",
                   state="state", postal_code="zip_code", county="county",
                   phone="business_phone"),
        licence="Missouri open data; no licence stated on the portal entry",
        commercial_use="Published for public reuse; no stated field-of-use limit",
        measured_rows=222, measured_on=_MEASURED,
        measured_fill=_fill(business_name=222, phone=219),
        attribution="State of Missouri",
        attribution_link="https://data.mo.gov/",
        notes="`manager_phone` is a person's line and is never mapped.",
        tags=("local-business", "statewide"),
    ),
    OpenDataSource(
        key="wa_dcyf_childcare",
        name="Washington DCYF Licensed Childcare and School Age Providers",
        jurisdiction="WA",
        domain="data.wa.gov",
        dataset_id="was8-3ni8",
        columns=_m(external_key="wacompassid", business_name="providername",
                   industry="facilitytypegeneric", city="physicalcity",
                   state="physicalstate", postal_code="physicalzip",
                   county="physicalcounty"),
        licence="Washington open data; no licence stated on the portal entry",
        commercial_use="Published for public reuse; no stated field-of-use limit",
        measured_rows=2_554, measured_on=_MEASURED,
        measured_fill=_fill(business_name=2_554),
        attribution="Washington State Department of Children, Youth, and Families",
        attribution_link="https://www.dcyf.wa.gov/",
        notes=("`primarycontactphonenumber` (99.6% filled) and `primarycontactemail` are "
               "a named person's details, not a business line, so neither is mapped. "
               "These are businesses, not the consumer or patient lists DECISIONS "
               "LOCAL-BIZ refuses."),
        tags=("childcare", "statewide"),
    ),
)

_BY_KEY = MappingProxyType({source.key: source for source in SOURCES})


def keys() -> tuple[str, ...]:
    """Every catalogue key, in catalogue order."""
    return tuple(_BY_KEY)


def by_key(key: str) -> OpenDataSource:
    """The entry with that key.

    Raises:
        UnknownSource: no entry has that key.
    """
    try:
        return _BY_KEY[key]
    except KeyError:
        raise UnknownSource(
            f"no lead source named {key!r}; known sources: {', '.join(_BY_KEY)}"
        ) from None


def provenance(source: OpenDataSource) -> dict[str, str]:
    """The provenance keys added to every row of an import of `source`.

    They are source columns as far as the importer is concerned, so
    `business_dataset.normalise` keeps them in `business_records.raw_json` and
    every record can name where it came from and under what licence -- which
    an attribution or share-alike obligation needs and a dataset-level record
    alone cannot give once rows are read one at a time.
    """
    out = {
        f"{PROVENANCE_PREFIX}_key": source.key,
        f"{PROVENANCE_PREFIX}_licence": source.licence,
        f"{PROVENANCE_PREFIX}_url": source.url,
    }
    if source.attribution:
        out[f"{PROVENANCE_PREFIX}_attribution"] = source.attribution
    if source.share_alike:
        out[f"{PROVENANCE_PREFIX}_share_alike"] = "yes"
    if source.assumed_title:
        # Recorded because the registry did not say it: a reader of one row
        # can tell an asserted role from a stated one.
        out[f"{PROVENANCE_PREFIX}_title_assumed"] = source.assumed_title
    return out


def import_mapping(source: OpenDataSource) -> dict[str, str]:
    """`source.columns` plus the title entry, as the importer passes it.

    Separate from `columns`, which stays a record of the source's OWN columns:
    nothing in the registry is called `vectorae_assumed_title`.
    """
    mapping = dict(source.columns)
    if source.assumed_title:
        mapping["title"] = ASSUMED_TITLE_COLUMN
    return mapping


def assumed_title_cell(source: OpenDataSource, row: Mapping[str, object]) -> dict[str, str]:
    """The title cell to merge into `row`, or `{}`.

    Only a row that NAMES A CONTACT gets one. A row with a business and no
    person has nobody to address, and asserting a role for nobody would turn
    the FLAGGED hold #282 asked for into a silent pass.
    """
    if not source.assumed_title:
        return {}
    column = source.columns.get("contact_name")
    if not column:
        return {}
    if not str(row.get(column) or "").strip():
        return {}
    return {ASSUMED_TITLE_COLUMN: source.assumed_title}


# --------------------------------------------------------------------------
# Cross-source duplicate detection
# --------------------------------------------------------------------------

#: Dropped from the end of a business name before comparing. A legal form is
#: kept in the stored name on purpose (MEMORY.md M-55) -- it is dropped only
#: for this comparison, never written back.
_LEGAL_FORMS = (
    "incorporated", "corporation", "company", "limited", "inc", "corp", "co", "llc",
    "llp", "lp", "ltd", "pllc", "pc", "plc", "dba", "the",
)
_PUNCT = re.compile(r"[^a-z0-9]+")
#: Dots go before the words are split, so "L.L.C." is the one token "llc"
#: rather than the three tokens "l", "l", "c", which no legal form matches.
_DOTS = re.compile(r"\.+")


def dedupe_key(business_name: str | None, state: str | None = None) -> str | None:
    """A comparison key for "is this the same business as that one".

    Two registries spell one business differently ("A-1 Heating & Air, LLC" and
    "A1 HEATING AND AIR LLC"), so the raw name cannot be compared. This folds
    case, spells `&` as `and`, drops a leading or trailing legal form, and then
    removes the spacing entirely -- "A-1" and "A1" must land on one key, and
    keeping the word boundary ("a 1" against "a1") is what stops them. It
    pairs the result with the state, because a name alone collides across the
    country ("ABC Plumbing" exists in most states).

    Removing the spacing does make two genuinely different names collide when
    one is the other's words re-split ("Air Tech" and "Airtech"). That is the
    intended direction of error for a report a person reads: it over-reports
    overlap rather than hiding it.

    Returns None when there is no name to compare, so a caller never treats
    two nameless rows as the same business.

    This is a HEURISTIC and it is not symmetric with the lead pipeline's own
    dedupe, which matches on email and phone. It finds the overlap a person
    should know about before importing a second registry over the same area;
    it does not decide what is enrolled or sent.
    """
    if not business_name or not business_name.strip():
        return None
    text = _DOTS.sub("", business_name.lower().replace("&", " and "))
    words = [w for w in _PUNCT.sub(" ", text).split() if w]
    while words and words[-1] in _LEGAL_FORMS:
        words.pop()
    while words and words[0] in _LEGAL_FORMS:
        words.pop(0)
    if not words:
        return None
    return "".join(words) + "|" + (state or "").strip().lower()
