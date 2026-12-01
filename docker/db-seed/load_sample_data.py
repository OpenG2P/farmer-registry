#!/usr/bin/env python3
"""Load sample data into the Farmer Registry Postgres.

Reads:
- Master Data's sample people and households, and its geography (through its
  API, at install). These are the country's: commons-services loads them with
  Load Sample People (masterData.geoSeed.load.samples).
- /seed/seed-data/*.json (farmer sub-tables, shipped in the db-seed image),
  attached to the people Master Data returns.
- the country pack's samples/animals.json in openg2p-data (the image carries
  openg2p-data at OPENG2P_DATA_DIR, /openg2p-data): the sample people's animals,
  which the Livestock Registry loads one by one. Here they become herds.

There is no fallback. Without Master Data, its geography or its sample people
the loader stops with the reason: sample data that is not the country's (other
people, places Master Data does not know) is worse than none.

Mapping:
- every sample person -> g2p_register_farmers
- every person with a household -> g2p_register_household_members
- every sample household -> g2p_register_households (farmer column set)
- lands/farm_inputs/membership_details -> respective tables
- each owner's sample animals -> g2p_register_livestocks, one herd per species,
  breed and livestock system, with the animals' count, on the owner's first
  land -- see sample_herds()
- every farmer gets 1-3 declared main crops (Master Data CROP_COMMODITY codes),
  derived from their sequence number -- see main_crops_for()
- scores.json -> g2p_register_scores
- completion-score computation queue seeded for Farmer + Household registers
"""

import json
import os
import sys
import uuid
from datetime import date
from pathlib import Path

import psycopg2
import psycopg2.extras
from psycopg2.extras import Json


def _import_mds_client():
    """The registry platform's stdlib Master Data client (``/seed/mds_client.py``).

    In the db-seed image it sits next to this script. Run from a checkout, it is
    taken from a sibling registry-platform checkout when there is one. None when
    neither is present, which mds_client_from_env reports as an error.
    """
    try:
        import mds_client  # noqa: PLC0415
        return mds_client
    except ImportError:
        pass
    sibling = Path(__file__).resolve().parents[3] / "registry-platform" / "docker" / "db-seed"
    if (sibling / "mds_client.py").is_file():
        sys.path.insert(0, str(sibling))
        import mds_client  # noqa: PLC0415
        return mds_client
    return None


_mds = _import_mds_client()


def _clean_id(value):
    """Strip whitespace from a foundational ID.

    The ID must be byte-identical to the one held by the ID system: eSignet
    matches it exactly, and the registrant-authentication binding then compares
    the authenticated subject against this column. A grouped ID ("4028 6914
    8701") seeded here can only be authenticated by typing the spaces, which is
    not how the number is entered. Master Data now normalises on load; this
    keeps an already-seeded MDS from reintroducing the grouped form.
    """
    if not isinstance(value, str):
        return value
    return "".join(value.split()) or None


def to_json(value):
    return None if value is None else Json(value)


SEEDER = "seeder"
CREATED_AT = "2026-04-01 00:00:00"

FARMER_DATA_DIR = Path(os.environ.get("FARMER_SEED_DATA_DIR", "/seed/seed-data"))
OPENG2P_DATA_DIR = Path(os.environ.get("OPENG2P_DATA_DIR", "/openg2p-data"))

class SampleDataError(Exception):
    """Sample data cannot be loaded as the country's: db-seed stops with the reason."""


NO_SAMPLES_HINT = (
    "install commons-services with Load Sample People "
    "(masterData.geoSeed.load.samples), or turn Load Sample Data off"
)


def mds_client_from_env():
    """An MdsClient from MDS_* env. Sample people and places come only from Master Data."""
    if not os.environ.get("MDS_API_URL", "").strip():
        raise SampleDataError("MDS_API_URL is not set: the sample farmers are Master Data's "
                              "sample people, so Master Data is needed")
    if _mds is None:
        raise SampleDataError("mds_client.py is not importable (it ships in the registry-platform "
                              "db-seed image at /seed/mds_client.py)")
    return _mds.MdsClient.from_env()


def read_geography(client) -> tuple:
    """(levels, units) of the published geography, from master-data's API."""
    try:
        levels = client.geo_levels()
        units = client.all_geo_units() if levels else []
    except Exception as exc:  # noqa: BLE001 — reported as the reason
        raise SampleDataError(f"Master Data's geography could not be read ({exc})") from None
    if not units:
        raise SampleDataError("Master Data has no published geography: load the country pack "
                              "in commons-services")
    print(f"[load-sample-data] master-data geo: {len(units)} units.")
    return levels, units


def load_geo_chain_by_id(levels: list, units: list) -> dict:
    """unit_id -> (level_mnemonic, name, parent_id), for walking upwards.

    This is what makes the loader country-agnostic. A record carries the id of
    the one unit it sits in; every level above it — and how many there are, and
    what they are called — is read from master-data rather than assumed. The
    five names this file used to hard-code, country/region/district/ward/village,
    describe Kamuntu and nothing else: Ethiopia has four levels and calls the
    middle ones zone and woreda.
    """
    mnemonic = {lv["level_id"]: lv.get("level_mnemonic") for lv in levels}
    return {
        u["unit_id"]: (mnemonic.get(u.get("level_id"), u.get("level_id")), u.get("name"),
                       u.get("parent_unit_id"))
        for u in units
    }


_GEO_BY_ID: dict = {}


def hierarchy_from_pcode(pcode: str) -> dict:
    """Walk a unit's ancestry in master-data, root first."""
    if pcode not in _GEO_BY_ID:
        raise SampleDataError(f"area {pcode!r} is not in Master Data's geography")
    chain = []
    seen, cur = set(), pcode
    while cur and cur in _GEO_BY_ID and cur not in seen:
        seen.add(cur)
        level, name, parent = _GEO_BY_ID[cur]
        chain.append({"level_mnemonic": level, "level_value_mnemonic": name,
                      "level_value_id": cur})
        cur = parent
    chain.reverse()
    return {"hierarchy": chain}


