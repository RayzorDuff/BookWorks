#!/usr/bin/env python3
from __future__ import annotations
from pathlib import Path
import argparse
import sys
import re
from datetime import date, datetime
from typing import Any
import yaml

try:
    from engine_context import require_within
except ModuleNotFoundError:
    from shared.scripts.engine_context import require_within

try:
    import collection_extensions
    from engine_context import enter_collection
except ModuleNotFoundError:
    from shared.scripts import collection_extensions
    from shared.scripts.engine_context import enter_collection
try:
    from publication_profiles import resolve_profile
except ModuleNotFoundError:
    from shared.scripts.publication_profiles import resolve_profile

try:
    from asset_workspaces import asset_uri, load_asset_roots, resolve_asset_uri
except ModuleNotFoundError:
    from shared.scripts.asset_workspaces import asset_uri, load_asset_roots, resolve_asset_uri

sys.modules.setdefault('render_generated_content', sys.modules[__name__])

DEFAULT_GENERATED_CONTENT = {
    "parcels": {"catalog": "parcels", "title": "Parcel Inventory", "format": "table"},
    "wells": {"catalog": "wells", "title": "Well Catalog", "format": "table"},
    "headgates": {"catalog": "headgates", "title": "Headgate and Ditch Catalog", "format": "table"},
    "filings": {"catalog": "filings", "title": "Recorded Filing Catalog", "format": "table"},
    "structures": {"catalog": "structures", "title": "Farmstead Structure Catalog", "format": "table"},
    "agriculture": {"catalog": "agriculture", "title": "Agricultural Operations Catalog", "format": "table"},
    "related_properties": {"catalog": "related-properties", "title": "Related Property Catalog", "format": "table"},
    "property_relationships": {"catalog": "property-relationships", "title": "Property Relationship Catalog", "format": "table"},
    "chronology": {"catalog": "chronology", "title": "Chronology Catalog", "format": "table"},
    "glossary": {"catalog": "glossary", "title": "Glossary Catalog", "format": "table"},
}


def load_yaml(path: Path) -> Any:
    with path.open('r', encoding='utf-8') as f:
        return yaml.safe_load(f) or {}


def escape_md(value: Any) -> str:
    if value is None:
        return "—"
    text = str(value)
    if text.strip() == "":
        return "—"
    return text.replace("|", "\\|").replace("\n", " ")


def catalog_records(catalog_dir: Path) -> list[dict[str, Any]]:
    if not catalog_dir.exists():
        return []
    records: list[dict[str, Any]] = []
    for path in sorted(catalog_dir.glob('*.yml')):
        if path.name in {"index.yml"}:
            continue
        try:
            data = load_yaml(path)
        except Exception as exc:
            data = {
                "id": path.stem,
                "title": path.stem,
                "status": "error",
                "confidence": "unknown",
                "summary": f"Could not parse YAML: {exc}",
            }
        data["_path"] = str(path)
        records.append(data)
    return records


def filter_record_ids(records: list[dict[str, Any]], config: dict[str, Any]) -> list[dict[str, Any]]:
    """Apply explicit profile-safe catalog allow/deny lists and record-type filters."""
    include_ids = set(config.get('include_ids') or [])
    exclude_ids = set(config.get('exclude_ids') or [])
    record_types = set(config.get('record_types') or [])
    if record_types:
        records = [record for record in records if record.get('record_type') in record_types]
    if include_ids:
        records = [record for record in records if record.get('id') in include_ids]
    if exclude_ids:
        records = [record for record in records if record.get('id') not in exclude_ids]
    return records


def render_parcel_table(records: list[dict[str, Any]]) -> str:
    lines = [
        "| Parcel | Working role | Acres | Account type | Account | Buildings | Zoning |",
        "|---|---|---:|---|---|---:|---|",
    ]
    total = 0.0
    have_total = False
    for record in records:
        facts = record.get('facts') or {}
        acres = facts.get('acreage')
        if isinstance(acres, (int, float)):
            total += float(acres)
            have_total = True
        lines.append(
            "| {parcel} | {role} | {acres} | {account_type} | {account} | {buildings} | {zoning} |".format(
                parcel=escape_md(facts.get('parcel_number') or record.get('title') or record.get('id')),
                role=escape_md(facts.get('common_name') or facts.get('orientation_label') or facts.get('atlas_role')),
                acres=escape_md(acres),
                account_type=escape_md(facts.get('account_type')),
                account=escape_md(facts.get('weld_account_number')),
                buildings=escape_md(facts.get('buildings_count')),
                zoning=escape_md(facts.get('zoning')),
            )
        )
    if have_total:
        lines.append("")
        lines.append(f"**Total reported acreage in catalog:** {total:.3f} acres.")
    return "\n".join(lines)


