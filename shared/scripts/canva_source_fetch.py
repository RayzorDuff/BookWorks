#!/usr/bin/env python3
"""Fetch Canva design exports into BookWorksSources; never write acquired bytes into Git."""
import argparse
import base64
import hashlib
import json
import os
from pathlib import Path
import secrets
import sys
import time
import subprocess
import platform
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs
from urllib.parse import urlencode, quote, urlparse
from urllib.request import Request, urlopen
import yaml

sys.path.append(str(Path(__file__).resolve().parent))
from engine_context import canva_settings  # noqa: E402

API = "https://api.canva.com/rest/v1"
AUTHORIZE = "https://www.canva.com/api/oauth/authorize"
DEFAULT_SCOPES = "design:meta:read design:content:read design:content:write asset:read"

def request(url, token=None, payload=None, headers=None):
    h = dict(headers or {})
    if token:
        h["Authorization"] = "Bearer " + token
    if payload is not None and isinstance(payload, dict):
        payload = json.dumps(payload).encode()
        h["Content-Type"] = "application/json"
    with urlopen(Request(url, data=payload, headers=h, method="POST" if payload is not None else "GET"), timeout=60) as response:
        return response.read()

def api(path, token, payload=None):
    return json.loads(request(API + path, token, payload))

def read_yaml(path):
    return yaml.safe_load(Path(path).read_text()) or {}

def config_root(config):
    root = (config.get("asset_roots") or {}).get(canva_settings()["workspace"])
    if not root or not Path(root).is_absolute():
        raise ValueError(f"Configure an absolute asset_roots.{canva_settings()['workspace']} in .bookworks.local.yml")
    return Path(root).expanduser().resolve()

def safe_slug(slug):
    if not slug or any(c not in "abcdefghijklmnopqrstuvwxyz0123456789-" for c in slug) or slug.startswith("-"):
        raise ValueError("Invalid asset slug")
    return slug

def credential(name):
    """Prefer environment override, otherwise local YAML api_keys (never committed)."""
    config = read_yaml(".bookworks.local.yml")
    return os.environ.get(name) or (config.get("api_keys") or {}).get(name) or config.get("canva", {}).get(name)

def token_file():
    return Path(os.environ.get("CANVA_TOKEN_FILE", ".bookworks/canva-oauth.json"))

def save_token(data):
    path = token_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2) + "\n")
    os.chmod(path, 0o600)

def load_token():
    path = token_file()
    return json.loads(path.read_text()) if path.exists() else {}

def oauth_exchange(fields):
    cid = credential("CANVA_CLIENT_ID")
    secret = credential("CANVA_CLIENT_SECRET")
    if not cid or not secret:
        raise ValueError("CANVA_CLIENT_ID and CANVA_CLIENT_SECRET are required")
    authorization = base64.b64encode((cid + ":" + secret).encode()).decode()
    payload = urlencode(fields).encode()
    data = json.loads(request(API + "/oauth/token", payload=payload, headers={
        "Authorization": "Basic " + authorization,
        "Content-Type": "application/x-www-form-urlencoded",
    }))
    if "access_token" not in data:
        raise ValueError("Canva did not return an access token")
    data["expires_at"] = time.time() + data.get("expires_in", 14400) - 120
    save_token(data)
    return data

def access_token():
    if os.environ.get("CANVA_ACCESS_TOKEN"):
        return os.environ["CANVA_ACCESS_TOKEN"]
    saved = load_token()
    if saved.get("access_token") and saved.get("expires_at", 0) > time.time():
        return saved["access_token"]
    if saved.get("refresh_token"):
        return oauth_exchange({"grant_type": "refresh_token", "refresh_token": saved["refresh_token"]})["access_token"]
    raise ValueError("Run 'canva-auth-start' and 'canva-auth-finish', or set CANVA_ACCESS_TOKEN")