def _pcode(rec: dict) -> str:
    """The Master Data unit the record sits in: a sample person's own, or (for
    land) its owner's, set by number_sample_lands."""
    pcode = rec.get("geo_pcode")
    if not pcode:
        raise SampleDataError(
            f"record {rec.get('internal_record_id') or rec.get('functional_record_id')!r} "
            "has no Master Data area")
    return pcode


def geo_lowest_id(rec: dict) -> str:
    """The id of the record's lowest geo unit, checked against Master Data."""
    pcode = _pcode(rec)
    if pcode not in _GEO_BY_ID:
        raise SampleDataError(f"area {pcode!r} is not in Master Data's geography")
    return pcode


def geo_hierarchy_dict(rec: dict) -> dict:
    """geo_code_hierarchy_json, in the shape registry-core's
    G2PGeoHierarchyService produces at runtime."""
    return hierarchy_from_pcode(_pcode(rec))


def geo_hierarchy(rec: dict):
    return to_json(geo_hierarchy_dict(rec))


def _address_line(parts) -> str:
    """One line from the pack's address parts.

    The pack's address.json declares how a country composes these properly; that
    lives in master-data's country, not here, and sample data does not warrant
    fetching it. Joining the values keeps the information rather than inventing
    a street.
    """
    if not parts:
        return ""
    return ", ".join(str(v) for v in parts.values() if v)


def load_people_from_mds(client) -> tuple:
    """The country's sample people, from master-data.

    Returns (individuals, households) in the dict shape the inserts below take.
    Stops with the reason when Master Data has none (its default).

    These people belong to the country, not to this registry: master-data is
    where the country is declared, so its samples are the ones that match the
    geography and the code lists. What a registry adds on top is its own fields.
    """
    try:
        inds = client.sample_individuals()
        hhs = client.sample_households() if inds else []
    except Exception as exc:  # noqa: BLE001 — reported as the reason
        raise SampleDataError(f"Master Data's sample people could not be read ({exc})") from None

    if not inds:
        raise SampleDataError(f"Master Data has no sample people: {NO_SAMPLES_HINT}")

    head_of = {h["household_id"]: h.get("head_individual_id") for h in hhs}
    by_hh = {}
    for i in inds:
        by_hh.setdefault(i.get("household_id"), []).append(i)

    individuals = []
    for i in inds:
        # The registry's columns are first/middle/last. A pack that names people
        # as given name + father's name maps onto first + last; middle stays
        # empty rather than being filled with something the country does not use.
        individuals.append({
            "internal_record_id": i["individual_id"],
            "functional_record_id": i["individual_id"],
            "household_id": i.get("household_id"),
            "full_name": i.get("full_name"),
            "first_name": i.get("given_name"),
            "middle_name": None,
            "last_name": i.get("fathers_name"),
            "given_name": i.get("given_name"),
            "gender": i.get("gender"),
            # The pack carries a full birth_date. Older packs carry only
            # birth_year, and this fell back to 1 January for them — which put
            # every sample person in the country on the same birthday, so any
            # chart binned by month or day showed one enormous January spike.
            # The fallback stays for those packs; it is not a precision the
            # sample has, it is the only date its column can hold.
            "birth_date": (
                i.get("birth_date")
                or (f"{i['birth_year']}-01-01" if i.get("birth_year") else None)
            ),
            # Only without a birth date: the form keeps one of the two (each is
            # disabled while the other has a value), so a sample farmer with
            # both could not have either edited (G2P-6000).
            "estimated_age": None if (i.get("birth_date") or i.get("birth_year")) else i.get("age"),
            "marital_status": i.get("marital_status"),
            "education_level": i.get("education_level"),
            "foundational_id": _clean_id(i.get("national_id")),
            "foundational_id_masked": None,
            "phone_numbers": ([{"type": "personal", "number": i["phone"], "is_primary": True}]
                              if i.get("phone") else None),
            "emails": None,
            "language_code": None,
            "latitude": i.get("latitude"), "longitude": i.get("longitude"),
            "altitude": None, "plus_code": None,
            "address_line_1": _address_line(i.get("address_parts")),
            "address_line_2": "",
            "postal_code": None,
            "country_code": i.get("country"),
            "geo_pcode": i.get("geo_pcode"),
        })

    households = []
    for h in hhs:
        members = by_hh.get(h["household_id"], [])
        head = next((m for m in members if m["individual_id"] == head_of.get(h["household_id"])), None)
        adults = [m for m in members if (m.get("age") or 0) >= 18]
        households.append({
            "internal_record_id": h["household_id"],
            "functional_record_id": h["household_id"],
            # Registries differ in what they store about a household; supplying
            # the union costs nothing, since each takes only the keys it asks for.
            "head_individual_id": h.get("head_individual_id"),
            "headship_type": h.get("headship_type"),
            "size_adults": len(adults),
            "size_elderly": sum(1 for m in members if (m.get("age") or 0) >= 60),
            "head_name": (head or {}).get("full_name") or "",
            "size_total": h.get("size_total") or len(members),
            "size_children_u5": 0, "size_school_age": 0,
            "number_of_female_members": sum(1 for m in members if m.get("gender") == "FEMALE"),
            "number_of_male_members": sum(1 for m in members if m.get("gender") == "MALE"),
            "latitude": h.get("latitude"), "longitude": h.get("longitude"),
            "altitude": None, "plus_code": None,
            "address_line_1": _address_line(h.get("address_parts")),
            "address_line_2": "",
            "postal_code": None,
            "country_code": h.get("country"),
            "geo_pcode": h.get("geo_pcode"),
        })

    print(f"[load-sample-data] master-data samples: {len(individuals)} individuals, "
          f"{len(households)} households (country={inds[0].get('country')}).")
    return individuals, households


# ── Attaching the registry's own sample rows to the loaded people ───────────
#
# The sub-table fixtures (land, livestock, housing, programmes, vulnerability) link
# to their own ids — i0001, h001. Master Data's people are ETH-IND-0001 and
# ETH-HH-001, so every one of those rows would link to a record that does not exist. Nothing errors: the insert has no
# foreign key to violate, so they land as orphans and the registry comes up with
# farmers who own no land and households with no housing data.
#
# So the links are remapped onto whoever was actually loaded.