def render_well_table(records: list[dict[str, Any]]) -> str:
    lines = [
        "| ID | Display name | Type/status | Permit / WDID | Use or source | County |",
        "|---|---|---|---|---|---|",
    ]
    for record in records:
        facts = record.get('facts') or {}
        identifier = facts.get('permit_number') or facts.get('wdid') or record.get('id')
        type_status = facts.get('catalog_type') or facts.get('structure_type') or facts.get('permit_status')
        permit_wdid = facts.get('permit_number') or facts.get('wdid')
        use_source = facts.get('use') or facts.get('water_source')
        lines.append(
            "| {id} | {name} | {type_status} | {permit_wdid} | {use_source} | {county} |".format(
                id=escape_md(identifier),
                name=escape_md(facts.get('display_name') or record.get('title')),
                type_status=escape_md(type_status),
                permit_wdid=escape_md(permit_wdid),
                use_source=escape_md(use_source),
                county=escape_md(facts.get('county')),
            )
        )
    return "\n".join(lines)


def render_headgate_table(records: list[dict[str, Any]]) -> str:
    lines = [
        "| ID | Display name | Structure type | Water source | County | Notes |",
        "|---|---|---|---|---|---|",
    ]
    for record in records:
        facts = record.get('facts') or {}
        lines.append(
            "| {id} | {name} | {structure_type} | {water_source} | {county} | {summary} |".format(
                id=escape_md(facts.get('wdid') or record.get('id')),
                name=escape_md(facts.get('display_name') or record.get('title')),
                structure_type=escape_md(facts.get('structure_type')),
                water_source=escape_md(facts.get('water_source')),
                county=escape_md(facts.get('county')),
                summary=escape_md(record.get('summary')),
            )
        )
    return "\n".join(lines)


def render_filing_table(records: list[dict[str, Any]]) -> str:
    lines = [
        "| Reception | Document type | Recording date | Resulting acres | Affected parcels | Summary |",
        "|---|---|---|---:|---|---|",
    ]
    for record in records:
        facts = record.get('facts') or {}
        resulting = facts.get('resulting_tract') or {}
        affected = facts.get('affected_parcels') or []
        lines.append(
            "| {reception} | {doc_type} | {recording_date} | {acres} | {affected} | {summary} |".format(
                reception=escape_md(facts.get('reception_number') or record.get('id')),
                doc_type=escape_md(facts.get('document_type')),
                recording_date=escape_md(facts.get('recording_date')),
                acres=escape_md(resulting.get('acreage') if isinstance(resulting, dict) else None),
                affected=escape_md(', '.join(map(str, affected)) if affected else ''),
                summary=escape_md(record.get('summary')),
            )
        )
    return "\n".join(lines)


