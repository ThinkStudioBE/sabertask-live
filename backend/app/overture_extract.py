"""North America's companies, out of Overture Maps, as a register extract.

    pip install duckdb
    python -m app.overture_extract us_ca.csv            # fetch and write
    python -m app.overture_extract us_ca.csv --from na.parquet
    python -m app.load_register us_ca.csv --country US --source "Overture 2026-11-18"
    python -m app.load_register us_ca.csv --country CA --source "Overture 2026-11-18"

Runs on a laptop, not on the server: it reads a few gigabytes of open data
from Overture's public bucket and keeps the few hundred thousand rows that are
these industries in the US and Canada. The CSV it writes is what
`load_register` reads for Belgium too, with a `country` and a `region` column
added, so one loader serves every country that is a download.

What is kept, and why:
- no listing Overture marks as closed (most carry no status, which is open);
- only the categories in `registers.OVERTURE_SEGMENTS`;
- only listings with a website, a mail address or a phone number, because a
  company nobody can reach is not a lead;
- a website on a social network or a directory is dropped, the rest of the
  listing is kept;
- a mail address is kept only if it is shaped like one and is not a
  template's placeholder.

The data is Overture's, under CDLA-Permissive-2.0 (Foursquare's part under
Apache-2.0). Both allow this use; the source is named on every company made
from it.
"""
import csv
import re
import sys
from typing import List, Optional

from . import registers
from .webcheck import is_directory, is_placeholder, _host

RELEASE = "2026-11-18.0"
SOURCE = ("s3://overturemaps-us-west-2/release/" + RELEASE
          + "/theme=places/type=place/*")
ADDRESS = re.compile(r"^[^@\s<>,;]+@[^@\s<>,;]+\.[a-z]{2,}$")
COLUMNS = ("country", "reg_id", "name", "nace", "segment", "zipcode", "city",
           "region", "street", "email", "phone", "website")


def fetch(parquet: str) -> None:
    import duckdb
    con = duckdb.connect()
    con.execute("INSTALL httpfs; LOAD httpfs; SET s3_region='us-west-2';")
    con.execute("""
    COPY (SELECT id, names.primary AS name, taxonomy.primary AS cat, websites,
           phones, emails, addresses[1].freeform AS street,
           addresses[1].locality AS city, addresses[1].postcode AS postcode,
           addresses[1].region AS region, addresses[1].country AS country,
           confidence, operating_status
    FROM read_parquet(?, filename=false, hive_partitioning=1)
    WHERE bbox.xmin BETWEEN -170 AND -50 AND bbox.ymin BETWEEN 15 AND 75
      AND taxonomy.primary IN (SELECT unnest(?::VARCHAR[]))
      AND addresses[1].country IN ('US', 'CA')) TO '""" + parquet.replace("'", "")
                + "' (FORMAT parquet)",
                [SOURCE, sorted(registers.OVERTURE_SEGMENTS)])


def _first(values, keep) -> Optional[str]:
    for value in values or []:
        value = (value or "").strip()
        if value and keep(value):
            return value
    return None


def _website(value: str) -> bool:
    host = _host(value)
    return bool(host) and "." in host and not is_directory(host)


def _mail(value: str) -> bool:
    value = value.lower()
    return bool(ADDRESS.match(value)) and not is_placeholder(value.split("@")[1])


def _region(raw: Optional[str]) -> Optional[str]:
    """CA-ON and ON both mean Ontario; keep the part after the dash."""
    raw = (raw or "").strip().upper()
    return raw.split("-", 1)[-1][:3] or None


def write(parquet: str, out: str) -> dict:
    import duckdb
    con = duckdb.connect()
    rows = con.execute(
        "SELECT id, name, cat, websites, phones, emails, street, city, postcode, "
        "region, country FROM read_parquet(?) "
        # Most listings carry no status at all, which means open: only the
        # ones marked closed are left out.
        "WHERE coalesce(operating_status, 'open') NOT IN "
        "('closed', 'permanently_closed', 'temporarily_closed')",
        [parquet]).fetchall()
    kept = {"US": 0, "CA": 0}
    dropped = 0
    with open(out, "w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=COLUMNS)
        writer.writeheader()
        for (rid, name, cat, sites, phones, mails, street, city, postcode,
             region, country) in rows:
            segment = registers.OVERTURE_SEGMENTS.get(cat)
            site = _first(sites, _website)
            mail = _first(mails, _mail)
            phone = _first(phones, lambda v: len(re.sub(r"\D", "", v)) >= 7)
            if not (name or "").strip() or not segment or not (site or mail or phone):
                dropped += 1
                continue
            writer.writerow({
                "country": country, "reg_id": rid, "name": name.strip()[:300],
                "nace": cat, "segment": segment, "zipcode": postcode,
                "city": (city or "").strip() or None, "region": _region(region),
                "street": (street or "").strip() or None,
                "email": mail.lower() if mail else None, "phone": phone,
                "website": registers.site_url(site) if site else None,
            })
            kept[country] = kept.get(country, 0) + 1
    return {"kept": kept, "dropped": dropped}


def main(argv: List[str]) -> None:
    if not argv:
        raise SystemExit(__doc__)
    out = argv[0]
    parquet = argv[argv.index("--from") + 1] if "--from" in argv else out + ".parquet"
    if "--from" not in argv:
        fetch(parquet)
    print(write(parquet, out))


if __name__ == "__main__":
    main(sys.argv[1:])