_REMAP_STATS = {}


def build_link_remap(individuals: list, households: list, fixture_rows: dict) -> dict:
    """old link id -> loaded record id.

    Distinct old ids are mapped in sorted order onto the loaded records, cycling
    when there are fewer people than the fixtures assume — the country pack
    carries a couple of dozen samples where the CSV carried five hundred, and
    dropping the surplus would empty most of the form.

    Person ids and household ids are mapped separately: a row linking to a
    household must not be handed a person.
    """
    ind_ids = [i["internal_record_id"] for i in individuals]
    hh_ids = [h["internal_record_id"] for h in households]
    if not ind_ids and not hh_ids:
        return {}

    # Ids the fixtures define themselves. Livestock and farm inputs link to their
    # parcel, and a parcel is a fixture row, not a person — remapping that link
    # would move them onto a farmer and lose the parcel. Only links pointing OUT
    # of the fixture set name people or households.
    fixture_own_ids = {
        r["internal_record_id"]
        for rows in fixture_rows.values()
        for r in rows
        if r.get("internal_record_id")
    }

    old_person, old_household = set(), set()
    for rows in fixture_rows.values():
        for r in rows:
            link = r.get("link_internal_record_id")
            if not link or link in fixture_own_ids:
                continue
            # The fixtures' own convention, and the only signal available for
            # the rest: an id starting 'h' is a household, anything else a person.
            (old_household if str(link).startswith("h") else old_person).add(link)

    # An id that already names a loaded record maps to itself. That makes this a
    # strict no-op on the CSV path, where the fixtures and the people share an id
    # space — rather than relying on the two happening to be in the same order.
    loaded = set(ind_ids) | set(hh_ids)
    remap = {}
    for old_set, new_ids in ((sorted(old_person), ind_ids), (sorted(old_household), hh_ids)):
        if not new_ids:
            continue
        unmatched = [o for o in old_set if o not in loaded]
        for old in old_set:
            if old in loaded:
                remap[old] = old
        for index, old in enumerate(unmatched):
            remap[old] = new_ids[index % len(new_ids)]
    return remap


def remap_links(table: str, rows: list, remap: dict) -> list:
    """Repoint a fixture's links, and collapse it to one row per record when it
    was one row per record to begin with.

    Cycling turns 500 links into 21, so a table carrying exactly one row per
    person — housing, vulnerability — would otherwise give each of them a
    couple of dozen. Whether a table is one-per-record is read from the fixture
    rather than configured: if every original link appeared once, it is.
    """
    if not remap:
        return rows
    links = [r.get("link_internal_record_id") for r in rows if r.get("link_internal_record_id")]
    one_per_record = links and len(set(links)) == len(links)

    out, seen, unresolved = [], set(), 0
    for r in rows:
        link = r.get("link_internal_record_id")
        if link in remap:
            r = dict(r, link_internal_record_id=remap[link])
            if one_per_record:
                if r["link_internal_record_id"] in seen:
                    continue
                seen.add(r["link_internal_record_id"])
        elif link:
            # Points at another sub-table row rather than a person — a
            # livestock or farm-input row's parcel. Those ids are internal to
            # the fixture and stay valid.
            unresolved += 1
        out.append(r)

    _REMAP_STATS[table] = (len(rows), len(out), unresolved)
    return out


def number_sample_lands(rows: list, ind_by_id: dict) -> list:
    """Number each sample person's lands LAND-<n>-<k>, in the person's woreda.

    Only for people from master-data. Sample person ETH-IND-0007 is farmer
    FR-0007, and their lands are LAND-0007-1, LAND-0007-2… in their woreda. The
    Crop Sown Registry's sample crop seasons use the same convention for the
    same sample people. Neither registry reads the other; both derive the ids
    from master-data's samples, so a demo shows the same farmers and plots.
    Livestock and farm inputs link to a land by its internal id, which is
    unchanged.
    """
    counts: dict = {}
    for r in rows:
        person = ind_by_id.get(r.get("link_internal_record_id"))
        if not person or not person.get("geo_pcode"):
            continue
        number = person["functional_record_id"].rsplit("-", 1)[-1]
        counts[number] = counts.get(number, 0) + 1
        old = r.get("functional_record_id") or ""
        r["functional_record_id"] = f"LAND-{number}-{counts[number]}"
        r["search_text"] = (r.get("search_text") or "").replace(old, r["functional_record_id"])
        r["geo_pcode"] = person["geo_pcode"]
        r["country_code"] = person.get("country_code") or r.get("country_code")
        if person.get("latitude") is not None:
            r["latitude"], r["longitude"] = person["latitude"], person["longitude"]
    return rows


def report_link_remap() -> None:
    if not _REMAP_STATS:
        return
    for table, (before, after, unresolved) in sorted(_REMAP_STATS.items()):
        note = f"{table}: {before} fixture row(s) -> {after} attached"
        if before != after:
            note += " (one row per record; surplus dropped)"
        if unresolved:
            note += f", {unresolved} linked within the fixture"
        print(f"[load-sample-data]   {note}")


def env(name: str) -> str:
    value = os.environ.get(name, "")
    if not value:
        print(f"[load-sample-data] Missing env var: {name}", file=sys.stderr)
        sys.exit(1)
    return value


def load_json(path: Path):
    if not path.is_file():
        print(f"[load-sample-data] Missing file: {path}", file=sys.stderr)
        sys.exit(1)
    return json.loads(path.read_text())


