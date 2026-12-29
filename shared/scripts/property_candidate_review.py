#!/usr/bin/env python3
from __future__ import annotations

import argparse
import csv
import html
from pathlib import Path
import re
from urllib.parse import quote_plus

import yaml


COUNTY_SOURCE_URLS = {
    "Weld": "https://apps.weld.gov/propertyportal/",
    "Pueblo": "https://puebloco-search.gsacorp.io/search",
    "Jefferson": "https://mapservices2.jeffco.us/arcgis/rest/services/jMap/Parcel/MapServer/0",
    "Boulder": "https://assessor.boco.solutions/ASR_PublicDataFiles/Owner_Address.csv",
    "Denver": "https://services1.arcgis.com/zdB7qR0BtYrg0Xpl/arcgis/rest/services/ODC_PROP_PARCELS_A/FeatureServer/245",
}

def publication_titles(root: Path = Path(".")) -> dict[str, str]:
    """Titles come from the selected collection's publications."""
    titles = {}
    for path in sorted(root.glob("publications/*/book.yml")):
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        titles[str(data.get("slug") or path.parent.name)] = str(data.get("title") or path.parent.name)
    return titles


PUBLICATION_TITLES = publication_titles()

ROUTING_LABELS = {
    "rental-property-atlas-review": "Colorado rental-property atlas review",
    "dryland-farm-atlas-location-review": "Eastern Colorado dryland-farm location/classification review",
    "separate-property-hold": "separate property / hold from current atlases",
    "existing-atlas-review": "existing atlas / duplicate-scope review",
    "scope-review": "scope review",
}

RESIDENTIAL_TERMS = {
    "residential", "single family", "single-family", "1 story", "2 story", "ranch",
    "condo", "townhome", "townhouse", "manufactured home", "duplex", "triplex", "fourplex",
}


def _norm(value: object) -> str:
    return re.sub(r"[^a-z0-9]+", "", str(value or "").casefold())


def _load_yaml(path: Path) -> dict:
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    return data if isinstance(data, dict) else {}


def _existing_atlas_map(relationship_dir: Path) -> dict[tuple[str, str], str]:
    result: dict[tuple[str, str], str] = {}
    if not relationship_dir.exists():
        return result
    for path in relationship_dir.glob("*.yml"):
        data = _load_yaml(path)
        facts = data.get("facts") or {}
        if facts.get("relationship_type") != "part_of_atlas":
            continue
        source_property_id = str(facts.get("source_property_id") or "")
        target = facts.get("target") or {}
        publication_id = target.get("id") if target.get("type") == "publication" else None
        if not publication_id or "-" not in source_property_id:
            continue
        county, parcel = source_property_id.split("-", 1)
        result[(_norm(county), _norm(parcel))] = str(publication_id)
    return result


def _aoi_locator_map(aoi_dir: Path) -> dict[tuple[str, str], tuple[float, float]]:
    result: dict[tuple[str, str], tuple[float, float]] = {}
    if not aoi_dir.exists():
        return result
    for path in aoi_dir.glob("*.yml"):
        data = _load_yaml(path)
        bounds = data.get("bounds")
        if not (isinstance(bounds, list) and len(bounds) == 4):
            continue
        match = re.match(r"aoi-([a-z0-9]+)-parcel-(.+)$", str(data.get("id") or ""), re.I)
        if not match:
            continue
        county = _norm(match.group(1))
        parcel = _norm(match.group(2))
        try:
            xmin, ymin, xmax, ymax = [float(v) for v in bounds]
        except (TypeError, ValueError):
            continue
        result[(county, parcel)] = ((ymin + ymax) / 2.0, (xmin + xmax) / 2.0)
    return result


def _maps_url(address: str | None, latlon: tuple[float, float] | None) -> str | None:
    if address:
        query = address
    elif latlon:
        query = f"{latlon[0]:.7f},{latlon[1]:.7f}"
    else:
        return None
    return f"https://www.google.com/maps/search/?api=1&query={quote_plus(query)}"