def render_chronology_table(records: list[dict[str, Any]]) -> str:
    rows: list[dict[str, Any]] = []

    for record in records:
        record_title = record.get('title') or record.get('id')
        events = record.get('events') or []
        if isinstance(events, list):
            for event in events:
                if not isinstance(event, dict):
                    continue
                sources = event.get('sources') or []
                rows.append({
                    'date': event.get('date_observed') or event.get('date_inferred') or event.get('date'),
                    'event': event.get('title') or record_title,
                    'event_type': event.get('event_type') or event.get('category') or record.get('record_type'),
                    'summary': event.get('summary'),
                    'confidence': event.get('confidence') or record.get('confidence'),
                    'source': ', '.join(map(str, sources)) if isinstance(sources, list) else sources,
                })

        facts = record.get('facts') or {}
        observations = facts.get('extracted_observations') or []
        if isinstance(observations, list):
            for obs in observations:
                if not isinstance(obs, dict):
                    continue
                rows.append({
                    'date': obs.get('date_observed') or obs.get('date_inferred'),
                    'event': obs.get('id') or record_title,
                    'event_type': obs.get('category') or record.get('record_type'),
                    'summary': obs.get('statement'),
                    'confidence': obs.get('confidence') or record.get('confidence'),
                    'source': obs.get('source'),
                })

        if not events and not observations:
            rows.append({
                'date': facts.get('date'),
                'event': record_title,
                'event_type': facts.get('event_type') or record.get('record_type'),
                'summary': record.get('summary'),
                'confidence': record.get('confidence'),
                'source': '',
            })

    def sort_key(row: dict[str, Any]) -> str:
        return str(row.get('date') or '')

    lines = [
        "| Date | Event | Type | Confidence | Summary | Source |",
        "|---|---|---|---|---|---|",
    ]
    for row in sorted(rows, key=sort_key):
        lines.append(
            "| {date} | {event} | {event_type} | {confidence} | {summary} | {source} |".format(
                date=escape_md(row.get('date')),
                event=escape_md(row.get('event')),
                event_type=escape_md(row.get('event_type')),
                confidence=escape_md(row.get('confidence')),
                summary=escape_md(row.get('summary')),
                source=escape_md(row.get('source')),
            )
        )
    return "\n".join(lines)


def render_glossary_table(records: list[dict[str, Any]]) -> str:
    lines = [
        "| Term | Aliases | Definition |",
        "|---|---|---|",
    ]
    for record in records:
        facts = record.get('facts') or {}
        aliases = facts.get('aliases') or []
        lines.append(
            "| {term} | {aliases} | {definition} |".format(
                term=escape_md(facts.get('canonical_term') or record.get('title')),
                aliases=escape_md(', '.join(map(str, aliases)) if aliases else ''),
                definition=escape_md(record.get('summary')),
            )
        )
    return "\n".join(lines)


def _join_observations(record: dict[str, Any], limit: int = 3) -> str:
    facts = record.get('facts') or {}
    observations = facts.get('extracted_observations') or []
    if not isinstance(observations, list) or not observations:
        return ''
    statements = []
    for obs in observations[:limit]:
        if isinstance(obs, dict):
            stmt = obs.get('statement')
            if stmt:
                statements.append(str(stmt))
    return '; '.join(statements)


def render_structure_table(records: list[dict[str, Any]]) -> str:
    lines = [
        "| Structure | Type | Status | Key source-backed facts | Open questions |",
        "|---|---|---|---|---|",
    ]
    for record in records:
        facts = record.get('facts') or {}
        key_facts: list[str] = []
        for event in facts.get('known_events') or []:
            if isinstance(event, dict):
                label = event.get('event') or event.get('context')
                date = event.get('date_inferred') or event.get('date_observed')
                if label:
                    key_facts.append(f"{date}: {label}" if date else str(label))
        for event in facts.get('occupancy_events') or []:
            if isinstance(event, dict):
                occupant = event.get('occupant_description')
                context = event.get('context')
                date = event.get('date_observed')
                if occupant or context:
                    key_facts.append(f"{date}: {occupant or ''} — {context or ''}".strip())
        for contractor in facts.get('contractors') or []:
            if isinstance(contractor, dict):
                name = contractor.get('name')
                role = contractor.get('role')
                if name or role:
                    key_facts.append(f"Contractor: {name or '—'} ({role or 'role not specified'})")
        profile = facts.get('dwelling_profile') or {}
        if isinstance(profile, dict) and profile:
            parts = []
            if profile.get('style'):
                parts.append(str(profile.get('style')))
            if profile.get('year_built') is not None:
                parts.append(f"built {profile.get('year_built')}")
            area = profile.get('reported_living_area_sqft')
            area_basis = 'reported living area'
            if area is None and isinstance(profile.get('reported_area'), dict):
                area = profile.get('reported_area', {}).get('value_sqft')
                area_basis = profile.get('reported_area', {}).get('basis') or 'reported area'
            if area is not None:
                parts.append(f"{area} sq ft ({area_basis})")
            if profile.get('bedrooms') is not None:
                parts.append(f"{profile.get('bedrooms')} bedrooms")
            baths = profile.get('bathrooms')
            if isinstance(baths, dict):
                bath_parts = []
                for key, label in [('full','full'),('three_quarter','3/4'),('half','half')]:
                    value = baths.get(key)
                    if value not in (None, 0, 0.0):
                        bath_parts.append(f"{value} {label}")
                if bath_parts:
                    parts.append('baths: ' + ', '.join(bath_parts))
            if parts:
                key_facts.append('Dwelling profile: ' + '; '.join(parts))
        observations = _join_observations(record)
        if observations:
            key_facts.append("Extracted observations: " + observations)
        questions = record.get('open_questions') or []
        lines.append(
            "| {title} | {structure_type} | {status} | {facts} | {questions} |".format(
                title=escape_md(record.get('title')),
                structure_type=escape_md(facts.get('structure_type') or record.get('record_type')),
                status=escape_md(record.get('status')),
                facts=escape_md('; '.join(key_facts) if key_facts else record.get('summary')),
                questions=escape_md('; '.join(map(str, questions)) if questions else ''),
            )
        )
    return "\n".join(lines)