# SOURCE_OF_INCOME is read live from Master Data, whose codes are SOI_-prefixed
# and only four: the seed JSON predates that and uses a wider, unprefixed set.
# Map it on the way in — otherwise every sample farmer carries a code the
# dropdown cannot show and the attribute validator rejects on the next edit.
INCOME_MAP = {
    "CROP_PRODUCTION": "SOI_CROP_PRODUCTION",
    "CROP_FARMING": "SOI_CROP_PRODUCTION",
    "LIVESTOCK_PRODUCTION": "SOI_LIVESTOCK_PRODUCTION",
    "LIVESTOCK": "SOI_LIVESTOCK_PRODUCTION",
    "GOVERNMENT_NGO_SUPPORT": "SOI_GOVERNMENT_NGO_SUPPORT",
    "OTHERS": "SOI_OTHERS",
    "REMITTANCES": "SOI_OTHERS",
    "WAGE_LABOR": "SOI_OTHERS",
    "BUSINESS_TRADE": "SOI_OTHERS",
}


def _map_income(value):
    """(code, other_text) for Master Data's SOURCE_OF_INCOME list.

    A missing value stays missing rather than being invented. A specific source
    that has no MDS code of its own (remittances, wage labour...) becomes
    SOI_OTHERS, and its name moves to source_of_income_other so it is not lost.
    """
    if not value:
        return None, None
    key = str(value).upper()
    if key.startswith("SOI_"):
        return key, None
    code = INCOME_MAP.get(key, "SOI_OTHERS")
    other = key.replace("_", " ").title() if code == "SOI_OTHERS" and key != "OTHERS" else None
    return code, other


def _as_int(v):
    return int(v) if v not in (None, "") else None


def _fr_id(ind: dict) -> str:
    """Farmer functional id from the individual's id -> FR-####.

    Take the LAST segment, not [1]. The docstring's `IND-####` was only ever the
    two-segment shape; Master Data's sample population is country-prefixed
    (`ETH-IND-0001`), where [1] is the literal 'IND' — so every farmer got the
    same `FR-IND`. The insert only carries `ON CONFLICT (internal_record_id)`,
    which does not cover the unique index on functional_record_id, so the second
    row aborted the transaction: db-seed failed with zero rows loaded, retried,
    and failed identically until BackoffLimitExceeded.
    """
    return "FR-" + ind["functional_record_id"].rsplit("-", 1)[-1]


# Main crops a sample farmer declares at registration: Master Data
# CROP_COMMODITY codes (ETH agriculture pack), the common Ethiopian staples.
# Deterministic -- picked by the farmer's sequence number, so a re-seed and the
# demo script agree on who grows what -- and never repeated within a farmer.
SAMPLE_MAIN_CROPS = [
    "CROP_TEFF", "CROP_BREAD_WHEAT", "CROP_MAIZE",
    "CROP_SORGHUM", "CROP_BARLEY", "CROP_FABA_BEAN",
]


def main_crops_for(ind: dict) -> list:
    """1-3 CROP_COMMODITY codes for a sample farmer, from their sequence number.

    FR-0001 -> 1 crop, FR-0002 -> 2, FR-0003 -> 3, FR-0004 -> 1 ...; the first
    crop rotates through SAMPLE_MAIN_CROPS and the rest follow it, so the
    sample spreads over all six codes. A farmer id with no number falls back
    to the first crop alone.
    """
    tail = _fr_id(ind).rsplit("-", 1)[-1]
    if not tail.isdigit():
        return SAMPLE_MAIN_CROPS[:1]
    n = int(tail)
    count = (n - 1) % 3 + 1
    start = (n - 1) % len(SAMPLE_MAIN_CROPS)
    return [SAMPLE_MAIN_CROPS[(start + k) % len(SAMPLE_MAIN_CROPS)] for k in range(count)]


def search_text_person(p: dict) -> str:
    parts = [
        p["functional_record_id"], p["full_name"],
        p.get("foundational_id") or "", p.get("gender") or "",
        p.get("birth_date") or "", p.get("marital_status") or "",
    ]
    # str() every part: master-data now returns birth_date as a real date rather
    # than the "<year>-01-01" string this used to synthesise, and join() rejects a
    # non-str — which failed the whole seed with zero records loaded.
    return " ".join(str(x) for x in parts if x)


def insert_farmers(cur, individuals: list, extras_by_id: dict,
                   head_by_household: dict | None = None) -> None:
    columns = [
        "internal_record_id", "functional_record_id",
        "link_internal_record_id", "link_foundational_id",
        "record_name", "record_image_document_id",
        "created_by", "created_at", "last_approved_at", "last_approved_by",
        "search_text", "record_status", "record_status_reason",
        "foundational_id", "first_name", "middle_name", "last_name",
        "given_name", "prefix", "suffix", "gender", "birth_date",
        "phone_numbers", "emails", "marital_status", "occupation",
        "income_level", "language_code", "registration_date",
        "latitude", "longitude", "altitude", "plus_code",
        "address_line_1", "address_line_2", "postal_code", "country_code",
        "geo_lowest_level_value_id", "geo_code_hierarchy_json",
        "estimated_age", "has_personal_phone", "disabled",
        "source_of_income", "source_of_income_other",
        "language_spoken", "education_level", "national_id_masked",
        "main_crops",
        "is_head", "has_national_id",
    ]
    head_by_household = head_by_household or {}
    rows = []
    for ind in individuals:
        ex = extras_by_id.get(ind["internal_record_id"], {})
        # Head of household: known only when the household names its head (Master
        # Data samples do); otherwise NULL rather than a guess.
        head_id = head_by_household.get(ind.get("household_id")) if ind.get("household_id") else None
        is_head = (ind["internal_record_id"] == head_id) if head_id else None
        rows.append(
            (
                ind["internal_record_id"], _fr_id(ind),
                ind.get("household_id"), None,
                ind["full_name"], None,
                SEEDER, CREATED_AT, CREATED_AT, SEEDER,
                search_text_person(ind), "ACTIVE", None,
                ind.get("foundational_id"), ind["first_name"],
                ind.get("middle_name"), ind["last_name"], ind["given_name"],
                None, None, ind["gender"], ind["birth_date"],
                to_json(ind.get("phone_numbers")),
                to_json([{"type": "personal", "address": ind["emails"], "is_primary": True}]
                        if ind.get("emails") else None),
                ind["marital_status"], None, None,
                ind.get("language_code"), "2026-04-01",
                ind["latitude"], ind["longitude"], ind["altitude"], ind["plus_code"],
                ind["address_line_1"], ind["address_line_2"],
                ind["postal_code"], ind["country_code"],
                geo_lowest_id(ind), geo_hierarchy(ind),
                _as_int(ind.get("estimated_age")), ex.get("has_personal_phone"),
                ex.get("disabled"), _map_income(ex.get("source_of_income"))[0],
                ex.get("source_of_income_other") or _map_income(ex.get("source_of_income"))[1],
                ex.get("language_spoken"),
                ind.get("education_level"), ind.get("foundational_id_masked"),
                to_json(main_crops_for(ind)),
                is_head, bool(ind.get("foundational_id")),
            )
        )
    sql = (
        'INSERT INTO "public"."g2p_register_farmers" ('
        + ", ".join(f'"{c}"' for c in columns)
        + ") VALUES %s ON CONFLICT (\"internal_record_id\") DO NOTHING"
    )
    psycopg2.extras.execute_values(cur, sql, rows, template=None, page_size=200)
    print(f"[load-sample-data]   -> g2p_register_farmers: {len(rows)}")


