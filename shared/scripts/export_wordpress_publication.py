#!/usr/bin/env python3
"""Export a validated BookWorks HTML profile as a WordPress draft payload.

Does not publish, modify WordPress, or copy media. Refuses unapproved assets.
"""
import argparse
import hashlib
import json
import re
import subprocess
from html.parser import HTMLParser
from pathlib import Path

import yaml


class BodyExtractor(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=False)
        self.inside = False
        self.depth = 0
        self.parts = []

    def handle_starttag(self, tag, attrs):
        if tag == "body":
            self.inside = True
            self.depth = 1
            return
        if not self.inside:
            return
        if tag in ("script", "iframe", "form", "style"):
            raise ValueError(f"Disallowed element in publication HTML: {tag}")
        for name, value in attrs:
            if name in ("src", "srcset") and value and not value.startswith(("https://", "data:")):
                raise ValueError(f"Local media needs WordPress asset synchronization: {value}")
        self.parts.append(self.get_starttag_text())

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)

    def handle_endtag(self, tag):
        if tag == "body":
            self.inside = False
        elif self.inside:
            self.parts.append(f"</{tag}>")

    def handle_data(self, data):
        if self.inside:
            self.parts.append(data)

    def handle_entityref(self, name):
        if self.inside:
            self.parts.append(f"&{name};")

    def handle_charref(self, name):
        if self.inside:
            self.parts.append(f"&#{name};")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("publication", type=Path)
    parser.add_argument("--profile", required=True)
    parser.add_argument("--slug", required=True)
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args()
    book = args.publication.resolve()
    config = yaml.safe_load((book / "book.yml").read_text(encoding="utf-8"))
    profile = (config.get("profiles") or {}).get(args.profile)
    if not profile:
        parser.error("Unknown profile")
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,180}", args.slug):
        parser.error("Invalid WordPress slug")
    if not profile.get("outputs", {}).get("html"):
        parser.error("HTML output disabled for profile")
    output = book / "output" / (profile.get("output_basename") + ".html")
    receipts = list((book / "output").glob("*-build-receipt.yml"))
    if len(receipts) != 1:
        parser.error("Expected exactly one BookWorks build receipt")
    receipt_path = receipts[0]
    if not output.is_file() or not receipt_path.is_file():
        parser.error("Build HTML and receipt first with make build-book")
    receipt = yaml.safe_load(receipt_path.read_text(encoding="utf-8"))
    artifacts = [a for a in receipt.get("artifacts", [])
                 if a.get("profile") == args.profile and a.get("filename") == output.name and a.get("format") == "html"]
    if len(artifacts) != 1:
        parser.error("Missing or ambiguous profile artifact in build receipt")
    raw = output.read_bytes()
    if hashlib.sha256(raw).hexdigest() != artifacts[0]["sha256"]:
        parser.error("HTML artifact checksum differs from build receipt")
    if not receipt.get("source_tree_clean"):
        parser.error("Build receipt indicates dirty source tree; rebuild from committed source")
    revision = receipt.get("source_revision", "")
    if not re.fullmatch(r"[a-f0-9]{40}", revision):
        parser.error("Invalid source revision in receipt")
    actual = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=book, text=True).strip()
    if actual != revision:
        parser.error("Current Git revision differs from build receipt; rebuild")
    extractor = BodyExtractor()
    extractor.feed(raw.decode("utf-8"))
    html = "".join(extractor.parts).strip()
    if not html:
        parser.error("No HTML body content found")
    payload = {
        "publication_id": config["slug"],
        "profile": args.profile,
        "source_commit": revision,
        "title": profile["title"],
        "slug": args.slug,
        "html": html,
    }
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"Exported draft payload: {args.out} ({args.profile}, {revision[:12]})")


if __name__ == "__main__":
    main()