def auth_start():
    cid = credential("CANVA_CLIENT_ID")
    redirect = credential("CANVA_REDIRECT_URI")
    if not cid or not redirect:
        raise ValueError("Set CANVA_CLIENT_ID and CANVA_REDIRECT_URI registered in Canva developer portal")
    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    state = secrets.token_urlsafe(24)
    path = token_file().with_suffix(".pending.json")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"verifier": verifier, "state": state, "redirect_uri": redirect}))
    os.chmod(path, 0o600)
    scopes = credential("CANVA_SCOPES") or DEFAULT_SCOPES
    if isinstance(scopes, list):
        scopes = " ".join(scopes)
    auth_url = AUTHORIZE + "?" + urlencode({
        "response_type": "code", "client_id": cid, "redirect_uri": redirect,
        "scope": scopes, "code_challenge": challenge, "code_challenge_method": "S256", "state": state,
    })
    parsed = urlparse(redirect)
    if parsed.scheme != "http" or parsed.hostname not in ("127.0.0.1", "localhost") or not parsed.port:
        raise ValueError("Automatic callback requires a loopback http://127.0.0.1:PORT/callback redirect URI")
    class Callback(BaseHTTPRequestHandler):
        completed = False
        error = None
        def do_GET(self):
            if urlparse(self.path).path != parsed.path:
                self.send_error(404)
                return
            args = parse_qs(urlparse(self.path).query)
            try:
                if args.get("error"):
                    error = args["error"][0]
                    if error == "invalid_scope":
                        raise ValueError("Canva rejected the requested scopes: " + scopes + ". In the Canva Developer Portal, open this integration > Outside Canva > Configuration > Scopes; enable design:meta Read and design:content Read and save. Then rerun make canva-auth-start.")
                    raise ValueError("Canva declined authorization: " + error)
                auth_finish(redirect.split("?")[0] + "?" + urlparse(self.path).query)
                message = "Canva authentication successful. You may close this tab."
            except Exception as exc:
                Callback.error = str(exc)
                message = "Canva authentication failed. Check the BookWorks terminal."
            Callback.completed = True
            data = message.encode()
            self.send_response(200 if not Callback.error else 400)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
        def log_message(self, format, *args):
            pass
    server = HTTPServer((parsed.hostname, parsed.port), Callback)
    server.timeout = 2
    print("Canva developer portal must register this exact redirect URI: " + redirect, flush=True)
    print("Opening Canva authorization in browser...", flush=True)
    if platform.system() == "Darwin":
        subprocess.run(["open", auth_url], check=True)
    else:
        import webbrowser
        webbrowser.open(auth_url)
    deadline = time.monotonic() + 180
    try:
        while not Callback.completed and time.monotonic() < deadline:
            server.handle_request()
    finally:
        server.server_close()
    if Callback.error:
        raise ValueError(Callback.error)
    if not Callback.completed:
        raise TimeoutError("No Canva callback received within 180 seconds. Verify the redirect URL is registered in the Canva Developer Portal.")

def auth_finish(url):
    pending_path = token_file().with_suffix(".pending.json")
    pending = json.loads(pending_path.read_text())
    params = parse_qs(urlparse(url).query)
    if params.get("state", [None])[0] != pending["state"]:
        raise ValueError("OAuth state mismatch")
    code = params.get("code", [None])[0]
    if not code:
        raise ValueError("Authorization code absent from redirect URL")
    oauth_exchange({"grant_type": "authorization_code", "code": code,
                    "code_verifier": pending["verifier"], "redirect_uri": pending["redirect_uri"]})
    pending_path.unlink()
    print("Canva authorization saved locally (token file permissions 0600).")

def digest(data):
    return hashlib.sha256(data).hexdigest()