def insert_farmer_disabilities(cur, individuals: list, extras_by_id: dict) -> None:
    """A disabled sample farmer's disability, in the Farmer Disability register.

    Disability is a child register of the farmer (one row per disability): the
    farmer keeps only "disabled". Same values as before, from the farmer extras.
    """
    columns = COMMON_COLUMNS + ["disability_domains", "disability_severity"]
    rows = []
    for ind in individuals:
        ex = extras_by_id.get(ind["internal_record_id"], {})
        if not ex.get("disabled") or not ex.get("disability_type"):
            continue
        rows.append(
            (
                str(uuid.uuid5(uuid.NAMESPACE_URL, f"fr-disability:{ind['internal_record_id']}")), None,
                ind["internal_record_id"], ind.get("foundational_id"),
                ind["full_name"], None,
                SEEDER, CREATED_AT, CREATED_AT, SEEDER,
                f"{ind['full_name']} {ex.get('disability_type')}", "ACTIVE", None,
                ex.get("disability_type"), ex.get("disability_severity"),
            )
        )
    if not rows:
        print("[load-sample-data]   -> g2p_register_farmer_disability: 0")
        return
    sql = (
        'INSERT INTO "public"."g2p_register_farmer_disability" ('
        + ", ".join(f'"{c}"' for c in columns)
        + ") VALUES %s ON CONFLICT (\"internal_record_id\") DO NOTHING"
    )
    psycopg2.extras.execute_values(cur, sql, rows, template=None, page_size=200)
    print(f"[load-sample-data]   -> g2p_register_farmer_disability: {len(rows)}")


def insert_households(cur, households: list) -> None:
    columns = [
        "internal_record_id", "functional_record_id",
        "link_internal_record_id", "link_foundational_id",
        "record_name", "record_image_document_id",
        "created_by", "created_at", "last_approved_at", "last_approved_by",
        "search_text", "record_status", "record_status_reason",
        "latitude", "longitude", "altitude", "plus_code",
        "address_line_1", "address_line_2", "postal_code", "country_code",
        "geo_lowest_level_value_id", "geo_code_hierarchy_json",
        "household_head", "size_of_group", "number_of_children",
        "number_of_elderly_members",
        "number_of_female_members", "number_of_male_members",
    ]
    rows = []
    for hh in households:
        num_children = (_as_int(hh.get("size_children_u5")) or 0) + (
            _as_int(hh.get("size_school_age")) or 0
        )
        rows.append(
            (
                hh["internal_record_id"], hh["functional_record_id"],
                None, None,
                f"{hh['head_name']} {hh['functional_record_id']}", None,
                SEEDER, CREATED_AT, CREATED_AT, SEEDER,
                f"{hh['functional_record_id']} {hh['head_name']}", "ACTIVE", None,
                hh["latitude"], hh["longitude"], hh["altitude"], hh["plus_code"],
                hh["address_line_1"], hh["address_line_2"],
                hh["postal_code"], hh["country_code"],
                geo_lowest_id(hh), geo_hierarchy(hh),
                hh["head_name"], _as_int(hh.get("size_total")), num_children,
                _as_int(hh.get("size_elderly")),
                _as_int(hh.get("number_of_female_members")),
                _as_int(hh.get("number_of_male_members")),
            )
        )
    sql = (
        'INSERT INTO "public"."g2p_register_households" ('
        + ", ".join(f'"{c}"' for c in columns)
        + ") VALUES %s ON CONFLICT (\"internal_record_id\") DO NOTHING"
    )
    psycopg2.extras.execute_values(cur, sql, rows, template=None, page_size=200)
    print(f"[load-sample-data]   -> g2p_register_households: {len(rows)}")


def _seq(record: dict) -> int:
    # Last segment, for the same reason as _fr_id: on a country-prefixed id
    # (`ETH-HH-001`) index [1] is 'HH' and int() raises. This is only reached
    # after the farmers insert, which is why _fr_id failed first.
    return int(record["functional_record_id"].rsplit("-", 1)[-1])


def _age_of(ind: dict):
    """The person's age in years: from the birth date, else the estimated age."""
    born = ind.get("birth_date")
    if born:
        try:
            d = date.fromisoformat(str(born)[:10])
        except ValueError:
            d = None
        if d is not None:
            today = date.today()
            return today.year - d.year - ((today.month, today.day) < (d.month, d.day))
    return _as_int(ind.get("estimated_age"))


def _relationship_to_head(ind: dict, is_head: bool) -> str:
    """A RELATIONSHIP_TO_HEAD code (Master Data list) for a sample member.

    The sample people carry no relationship, so it is inferred the same way the
    1.2 intake-form loader does: the head is SELF, a minor a CHILD, a married
    adult a SPOUSE, anyone else an OTHER_RELATIVE.
    """
    if is_head:
        return "SELF"
    age = _age_of(ind)
    if age is not None and age < 18:
        return "CHILD"
    if (ind.get("marital_status") or "").upper() == "MARRIED":
        return "SPOUSE"
    return "OTHER_RELATIVE"


