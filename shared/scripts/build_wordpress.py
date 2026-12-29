#!/usr/bin/env python3
"""Build a WordPress landing-page payload from ordered BookWorks source chapters.

No WordPress writes. Source images are deliberately rejected until an approved
media manifest and deployment-host upload support are available.
"""
import argparse
import hashlib
import json
import re
import subprocess
from html.parser import HTMLParser
from html import escape
from pathlib import Path

import yaml

from chapter_art import chapter_layout
from engine_context import collection_root, load_manifest


class MediaAudit(HTMLParser):
    def __init__(self):
        super().__init__()
        self.media = []

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag in ("img", "video", "audio", "source", "iframe", "script", "form", "object", "embed", "svg"):
            self.media.append(tag)
        if any(k in ("src", "srcset", "poster", "background") or k.startswith("on") for k in attrs):
            self.media.append("embedded attribute")


def build_payload(book, profile_name, slug, *, approved=False):
    config = yaml.safe_load((book / "book.yml").read_text(encoding="utf-8"))
    profile = (config.get("profiles") or {}).get(profile_name)
    if not profile:
        raise ValueError(f"Unknown profile: {profile_name}")
    if any(str(chapter).startswith("chapters/public/") for chapter in profile.get("chapters", [])):
        if not approved:
            raise ValueError(f"Profile {profile_name} is pending editorial approval; WordPress export is disabled")
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,180}", slug):
        raise ValueError("Invalid WordPress slug")
    # Publication-specific layout is declared in book.yml, never keyed on a slug.
    root = collection_root(book)
    options = {**(load_manifest(root).get("wordpress") or {}), **(config.get("wordpress") or {})}
    release_profile = profile_name in (options.get("release_profiles") or [])
    paths = profile.get("chapters") or []
    if not paths:
        raise ValueError("Profile has no chapters")
    if release_profile:
        # A released profile must include its explicitly selected appendices.
        paths = [*paths, *(profile.get("appendices") or [])]
    sections = []
    is_public_edition = any(str(ch).startswith("chapters/public/") for ch in paths)
    article = is_public_edition and bool(options.get("public_article"))
    for chapter_index, rel in enumerate(paths, 1):
        chapter = (book / rel).resolve()
        if not chapter.is_relative_to(book.resolve()) or not chapter.is_file():
            raise ValueError(f"Invalid chapter path: {rel}")
        markdown = chapter.read_text(encoding="utf-8")
        # WordPress already renders the page title; do not repeat a matching
        # Markdown H1 inside the website page content. Keep source intact for
        # PDF/DOCX output and leave other publication profiles unchanged.
        if options.get("strip_title_heading") and chapter_index == 1:
            heading = re.match(r"\A\s*#\s+([^\n]+)\s*(?:\n|$)", markdown)
            if heading and heading.group(1).strip() == profile["title"].strip():
                markdown = markdown[heading.end():].lstrip("\n")
        # Source chapters often begin with a numbered book heading. For the
        # landing page, use section headings rather than book chapter headings.
        markdown = re.sub(r"^#\s+(?:Chapter\s+)?\d+[.\s:—-]+", "## ", markdown, count=1, flags=re.I | re.M)
        result = subprocess.run(
            ["pandoc", "--from=markdown", "--to=html5", "--wrap=none"],
            input=markdown, text=True, capture_output=True, check=True,
        )
        audit = MediaAudit()
        audit.feed(result.stdout)
        if audit.media:
            raise ValueError(f"Unsafe or unresolved media in WordPress export ({rel}): {audit.media}")
        chapter_html = result.stdout.strip().replace("<table>", '<table class="bookworks-budget-table">')
        qr = (options.get("qr_marker") or {}).get(profile_name)
        if qr:
            qr_marker = qr["source"]
            if chapter_html.count(qr_marker) != 1:
                raise ValueError("Profile must include exactly one approved QR marker")
            chapter_html = chapter_html.replace(qr_marker, "<p>" + qr["replacement"] + "</p>")
        if article:
            # The article itself has an H1; chapter titles are subordinate H2s.
            chapter_html = re.sub(r"<h1(\b[^>]*)>", r"<h2\1>", chapter_html, count=1)
            chapter_html = chapter_html.replace("</h1>", "</h2>", 1)
        media_marker = f"<!-- bookworks-media:chapter-{chapter_index:02d} -->"
        if article:
            # Match the DOCX/HTML chapter illustration positioning. The source
            # WordPress importer resolves the marker to an approved attachment;
            # this wrapper floats the image beside the chapter prose (or centers
            # it) rather than putting a full-width block above the paragraph.
            title_match = re.search(r"<h[12]\b[^>]*>(.*?)</h[12]>", chapter_html, flags=re.I | re.S)
            if not title_match:
                raise ValueError(f"Public chapter has no heading for art placement: {rel}")
            heading = re.sub(r"<[^>]+>", "", title_match.group(1)).strip()
            prose = re.sub(r"<[^>]+>", " ", chapter_html[title_match.end():])
            side, width_in = chapter_layout(heading, min(len(prose.split()), 180))
            width_px = round(width_in * 96)
            if side == "center":
                style = f"width:100%; max-width:{width_px}px; margin:0 auto 1rem; clear:both;"
            elif side == "left":
                style = f"float:left; width:43%; max-width:{width_px}px; margin:0 1.1rem 1rem 0;"
            else:
                style = f"float:right; width:43%; max-width:{width_px}px; margin:0 0 1rem 1.1rem;"
            art = (f'<div class="bookworks-chapter-art bw-art-{side}" style="{style}">'
                   f'{media_marker}</div>')
            chapter_html = chapter_html[:title_match.end()] + "\n" + art + "\n" + chapter_html[title_match.end():]
        elif is_public_edition:
            chapter_html = media_marker + "\n" + chapter_html
        if article:
            chapter_html += '<div style="clear:both"></div>'
        sections.append(f'<section class="bookworks-section">\n{chapter_html}\n</section>')
    hero = ('<header class="bookworks-hero"><p class="bookworks-eyebrow">' + escape(options.get("eyebrow", config.get("title", ""))) + '</p>'
            + '<p class="bookworks-subtitle">' + escape(profile.get("subtitle", "")) + '</p></header>')
    if release_profile:
        version = str(profile.get("version", "")).strip()
        published = str(profile.get("publication_date", "")).strip()
        if not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version) or not re.fullmatch(r"20[0-9]{2}-[0-9]{2}-[0-9]{2}", published):
            raise ValueError("A released profile requires a valid version and publication date")
        from datetime import date
        publish_day = date.fromisoformat(published)
        formatted = f"{publish_day.strftime('%B')} {publish_day.day}, {publish_day.year}"
        hero += '<p class="bookworks-release-meta">Version ' + escape(version) + ' · ' + escape(formatted) + '</p>'
        if any("bwasset://" in section for section in sections):
            raise ValueError("Internal bwasset URI leaked into released WordPress content")
    if options.get("hero") is False:
        hero = ""  # Avoid duplicate site branding and subtitles on WordPress pages.
    if article:
        # The site importer hides the auto-generated WordPress page title for public
        # editions and removes the book-style hero; supply an article heading.
        page_title = profile["title"].split(" — ", 1)[-1]
        hero = '<h1 class="bookworks-public-title">' + escape(page_title) + '</h1>'
    container_class = 'bookworks-public-edition' if is_public_edition else 'bookworks-landing'
    # Book covers belong in PDF/DOCX/standalone HTML, not as a full page image
    # at the top of a WordPress article. The five chapter images remain.
    html = '<div class="' + container_class + '">\n' + hero + '\n' + '\n'.join(sections) + '\n</div>'
    revision = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=book, text=True).strip()
    status = subprocess.check_output(["git", "status", "--porcelain", "--untracked-files=no"], cwd=book, text=True).strip()
    if status:
        raise ValueError("Source tree has uncommitted tracked changes")
    if not re.fullmatch(r"[a-f0-9]{40}", revision):
        raise ValueError("Invalid source commit")
    return {
        "schema_version": 1,
        "publication_id": config["slug"],
        "profile": profile_name,
        "source_commit": revision,
        "title": profile["title"],
        "slug": slug,
        "html": html,
        "html_sha256": hashlib.sha256(html.encode("utf-8")).hexdigest(),
        "layout": "public-edition" if is_public_edition else "fundraising-landing",
        "media": [],
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("publication", type=Path)
    parser.add_argument("--profile", required=True)
    parser.add_argument("--slug", required=True)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    try:
        payload = build_payload(args.publication.resolve(), args.profile, args.slug)
    except (ValueError, subprocess.CalledProcessError, OSError) as exc:
        parser.error(str(exc))
    out = args.out or args.publication / "output" / f"{args.profile}-wordpress.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"Built WordPress payload: {out} ({payload['source_commit'][:12]})")


if __name__ == "__main__":
    main()