def extract_style_spec(pdf_data, expected_id):
    from io import BytesIO
    from pypdf import PdfReader
    from canva_style_spec import compile_spec
    pages = PdfReader(BytesIO(pdf_data)).pages
    if len(pages) > 100:
        raise ValueError('Canva design exceeds the 100-page style extraction safety limit')
    text = '\n'.join(page.extract_text(extraction_mode='layout') or '' for page in pages)
    # This is a strict machine-readable artifact, not visual inference from Canva layouts.
    start, end = 'BOOKWORKS_STYLE_SPEC_BEGIN', 'BOOKWORKS_STYLE_SPEC_END'
    if text.count(start) != 1 or text.count(end) != 1:
        raise ValueError('Canva design has no unique BOOKWORKS_STYLE_SPEC_BEGIN / BOOKWORKS_STYLE_SPEC_END YAML block. This looks like a visual style guide, not an exportable BookWorks style specification. Create a separate text-only Canva specification design and register its design ID with make canva-register-style.')
    block = text.split(start, 1)[1].split(end, 1)[0]
    import textwrap
    parsed = yaml.safe_load(textwrap.dedent(block))
    compiled, _ = compile_spec(parsed)
    if compiled['id'] != expected_id:
        raise ValueError('Design YAML id does not match style manifest id')
    return yaml.safe_dump(parsed, sort_keys=False, allow_unicode=True).encode()

def fetch(local, manifest, force=False):
    root = config_root(read_yaml(local))
    items = read_yaml(manifest).get("designs", [])
    token = access_token()
    for entry in items:
        slug = safe_slug(entry["id"])
        design_id = entry["design_id"]
        if not design_id.startswith("D"):
            raise ValueError("Invalid Canva design ID")
        dest = (root / "canva" / "styles" / slug if entry.get("kind") in ("style-spec", "theme-visual") else root / "canva" / slug).resolve()
        if not dest.is_relative_to(root):
            raise ValueError("Destination outside configured source workspace")
        meta_path = dest / "metadata.json"
        old = json.loads(meta_path.read_text()) if meta_path.exists() else {}
        design = api("/designs/" + quote(design_id, safe=""), token)["design"]
        modified = design.get("updated_at") or design.get("modified_at")
        is_style = entry.get("kind") == "style-spec"
        formats = entry.get("formats", ["pdf"] if is_style else ["pdf", "png"])
        if not formats or any(x not in ("pdf", "png") for x in formats):
            raise ValueError("Only pdf and png are supported")
        if (not force and old.get("modified_at") == modified and old.get("design_id") == design_id
                and (not is_style or ((dest / "style-spec.yml").is_file() and digest((dest / "style-spec.yml").read_bytes()) == old.get("sha256", {}).get("style-spec.yml")))
                and all((dest / (slug + "." + ext)).exists()
                        and digest((dest / (slug + "." + ext)).read_bytes()) == old.get("sha256", {}).get(ext)
                        for ext in formats)):
            print(slug + ": unchanged")
            continue
        pending = {}
        for fmt in formats:
            opts = {"type": fmt}
            if fmt == "pdf":
                opts["export_quality"] = "pro"
            elif entry.get("png_width"):
                opts["width"] = int(entry["png_width"])
            job = api("/exports", token, {"design_id": design_id, "format": opts})["job"]
            for _ in range(40):
                if job.get("status") != "in_progress":
                    break
                time.sleep(2)
                job = api("/exports/" + quote(job["id"], safe=""), token)["job"]
            if job.get("status") != "success":
                raise RuntimeError("Canva export failed: " + str(job.get("error") or job.get("status")))
            urls = job.get("urls", [])
            if len(urls) != 1:
                raise ValueError("Expected one cover page; Canva supplied " + str(len(urls)) + " files")
            url = urls[0]
            if urlparse(url).scheme != "https" or not (urlparse(url).hostname or "").endswith(".canva.com"):
                raise ValueError("Unexpected Canva export download domain")
            data = request(url)
            if fmt == "pdf" and not data.startswith(b"%PDF-"):
                raise ValueError("Export was not a PDF")
            if fmt == "png" and not data.startswith(bytes([137, 80, 78, 71, 13, 10, 26, 10])):
                raise ValueError("Export was not a PNG")
            pending[fmt] = data
        if is_style:
            try:
                pending["style-spec.yml"] = extract_style_spec(pending["pdf"], slug)
            except (ValueError, yaml.YAMLError) as exc:
                # Preserve the exported visual guide for inspection and
                # continue fetching independent resources; an existing local
                # or pinned specification can still be used by the build.
                print(f"WARNING: {slug}: PDF YAML extraction failed ({exc}); retaining style fallback", file=sys.stderr)
        dest.mkdir(parents=True, exist_ok=True)
        # Store prior current files in revisions before replacing current output.
        if meta_path.exists():
            previous = dest / "revisions" / str(old.get("fetched_at", "previous")).replace(":", "-")
            previous.mkdir(parents=True, exist_ok=True)
            for fmt in pending:
                current = dest / ("style-spec.yml" if fmt == "style-spec.yml" else slug + "." + fmt)
                if current.exists():
                    current.replace(previous / current.name)
            meta_path.replace(previous / "metadata.json")
        for fmt, data in pending.items():
            target = dest / ("style-spec.yml" if fmt == "style-spec.yml" else slug + "." + fmt)
            temp = dest / (target.name + ".tmp")
            temp.write_bytes(data)
            temp.replace(target)
        meta = {
            "provider": "canva", "source_uri": "bwasset://" + canva_settings()["workspace"] + "/canva/" + slug + "/",
            "design_id": design_id, "design_url": design.get("urls", {}).get("edit_url"),
            "modified_at": modified, "fetched_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "sha256": {fmt: digest(data) for fmt, data in pending.items()},
            "approval_status": "pending",
        }
        meta_path.write_text(json.dumps(meta, indent=2) + "\n")
        print(slug + ": downloaded " + ", ".join(formats) + " to " + str(dest))