def insert_household_members(cur, members: list, ind_by_id: dict, remap: dict,
                             head_by_household: dict | None = None) -> None:
    columns = [
        "internal_record_id", "functional_record_id",
        "link_internal_record_id", "link_foundational_id",
        "record_name", "record_image_document_id",
        "created_by", "created_at", "last_approved_at", "last_approved_by",
        "search_text", "record_status", "record_status_reason",
        "foundational_id", "first_name", "middle_name", "last_name",
        "given_name", "prefix", "suffix", "gender", "birth_date",
        "phone_numbers", "emails", "marital_status", "occupation",
        "income_level", "language_code", "education_level", "registration_date",
        "latitude", "longitude", "altitude", "plus_code",
        "address_line_1", "address_line_2", "postal_code", "country_code",
        "geo_lowest_level_value_id", "geo_code_hierarchy_json", "is_disabled",
        "relationship_to_the_head",
    ]
    head_by_household = head_by_household or {}
    farmer_ids = set(ind_by_id)  # the people loaded as farmers
    rows = []
    skipped = 0
    farmers_skipped = 0
    for m in members:
        # member_individual_id names a person in the FIXTURE's id space — the same
        # space link_internal_record_id uses. remap_links repoints only the link,
        # so this one still has to be resolved here, or the lookup is a fixture id
        # ('i0001') against a dict keyed by the loaded master-data ids and the load
        # dies on the first member.
        #
        # Resolving can legitimately come up empty: the remap cycles a couple of
        # dozen loaded people onto hundreds of fixture ids, so a member may name
        # someone this country pack never loaded. Skip that row — a household
        # short one member is worth more than no sample data at all.
        member_id = m.get("member_individual_id")
        ind = ind_by_id.get(remap.get(member_id, member_id))
        if ind is None:
            skipped += 1
            continue
        # A farmer is one of the household's FARMING members, read from the
        # Farmer register (linked to the household); this register holds the
        # non-farming members only. Every sample person is loaded as a farmer,
        # so none of them is added again here.
        if ind["internal_record_id"] in farmer_ids:
            farmers_skipped += 1
            continue
        # Only knowable when the household names its head (Master Data samples
        # do); otherwise both stay NULL rather than guessing a head.
        head_id = head_by_household.get(m["link_internal_record_id"])
        is_head = (ind["internal_record_id"] == head_id) if head_id else None
        rows.append(
            (
                m["internal_record_id"], m["functional_record_id"],
                m["link_internal_record_id"], None,
                ind["full_name"], None,
                SEEDER, CREATED_AT, CREATED_AT, SEEDER,
                search_text_person(ind), "ACTIVE", None,
                ind.get("foundational_id"), ind["first_name"],
                ind.get("middle_name"), ind["last_name"], ind["given_name"],
                None, None, ind["gender"], ind["birth_date"],
                to_json(ind.get("phone_numbers")),
                to_json([{"type": "personal", "address": ind["emails"], "is_primary": True}]
                        if ind.get("emails") else None),
                ind["marital_status"], None, None,
                ind.get("language_code"), ind.get("education_level"), "2026-04-01",
                ind["latitude"], ind["longitude"], ind["altitude"], ind["plus_code"],
                ind["address_line_1"], ind["address_line_2"],
                ind["postal_code"], ind["country_code"],
                geo_lowest_id(ind), geo_hierarchy(ind),
                m.get("is_disabled"),
                _relationship_to_head(ind, is_head) if head_id else None,
            )
        )
    sql = (
        'INSERT INTO "public"."g2p_register_household_members" ('
        + ", ".join(f'"{c}"' for c in columns)
        + ") VALUES %s ON CONFLICT (\"internal_record_id\") DO NOTHING"
    )
    psycopg2.extras.execute_values(cur, sql, rows, template=None, page_size=200)
    note = f" ({skipped} skipped — member names a person this pack did not load)" if skipped else ""
    if farmers_skipped:
        note += f" ({farmers_skipped} farmer(s) left to the Farmer register as farming members)"
    print(f"[load-sample-data]   -> g2p_register_household_members: {len(rows)}{note}")


COMMON_COLUMNS = [
    "internal_record_id", "functional_record_id",
    "link_internal_record_id", "link_foundational_id",
    "record_name", "record_image_document_id",
    "created_by", "created_at", "last_approved_at", "last_approved_by",
    "search_text", "record_status", "record_status_reason",
]

# (table, json_file, extra_cols, json_cols)
SUB_TABLES = [
    (
        "g2p_register_lands", "lands.json",
        [
            "land_ownership_type", "certificate_storage_id", "land_size", "unit",
            "soil_fertility", "current_land_use", "farming_type",
            "year_of_acquisition", "means_of_acquisition",
            "latitude", "longitude", "altitude", "plus_code",
            "address_line_1", "address_line_2", "postal_code", "country_code",
            "geo_lowest_level_value_id", "geo_code_hierarchy_json",
            "shape_type", "shape_coordinates_json",
        ],
        {"geo_code_hierarchy_json", "shape_coordinates_json"},
    ),
    (
        "g2p_register_farm_inputs", "farm_inputs.json",
        [
            "fertilizer_use", "pesticide_use", "insecticide_use",
            "improved_seed_use", "water_source",
            "access_to_machinery", "access_to_finance",
        ],
        set(),
    ),
    (
        "g2p_register_membership_details", "membership_details.json",
        [
            "is_primary_cooperative_member", "primary_cooperative_name",
            "is_cooperative_union_member", "cooperative_union_name",
            "is_farmer_cluster_member", "farmer_cluster_role",
        ],
        set(),
    ),
]


LIVESTOCK_COLUMNS = ["livestock_type", "breed", "head_count", "livestock_system"]