def render_agriculture_table(records: list[dict[str, Any]], show_sources: bool = True) -> str:
    lines = (
        [
            "| Record | Period | Operation type | Summary | Key facts | Sources |",
            "|---|---|---|---|---|---|",
        ]
        if show_sources
        else [
            "| Record | Summary | Key facts |",
            "|---|---|---|",
        ]
    )
    for record in records:
        facts = record.get('facts') or {}
        sources = record.get('sources') or []
        source_paths = []
        for source in sources:
            if isinstance(source, dict) and source.get('path'):
                source_paths.append(source.get('path'))
        key_parts: list[str] = []
        if facts.get('farm_acreage_context'):
            key_parts.append(f"Farm acreage context: {facts.get('farm_acreage_context')}")
        tasks = facts.get('recurring_tasks') or []
        if isinstance(tasks, list) and tasks:
            key_parts.append('Recurring tasks: ' + ', '.join(map(str, tasks[:6])) + ('…' if len(tasks) > 6 else ''))
        events = facts.get('events') or []
        if isinstance(events, list) and events:
            event_texts = []
            for event in events[:3]:
                if isinstance(event, dict) and event.get('event'):
                    date = event.get('date_observed') or event.get('date_inferred') or ''
                    event_texts.append((str(date) + ': ' if date else '') + str(event.get('event')))
            if event_texts:
                key_parts.append('Events: ' + '; '.join(event_texts))
        observations = _join_observations(record)
        if observations:
            key_parts.append('Extracted observations: ' + observations)
        row = {
            "title": escape_md(record.get('title')),
            "period": escape_md(facts.get('period') or facts.get('date') or facts.get('date_observed')),
            "operation_type": escape_md(facts.get('operation_type') or facts.get('activity_type') or record.get('record_type')),
            "summary": escape_md(record.get('summary')),
            "facts": escape_md('; '.join(key_parts)),
            "sources": escape_md('; '.join(source_paths)),
        }
        if show_sources:
            lines.append("| {title} | {period} | {operation_type} | {summary} | {facts} | {sources} |".format(**row))
        else:
            lines.append("| {title} | {summary} | {facts} |".format(**row))
    return "\n".join(lines)


def render_related_property_table(records: list[dict[str, Any]]) -> str:
    lines = [
        "| Property | Relationship to atlas | Parcel | Acres | Ownership window | Current status | Notes |",
        "|---|---|---|---:|---|---|---|",
    ]
    for record in records:
        facts = record.get('facts') or {}
        ownership = facts.get('ownership_window') or {}
        ownership_text = ''
        if isinstance(ownership, dict):
            ownership_text = f"{ownership.get('from', '')} to {ownership.get('to', '')}".strip()
        notes: list[str] = []
        if record.get('summary'):
            notes.append(str(record.get('summary')))
        for item in facts.get('condition_context') or []:
            if isinstance(item, dict) and item.get('note'):
                notes.append(str(item.get('note')))
        lines.append(
            "| {title} | {relationship} | {parcel} | {acres} | {ownership} | {status} | {notes} |".format(
                title=escape_md(record.get('title')),
                relationship=escape_md(facts.get('relationship_to_atlas')),
                parcel=escape_md(facts.get('parcel_number')),
                acres=escape_md(facts.get('acreage')),
                ownership=escape_md(ownership_text),
                status=escape_md(facts.get('current_status')),
                notes=escape_md('; '.join(notes)),
            )
        )
    return "\n".join(lines)