def _residential_signal(candidate: dict) -> bool:
    prop = candidate.get("property") or {}
    text = " ".join(
        str(prop.get(field) or "")
        for field in ("property_class", "property_use", "improvement_type")
    ).casefold()
    return any(term in text for term in RESIDENTIAL_TERMS)


def _review_lane(candidate: dict, existing_atlas: str | None) -> tuple[str, str]:
    review = candidate.get("review") or {}
    selected = review.get("selected_publications") if isinstance(review, dict) else None
    if review.get("state") == "selected-for-publication" and selected:
        titles = [PUBLICATION_TITLES.get(str(publication_id), str(publication_id)) for publication_id in selected]
        return (
            "selected for publication",
            "Selected by review for " + ", ".join(titles) + ".",
        )
    if existing_atlas:
        return (
            "existing atlas / duplicate-scope review",
            f"Already represented in {PUBLICATION_TITLES.get(existing_atlas, existing_atlas)}; decide whether the candidate review should exclude it or cross-reference it.",
        )

    routing = review.get("routing") if isinstance(review, dict) else None
    if isinstance(routing, dict) and routing.get("lane"):
        lane = str(routing.get("lane"))
        label = ROUTING_LABELS.get(lane, lane)
        rationale = str(routing.get("rationale") or "Review routing recorded without a rationale.")
        condition = routing.get("condition")
        if condition:
            rationale = f"{rationale} Condition: {condition}"
        if routing.get("provisional"):
            rationale = f"Provisional routing. {rationale}"
        return label, rationale

    county = str((candidate.get("jurisdiction") or {}).get("county") or "")
    if county in {"Pueblo", "Jefferson", "Boulder", "Denver"}:
        return (
            "Colorado rental-property atlas review",
            "This county is in the rental-atlas discovery scope; ownership alone does not establish rental use.",
        )
    if county == "Weld" and _residential_signal(candidate):
        return (
            "Colorado rental-property atlas review",
            "Current assessor characteristics appear residential; confirm rental use before selection.",
        )
    if county == "Weld":
        return (
            "Weld / Eastern Colorado classification review",
            "Weld is in both discovery scopes; determine whether this is residential/rental, agricultural, dryland, irrigated/mixed, or out of scope.",
        )
    return ("scope review", "No automatic atlas route is supported by the current candidate facts.")


def build_rows(candidate_dir: Path, relationship_dir: Path, aoi_dir: Path) -> list[dict[str, str]]:
    existing = _existing_atlas_map(relationship_dir)
    locators = _aoi_locator_map(aoi_dir)
    rows: list[dict[str, str]] = []
    for path in sorted(candidate_dir.glob("property-candidate-*.yml")):
        candidate = _load_yaml(path)
        jurisdiction = candidate.get("jurisdiction") or {}
        ids = candidate.get("identifiers") or {}
        prop = candidate.get("property") or {}
        ownership = candidate.get("ownership") or {}
        review = candidate.get("review") or {}
        county = str(jurisdiction.get("county") or "")
        parcel = str(ids.get("parcel_number") or "")
        account = str(ids.get("account_number") or "")
        address = str(prop.get("property_address") or "")
        atlas_id = existing.get((_norm(county), _norm(parcel))) if parcel else None
        latlon = locators.get((_norm(county), _norm(parcel))) if parcel else None
        maps = _maps_url(address or None, latlon)
        lane, rationale = _review_lane(candidate, atlas_id)
        char_bits = []
        for label, field in (
            ("use", "property_use"),
            ("class", "property_class"),
            ("improvement", "improvement_type"),
            ("acreage", "acreage"),
            ("year", "year_built"),
        ):
            value = prop.get(field)
            if value not in (None, ""):
                char_bits.append(f"{label}: {value}")
        locator_status = "address" if address else ("parcel geometry" if latlon else "needs location enrichment")
        rows.append(
            {
                "candidate_id": str(candidate.get("id") or path.stem),
                "county": county,
                "address": address,
                "locator_status": locator_status,
                "google_maps_url": maps or "",
                "county_source_url": COUNTY_SOURCE_URLS.get(county, ""),
                "parcel_number": parcel,
                "account_number": account,
                "owner_names": " / ".join(ownership.get("observed_names") or []),
                "characteristics": "; ".join(char_bits),
                "existing_atlas": PUBLICATION_TITLES.get(atlas_id or "", atlas_id or ""),
                "suggested_review_lane": lane,
                "routing_rationale": rationale,
                "review_state": str(review.get("state") or ""),
            }
        )
    return rows