def _label(code) -> str:
    """LSTK_CATTLE -> Cattle, BREED_LOCAL -> Local: the herd's record name."""
    return str(code).split("_", 1)[-1].replace("_", " ").title() if code else ""


def sample_animals_file(individuals: list):
    """The pack's samples/animals.json for these people, or None when the pack has none.

    The pack is the one the people's IDs name (ETH-IND-0007 -> packs/ETH), the
    country Master Data was installed with.
    """
    countries = {str(i["internal_record_id"]).split("-", 1)[0] for i in individuals}
    if len(countries) != 1:
        raise SampleDataError(f"Master Data's sample people are of more than one pack: {sorted(countries)}")
    path = OPENG2P_DATA_DIR / "packs" / countries.pop() / "samples" / "animals.json"
    return path if path.is_file() else None


def sample_herds(animals: list, ind_by_id: dict, lands: list) -> list:
    """Each owner's sample animals as herds: one per species, breed and livestock system.

    The same animals the Livestock Registry loads one by one (samples/animals.json),
    so the two registries agree on a farmer's livestock: farmer FR-0007's herds
    count the animals the Livestock Registry holds for FR-0007. A herd is on the
    owner's first land (LAND-0007-1), the Farmer Registry's place for livestock;
    its codes are Master Data's LIVESTOCK_TYPE, LIVESTOCK_BREED and
    LIVESTOCK_SYSTEM values. Herd IDs are fixed: LIVESTOCK-<n>-<k>.
    """
    first_land = {}
    for land in lands:
        owner = land.get("link_internal_record_id")
        if owner in ind_by_id and land.get("functional_record_id", "").endswith("-1"):
            first_land[owner] = land["internal_record_id"]
    herds: dict = {}
    for a in sorted(animals, key=lambda a: (a["owner_individual_id"], a["seq"])):
        owner = a["owner_individual_id"]
        if owner not in ind_by_id:
            raise SampleDataError(f"sample animal {owner}/{a['seq']}: {owner} is not one of Master Data's "
                                  "sample people (Master Data and this image hold different packs?)")
        if owner not in first_land:
            raise SampleDataError(f"sample animal {owner}/{a['seq']}: {owner} has no sample land to keep it on")
        key = (owner, a["species"], a.get("breed"), a.get("livestock_system"))
        herds[key] = herds.get(key, 0) + 1
    rows, per_owner = [], {}
    for (owner, species, breed, system), count in herds.items():
        number = _fr_id(ind_by_id[owner]).rsplit("-", 1)[-1]
        per_owner[owner] = per_owner.get(owner, 0) + 1
        herd_id = f"LIVESTOCK-{number}-{per_owner[owner]}"
        name = f"{_label(species)} {_label(breed)}".strip()
        rows.append({
            "internal_record_id": f"lvst-{number}-{per_owner[owner]}", "functional_record_id": herd_id,
            "link_internal_record_id": first_land[owner], "record_name": name,
            "search_text": " ".join(v for v in (herd_id, name.upper(), system) if v),
            "livestock_type": species, "breed": breed, "head_count": count, "livestock_system": system,
        })
    return rows


def insert_sub_table(cur, table: str, rows_json: list, extra_cols: list, json_cols: set) -> None:
    if not rows_json:
        print(f"[load-sample-data]   -> {table}: 0 (empty)")
        return
    columns = COMMON_COLUMNS + extra_cols
    rows = []
    for r in rows_json:
        common = [
            r["internal_record_id"], r["functional_record_id"],
            r["link_internal_record_id"], r.get("link_foundational_id"),
            r["record_name"],
            r.get("record_image_document_id") or r.get("record_image_storage_id"),
            r.get("created_by", SEEDER), r.get("created_at", CREATED_AT),
            r.get("last_approved_at", CREATED_AT), r.get("last_approved_by", SEEDER),
            r["search_text"], r.get("record_status", "ACTIVE"),
            r.get("record_status_reason"),
        ]
        extras = [
            to_json(r.get(c)) if c in json_cols else r.get(c) for c in extra_cols
        ]
        rows.append(tuple(common + extras))
    sql = (
        f'INSERT INTO "public"."{table}" ('
        + ", ".join(f'"{c}"' for c in columns)
        + ") VALUES %s ON CONFLICT (\"internal_record_id\") DO NOTHING"
    )
    psycopg2.extras.execute_values(cur, sql, rows, template=None, page_size=200)
    print(f"[load-sample-data]   -> {table}: {len(rows)}")


def insert_scores(cur, scores: list) -> None:
    if not scores:
        return
    columns = [
        "internal_record_id", "register_id", "score_type", "score_definition_id",
        "link_internal_record_id", "triggered_by_cr_id", "triggered_by_submission_id",
        "computed_score", "computed_at",
    ]
    rows = [tuple(r.get(c) for c in columns) for r in scores]
    sql = (
        'INSERT INTO "public"."g2p_register_scores" ('
        + ", ".join(f'"{c}"' for c in columns)
        + ") VALUES %s ON CONFLICT (\"internal_record_id\") DO NOTHING"
    )
    psycopg2.extras.execute_values(cur, sql, rows, template=None, page_size=200)
    print(f"[load-sample-data]   -> g2p_register_scores: {len(rows)}")


# Stable namespace so re-running the seed produces the same queue_id per
# (register, record, section) — with ON CONFLICT DO NOTHING this makes the
# completion-score enqueue idempotent.
_QUEUE_NS = uuid.UUID("a1b2c3d4-0000-4000-8000-000000000002")


def get_register_id(cur, mnemonic: str):
    cur.execute(
        'SELECT register_id FROM "public"."g2p_register_definitions" '
        "WHERE register_mnemonic = %s",
        (mnemonic,),
    )
    row = cur.fetchone()
    return row[0] if row else None