def render_property_relationship_table(records: list[dict[str, Any]]) -> str:
    lines = [
        "| Property | Relationship | Target type | Target | Effective period | Confidence | Source-backed summary |",
        "|---|---|---|---|---|---|---|",
    ]
    for record in records:
        facts = record.get('facts') or {}
        target = facts.get('target') or {}
        period = ''
        if facts.get('valid_from') or facts.get('valid_to'):
            period = f"{facts.get('valid_from') or '—'} to {facts.get('valid_to') or '—'}"
        lines.append(
            "| {source} | {relationship} | {target_type} | {target_id} | {period} | {confidence} | {summary} |".format(
                source=escape_md(facts.get('source_property_id')),
                relationship=escape_md(facts.get('relationship_type')),
                target_type=escape_md(target.get('type') if isinstance(target, dict) else None),
                target_id=escape_md(target.get('id') if isinstance(target, dict) else None),
                period=escape_md(period),
                confidence=escape_md(record.get('confidence')),
                summary=escape_md(record.get('summary')),
            )
        )
    return "\n".join(lines)
















def render_generic_table(records: list[dict[str, Any]], catalog_name: str) -> str:
    lines = [
        "| ID | Title | Status | Confidence | Summary |",
        "|---|---|---|---|---|",
    ]
    for record in records:
        lines.append(
            "| {id} | {title} | {status} | {confidence} | {summary} |".format(
                id=f"[{escape_md(record.get('id') or Path(record.get('_path', '')).stem)}]{{#{stable_anchor(record.get('id') or Path(record.get('_path', '')).stem)}}}",
                title=escape_md(record.get('title')),
                status=escape_md(record.get('status')),
                confidence=escape_md(record.get('confidence')),
                summary=escape_md(record.get('summary')),
            )
        )
    return "\n".join(lines)



def stable_anchor(value: Any) -> str:
    text = re.sub(r"[^a-zA-Z0-9_-]+", "-", str(value or "record").strip()).strip("-").lower()
    return text or "record"


def date_display(value: Any) -> str:
    if isinstance(value, dict):
        if value.get("display"):
            return str(value["display"])
        start, end = value.get("from"), value.get("to")
        if start or end:
            return f"{start or 'unknown'} to {end or 'present'}"
        return str(value.get("value") or value.get("approximate") or "unknown")
    return str(value) if value not in (None, "") else "unknown"


def citation_text(citation: dict[str, Any]) -> str:
    source = citation.get("source_document_id") or "source not identified"
    parts = []
    for key, label in (("page", "p."), ("paragraph", "para."), ("section", "sec."), ("provision", "provision"), ("timestamp", "time")):
        if citation.get(key) not in (None, ""):
            parts.append(f"{label} {citation[key]}")
    if citation.get("line_start") is not None:
        end = citation.get("line_end")
        parts.append(f"lines {citation['line_start']}-{end}" if end is not None else f"line {citation['line_start']}")
    return source + (" (" + ", ".join(parts) + ")" if parts else "")


AUTHORITY_LABELS = {
    "existing_express": "Existing express authority",
    "existing_contextual": "Existing contextual authority",
    "interpretation": "Interpretation — counsel review",
    "proposed_clarification": "Proposed clarification",
    "proposed_new_relief": "Proposed new relief",
    "mediation_only": "Mediation only — not proposed order language",
    "historical_superseded": "Historical or superseded",
    "verification_required": "Verification required",
}


def profile_visibility_key(profile_name: str | None) -> str | None:
    return profile_name.replace('-', '_') if profile_name else None


def operative_provision_visible(record: dict[str, Any], profile_name: str | None) -> bool:
    if profile_name is None:
        return True
    profiles = ((record.get('facts') or {}).get('visibility') or {}).get('profiles') or []
    return profile_visibility_key(profile_name) in profiles