def write_csv(rows: list[dict[str, str]], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fields = list(rows[0].keys()) if rows else [
        "candidate_id", "county", "address", "locator_status", "google_maps_url", "county_source_url",
        "parcel_number", "account_number", "owner_names", "characteristics", "existing_atlas",
        "suggested_review_lane", "routing_rationale", "review_state",
    ]
    with path.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)


def write_html(rows: list[dict[str, str]], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    def esc(v: object) -> str:
        return html.escape(str(v or ""))
    body_rows = []
    for row in rows:
        maps = f'<a href="{esc(row["google_maps_url"])}" target="_blank" rel="noopener">Map</a>' if row["google_maps_url"] else "—"
        source = f'<a href="{esc(row["county_source_url"])}" target="_blank" rel="noopener">County source</a>' if row["county_source_url"] else "—"
        address = esc(row["address"]) if row["address"] else f'<span class="muted">{esc(row["locator_status"])}</span>'
        body_rows.append(
            "<tr>"
            f"<td>{esc(row['county'])}</td>"
            f"<td>{address}</td>"
            f"<td>{maps}<br>{source}</td>"
            f"<td><code>{esc(row['parcel_number'])}</code><br><span class=\"muted\">{esc(row['account_number'])}</span></td>"
            f"<td>{esc(row['characteristics']) or '—'}</td>"
            f"<td>{esc(row['existing_atlas']) or '—'}</td>"
            f"<td><strong>{esc(row['suggested_review_lane'])}</strong><br><span class=\"muted\">{esc(row['routing_rationale'])}</span></td>"
            f"<td>{esc(row['review_state'])}</td>"
            "</tr>"
        )
    doc = f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><title>BookWorks Property Candidate Review</title>
<style>
body{{font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif;margin:24px;line-height:1.35;color:#222}}
table{{border-collapse:collapse;width:100%;font-size:14px}}th,td{{border:1px solid #ccc;padding:8px;vertical-align:top;text-align:left}}th{{background:#f4f4f4;position:sticky;top:0}}tr:nth-child(even){{background:#fafafa}}code{{white-space:nowrap}}.muted{{color:#666;font-size:12px}}.note{{max-width:1100px;background:#f5f7fa;padding:12px 16px;border-left:4px solid #777;margin-bottom:18px}}
</style></head><body>
<h1>Property Candidate Review</h1>
<div class="note">This review aid shows the current candidate and publication-selection state. Routing suggestions do not by themselves establish rental use, agricultural history, or other property classifications.</div>
<p><strong>{len(rows)}</strong> candidate properties.</p>
<table><thead><tr><th>County</th><th>Address / locator</th><th>Review links</th><th>Parcel / account</th><th>Assessor characteristics</th><th>Existing atlas</th><th>Suggested review lane</th><th>Status</th></tr></thead>
<tbody>{''.join(body_rows)}</tbody></table>
</body></html>"""
    path.write_text(doc, encoding="utf-8")


def main() -> int:
    parser = argparse.ArgumentParser(description="Generate a human-oriented property-candidate review inventory.")
    parser.add_argument("--candidate-dir", default="catalogs/property-candidates")
    parser.add_argument("--relationship-dir", default="catalogs/property-relationships")
    parser.add_argument("--aoi-dir", default="catalogs/areas-of-interest")
    parser.add_argument("--html-out", default="build/property-discovery/property-candidate-review.html")
    parser.add_argument("--csv-out", default="build/property-discovery/property-candidate-review.csv")
    args = parser.parse_args()
    rows = build_rows(Path(args.candidate_dir), Path(args.relationship_dir), Path(args.aoi_dir))
    write_html(rows, Path(args.html_out))
    write_csv(rows, Path(args.csv_out))
    print(f"Wrote {args.html_out}")
    print(f"Wrote {args.csv_out}")
    print(f"Review inventory contains {len(rows)} candidate(s).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