def qualifying_sections(cur, register_id: str) -> list:
    """Own-register sections plus list sections, EXCLUDING sections backed by a
    CORE_TABLE register (e.g. Score). The completion-score worker resolves a
    section's model as G2PRegister<section_register_mnemonic> from the extensions
    register_domain.models; CORE_TABLE registers have no such generated model, so
    enqueuing them makes the worker fail."""
    cur.execute(
        "SELECT s.section_id, s.section_register_id, s.is_list, d.register_purpose "
        'FROM "public"."g2p_register_sections" s '
        'LEFT JOIN "public"."g2p_register_definitions" d '
        "  ON d.register_id = s.section_register_id "
        "WHERE s.register_id = %s",
        (register_id,),
    )
    out = []
    for section_id, section_register_id, is_list, purpose in cur.fetchall():
        if section_register_id != register_id and not is_list:
            continue
        if purpose == "CORE_TABLE":
            continue
        out.append(section_id)
    return out


def enqueue_completion_scores(cur, register_id: str, record_ids: list) -> None:
    if not register_id:
        print("[load-sample-data]   -> completion-score queue: register not found, skipped")
        return
    sections = qualifying_sections(cur, register_id)
    if not sections:
        print(f"[load-sample-data]   -> completion-score queue ({register_id}): no sections")
        return
    rows = []
    for rid in record_ids:
        for sid in sections:
            queue_id = str(uuid.uuid5(_QUEUE_NS, f"{register_id}:{rid}:{sid}"))
            rows.append((queue_id, register_id, rid, sid, None, None, "PENDING", 0))
    columns = [
        "queue_id", "register_id", "internal_record_id", "section_id",
        "change_request_id", "submission_id",
        "compute_status", "compute_number_of_attempts",
    ]
    sql = (
        'INSERT INTO "public"."g2p_completion_score_computation_queue" ('
        + ", ".join(f'"{c}"' for c in columns)
        + ") VALUES %s ON CONFLICT (queue_id) DO NOTHING"
    )
    psycopg2.extras.execute_values(cur, sql, rows, template=None, page_size=500)
    print(
        f"[load-sample-data]   -> completion-score queue: {len(rows)} rows "
        f"({len(record_ids)} records x {len(sections)} sections)"
    )


def main() -> None:
    print("[load-sample-data] Starting…")
    print(f"[load-sample-data] FARMER_SEED_DATA_DIR = {FARMER_DATA_DIR}")

    # Before anything derives a geo id. Read once; every record resolves
    # against this rather than reopening master-data per row.
    global _GEO_BY_ID
    mds = mds_client_from_env()
    levels, units = read_geography(mds)
    _GEO_BY_ID = load_geo_chain_by_id(levels, units)

    # The people are Master Data's sample people: the country's, on its
    # geography and code lists.
    individuals, households = load_people_from_mds(mds)
    ind_by_id = {i["internal_record_id"]: i for i in individuals}
    animals_path = sample_animals_file(individuals)

    farmer_extras = {f["internal_record_id"]: f for f in load_json(FARMER_DATA_DIR / "farmers.json")}
    members = load_json(FARMER_DATA_DIR / "household_members.json")

    conn = psycopg2.connect(
        host=env("PGHOST"),
        port=os.environ.get("PGPORT", "5432"),
        dbname=env("PGDATABASE"),
        user=env("PGUSER"),
        password=env("PGPASSWORD"),
    )
    conn.autocommit = False
    cur = conn.cursor()

    # Read every fixture first: the remap has to see all the links before it can
    # assign them, or two tables referring to the same person would disagree.
    fixtures = {fname: load_json(FARMER_DATA_DIR / fname) for _, fname, _, _ in SUB_TABLES}
    fixtures["scores.json"] = load_json(FARMER_DATA_DIR / "scores.json")
    fixtures["household_members.json"] = members
    remap = build_link_remap(individuals, households, fixtures)
    if remap:
        print(f"[load-sample-data] attaching fixture rows to {len(set(remap.values()))} "
              f"loaded record(s) ({len(remap)} fixture id(s) remapped):")

    try:
        head_by_household = {hh["internal_record_id"]: hh.get("head_individual_id") for hh in households}
        insert_farmers(cur, individuals, farmer_extras, head_by_household)
        insert_farmer_disabilities(cur, individuals, farmer_extras)
        insert_households(cur, households)
        insert_household_members(
            cur, remap_links("g2p_register_household_members", members, remap),
            ind_by_id, remap, head_by_household)
        lands = []
        for table, fname, extras, json_cols in SUB_TABLES:
            rows = remap_links(table, fixtures[fname], remap)
            if table == "g2p_register_lands":
                rows = number_sample_lands(rows, ind_by_id)
                # A sample person's land is in their area (number_sample_lands).
                for r in rows:
                    r["geo_lowest_level_value_id"] = geo_lowest_id(r)
                    r["geo_code_hierarchy_json"] = geo_hierarchy_dict(r)
                lands = rows
            insert_sub_table(cur, table, rows, extras, json_cols)
        if animals_path is None:
            print("[load-sample-data]   -> g2p_register_livestocks: 0 (the pack has no samples/animals.json)")
        else:
            herds = sample_herds(load_json(animals_path), ind_by_id, lands)
            print(f"[load-sample-data] herds from {animals_path.relative_to(OPENG2P_DATA_DIR)}:")
            insert_sub_table(cur, "g2p_register_livestocks", herds, LIVESTOCK_COLUMNS, set())
        insert_scores(cur, remap_links("g2p_register_scores", fixtures["scores.json"], remap))

        # Seed completion-score computation queue for Farmer + Household records.
        enqueue_completion_scores(
            cur, get_register_id(cur, "Farmer"),
            [ind["internal_record_id"] for ind in individuals],
        )
        enqueue_completion_scores(
            cur, get_register_id(cur, "Household"),
            [hh["internal_record_id"] for hh in households],
        )

        conn.commit()
        report_link_remap()
        print("[load-sample-data] Done.")
    except Exception as exc:
        conn.rollback()
        print(f"[load-sample-data] FAILED: {exc}", file=sys.stderr)
        raise
    finally:
        cur.close()
        conn.close()


if __name__ == "__main__":
    try:
        main()
    except SampleDataError as exc:
        print(f"[load-sample-data] ERROR: {exc}", file=sys.stderr)
        sys.exit(1)