def register_style(manifest, slug, design_id):
    slug = safe_slug(slug)
    if not design_id.startswith('D') or not design_id.isalnum():
        raise ValueError('Expected a Canva design ID such as DAHx...')
    path = Path(manifest)
    data = read_yaml(path)
    designs = data.setdefault('designs', [])
    matches = [item for item in designs if item.get('id') == slug]
    record = {'id': slug, 'design_id': design_id, 'kind': 'style-spec', 'formats': ['pdf']}
    if matches:
        matches[0].update(record)
    else:
        designs.append(record)
    path.write_text(yaml.safe_dump(data, sort_keys=False, allow_unicode=True), encoding='utf-8')
    print(f'Registered {slug} at {path}; review and commit this manifest')

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=["auth-start", "auth-finish", "fetch", "register-style"])
    parser.add_argument("--url", default="")
    parser.add_argument("--style-id", default="")
    parser.add_argument("--design-id", default="")
    parser.add_argument("--local", default=".bookworks.local.yml")
    parser.add_argument("--manifest", default=canva_settings()["designs"])
    parser.add_argument("--force", action="store_true")
    args = parser.parse_args()
    try:
        if args.command == "auth-start": auth_start()
        elif args.command == "auth-finish": auth_finish(args.url)
        elif args.command == "register-style": register_style(args.manifest, args.style_id, args.design_id)
        else:
            fetch(args.local, args.manifest, args.force)
            try:
                from canva_page_art_fetch import materialize as materialize_page_art
                changed,cached = materialize_page_art(Path(args.local),Path(canva_settings()["page_art"]))
                print(f"Page artwork: {changed} extracted, {cached} unchanged")
            except Exception as exc:
                print("WARNING: page artwork unavailable ("+str(exc)+"); retaining archived art",file=sys.stderr)
            from canva_chapter_fetch import fetch_chapter_assets
            for label, artwork_manifest in (
                ("Chapter", canva_settings()["chapter_art"]),
                ("Beverage", canva_settings()["beverage_art"]),
            ):
                try:
                    fetched, cached = fetch_chapter_assets(Path(args.local), Path(artwork_manifest))
                    print(f"{label} artwork: {fetched} refreshed, {cached} unchanged/cached")
                except Exception as exc:
                    print(f"WARNING: {label.lower()} artwork fetch unavailable ({exc}); retaining archive", file=sys.stderr)
    except Exception as exc:
        print("Canva connector: " + str(exc), file=sys.stderr)
        return 1
    return 0

if __name__ == "__main__":
    sys.exit(main())