def render_operative_provisions(records: list[dict[str, Any]], profile_name: str | None) -> str:
    visible = [record for record in records if operative_provision_visible(record, profile_name)]
    if not visible:
        return "No operative provisions are visible in this publication profile."

    lines: list[str] = []
    for record in sorted(visible, key=lambda item: str(item.get('id') or '')):
        facts = record.get('facts') or {}
        authority = facts.get('authority') or {}
        classification = str(authority.get('classification') or 'verification_required')
        label = AUTHORITY_LABELS.get(classification, classification.replace('_', ' ').title())
        css_class = f"legal-{classification.replace('_', '-')}"
        lines.extend([
            f"::: {{.legal-provision .{css_class}}}",
            f"**Authority status: {escape_md(label)}**",
            "",
            f"### {escape_md(record.get('title') or record.get('id'))}",
            "",
            str(facts.get('operative_language') or '').strip(),
        ])

        citations = authority.get('citations') or []
        if citations:
            lines.extend(["", "**Authority:** " + "; ".join(citation_text(c) for c in citations if isinstance(c, dict))])
        if authority.get('rationale'):
            lines.extend(["", "**Rationale:** " + str(authority['rationale'])])
        if authority.get('limitation'):
            lines.extend(["", "**Limitation:** " + str(authority['limitation'])])
        lines.extend([":::", ""])
    return "\n".join(lines).rstrip()


def source_render_policy(record: dict[str, Any]) -> str:
    privacy = record.get('privacy') or {}
    explicit = privacy.get('render_policy')
    if explicit:
        return str(explicit)
    if privacy.get('sensitivity') == 'restricted':
        return 'metadata_only'
    return 'normal'


def render_source_index(records: list[dict[str, Any]]) -> str:
    visible = [r for r in records if source_render_policy(r) not in {'derived_only', 'never_render'}]
    if not visible:
        return "No source records are eligible for reader-facing source-index rendering."
    lines = ["| Source | Type | Document date | Status | Archive path |", "|---|---|---|---|---|"]
    for r in sorted(visible, key=lambda x: (str((x.get('facts') or {}).get('document_date') or ''), str(x.get('id') or ''))):
        f=r.get('facts') or {}; src=r.get('source') or {}; asset=r.get('asset') or {}; rid=r.get('id')
        policy = source_render_policy(r)
        archive_path = '[withheld]' if policy == 'metadata_only' else (src.get('path') or asset.get('uri') or '')
        lines.append(f"| [{escape_md(r.get('title') or rid)}]{{#{stable_anchor(rid)}}} | {escape_md(f.get('document_type'))} | {escape_md(date_display(f.get('document_date')))} | {escape_md(r.get('status'))} | `{escape_md(archive_path)}` |")
    return "\n".join(lines)


def render_relationships(records: list[dict[str, Any]], lineage_only: bool=False) -> str:
    rows=[]
    lineage={"filed_in_response_to","resulted_in","incorporates","clarifies","modifies","supersedes","leaves_intact","conflicts_with","derived_from"}
    for r in records:
        rel=r.get('relationship') or {}; typ=rel.get('type')
        if lineage_only and typ not in lineage: continue
        src=rel.get('source') or {}; tgt=rel.get('target') or {}; support=rel.get('support') or {}
        cites='; '.join(citation_text(c) for c in support.get('citations') or [] if isinstance(c,dict))
        rows.append((str(rel.get('valid_from') or ''), r, rel, src, tgt, cites))
    rows.sort(key=lambda x:(x[0],str(x[1].get('id') or '')))
    lines=["| Source | Relationship | Target | Period | State | Basis | Citation |", "|---|---|---|---|---|---|---|"]
    for _,r,rel,src,tgt,cites in rows:
        period=date_display({'from':rel.get('valid_from'),'to':rel.get('valid_to')}) if rel.get('valid_from') or rel.get('valid_to') else 'unknown'
        basis='inferred' if rel.get('inferred') else 'explicit'
        lines.append(f"| [{escape_md(src.get('id'))}](#{stable_anchor(src.get('id'))}) | {escape_md(str(rel.get('type') or '').replace('_',' '))} | [{escape_md(tgt.get('id'))}](#{stable_anchor(tgt.get('id'))}) | {escape_md(period)} | {escape_md(rel.get('state'))} | {basis}; {escape_md(rel.get('review_status'))} | {escape_md(cites)} |")
    return "\n".join(lines)


def assertion_records(repo_root: Path, config: dict[str, Any]) -> list[dict[str, Any]]:
    base=require_within(repo_root / (config.get('path') or 'research/extracted'), repo_root)
    out=[]
    for path in sorted(base.rglob('*.yml')) if base.exists() else []:
        data=load_yaml(path)
        for fact in data.get('facts') or []:
            if isinstance(fact,dict):
                item=dict(fact); item['_source_document_id']=data.get('source_document_id'); item['_path']=str(path); out.append(item)
    return out


def render_assertion_summary(records: list[dict[str, Any]]) -> str:
    lines=["| Assertion | Type | State | Confidence | Citation |", "|---|---|---|---|---|"]
    for r in sorted(records,key=lambda x:(str(x.get('assertion_type') or ''),str(x.get('id') or ''))):
        cites='; '.join(citation_text(c) for c in r.get('citations') or [] if isinstance(c,dict))
        state=r.get('operative_status') or r.get('dispute_status') or 'unknown'
        lines.append(f"| [{escape_md(r.get('statement'))}]{{#{stable_anchor(r.get('id'))}}} | {escape_md(str(r.get('assertion_type') or '').replace('_',' '))} | {escape_md(state)} | {escape_md(r.get('confidence'))} | {escape_md(cites)} |")
    return "\n".join(lines)


def render_unresolved(records: list[dict[str, Any]]) -> str:
    lines=[]
    for r in records:
        questions=(r.get('relationship') or {}).get('unresolved_questions') or r.get('open_questions') or []
        for q in questions: lines.append(f"- **{escape_md(r.get('title') or r.get('id'))}:** {escape_md(q)}")
    return "\n".join(lines) if lines else "No unresolved questions are currently cataloged."






def render_private_markdown(config: dict[str, Any]) -> str:
    """Render Markdown from an explicitly configured external private workspace.

    This bridge keeps sensitive generated reports out of Git while allowing a
    private BookWorks publication profile to include them at build time.
    """
    workspace = config.get("workspace")
    relative_path = config.get("path")
    if not isinstance(workspace, str) or not isinstance(relative_path, str):
        raise ValueError("private_markdown renderer requires workspace and path")
    roots = load_asset_roots()
    uri = asset_uri(workspace, relative_path)
    resolved = resolve_asset_uri(uri, roots)
    if resolved is None:
        if config.get("required", True):
            raise ValueError(f"private_markdown workspace is not configured: {workspace}")
        return f"_Private generated content unavailable: workspace `{workspace}` is not configured._"
    if not resolved.is_file():
        if config.get("required", True):
            raise ValueError(f"private_markdown source not found: {uri}")
        return f"_Private generated content unavailable: `{uri}` has not been generated yet._"
    text = resolved.read_text(encoding="utf-8")
    lines = text.splitlines()
    if config.get("strip_top_heading", True) and lines and lines[0].startswith("# "):
        lines = lines[1:]
        while lines and not lines[0].strip():
            lines.pop(0)
    demote = int(config.get("demote_headings", 1))
    if demote:
        adjusted = []
        for line in lines:
            match = re.match(r"^(#{1,6})(\s+.*)$", line)
            if match:
                level = min(6, len(match.group(1)) + demote)
                line = "#" * level + match.group(2)
            adjusted.append(line)
        lines = adjusted
    return "\n".join(lines).rstrip()

def render_include(key: str, config: dict[str, Any], repo_root: Path, profile_name: str | None = None) -> str:
    catalog = config.get('catalog') or key
    title = config.get('title') or key.replace('-', ' ').replace('_', ' ').title()
    catalog_dir = require_within(repo_root / 'catalogs' / catalog, repo_root / 'catalogs')
    renderer = config.get('renderer') or config.get('format') or 'table'
    extension = collection_extensions.load(Path(repo_root).resolve())[0].get(renderer)
    if extension and not extension.get('records', True):
        lines = [f"### {title}", "", extension['render']([], config, repo_root)]
        return "\n".join(lines).rstrip() + "\n"
    if renderer == 'private_markdown':
        lines = [f"### {title}", "", render_private_markdown(config)]
        return "\n".join(lines).rstrip() + "\n"
    records = assertion_records(repo_root, config) if renderer in {'assertion_summary', 'issue_summary', 'current_state'} else catalog_records(catalog_dir)
    records = filter_record_ids(records, config)

    case_id = config.get('case_id')
    if case_id:
        records = [
            record for record in records
            if (record.get('facts') or {}).get('case_id') == case_id
        ]

    publication_id = config.get('publication_id')
    if publication_id and renderer not in {
        'assertion_summary',
        'issue_summary',
        'current_state',
        'operative_provisions',
    }:
        def belongs_to_publication(record: dict[str, Any]) -> bool:
            publication_ids = record.get('publication_ids')
            if not publication_ids:
                publication_ids = (record.get('facts') or {}).get('publication_ids')
            return publication_id in (publication_ids or [])
        records = [record for record in records if belongs_to_publication(record)]

    lines = [f"### {title}", ""]

    if not records:
        lines.append("No records are currently available for this section.")
        return "\n".join(lines).rstrip() + "\n"

    if renderer == 'source_index':
        lines.append(render_source_index(records))
    elif renderer == 'timeline':
        lines.append(render_chronology_table(records))
    elif extension:
        lines.append(extension['render'](records, config, repo_root))
    elif renderer == 'relationships':
        lines.append(render_relationships(records))
    elif renderer == 'lineage':
        lines.append(render_relationships(records, lineage_only=True))
    elif renderer in {'assertion_summary', 'issue_summary', 'current_state'}:
        filtered = records
        if renderer == 'current_state':
            filtered = [r for r in records if r.get('operative_status') in {'current','pending','disputed'}]
        lines.append(render_assertion_summary(filtered))
    elif renderer == 'unresolved_questions':
        lines.append(render_unresolved(records))
    elif renderer == 'operative_provisions':
        lines.append(render_operative_provisions(records, profile_name))
    elif renderer not in {'table', 'generic'}:
        raise ValueError(f"Unsupported generated-content renderer: {renderer}")
    elif catalog == 'parcels':
        lines.append(render_parcel_table(records))
    elif catalog == 'wells':
        lines.append(render_well_table(records))
    elif catalog == 'headgates':
        lines.append(render_headgate_table(records))
    elif catalog == 'filings':
        lines.append(render_filing_table(records))
    elif catalog == 'chronology':
        lines.append(render_chronology_table(records))
    elif catalog == 'glossary':
        lines.append(render_glossary_table(records))
    elif catalog == 'structures':
        lines.append(render_structure_table(records))
    elif catalog == 'agriculture':
        lines.append(render_agriculture_table(records, show_sources=config.get('show_sources', True)))
    elif catalog == 'related-properties':
        lines.append(render_related_property_table(records))
    elif catalog == 'property-relationships':
        lines.append(render_property_relationship_table(records))
    else:
        lines.append(render_generic_table(records, catalog))
    return "\n".join(lines).rstrip() + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description='Generate Markdown includes from BookWorks catalogs.')
    parser.add_argument('book_dir', help='Publication directory, e.g. publications/field-notes')
    parser.add_argument('--out-dir', required=True, help='Directory for generated Markdown include files')
    parser.add_argument('--profile', help='Named render profile from book.yml')
    args = parser.parse_args()

    repo_root, relative_book = enter_collection(args.book_dir)
    book_dir = Path(relative_book)
    book_yml = book_dir / 'book.yml'
    if not book_yml.exists():
        print(f'Missing book metadata: {book_yml}', file=sys.stderr)
        return 1

    book = load_yaml(book_yml)
    try:
        effective_book = resolve_profile(book, args.profile)
    except KeyError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    generated = effective_book.get('generated_content', DEFAULT_GENERATED_CONTENT) if args.profile else (effective_book.get('generated_content') or DEFAULT_GENERATED_CONTENT)
    if not isinstance(generated, dict):
        print(f'{book_yml}: generated_content must be a mapping', file=sys.stderr)
        return 1

    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    for key, config in generated.items():
        if config is None:
            config = {}
        if not isinstance(config, dict):
            print(f'{book_yml}: generated_content.{key} must be a mapping', file=sys.stderr)
            return 1
        target = out_dir / f'{key}.md'
        target.write_text(render_include(key, config, repo_root, effective_book.get('profile_name')), encoding='utf-8')
        print(f'Generated {target}')

    return 0


if __name__ == '__main__':
    raise SystemExit(main())
