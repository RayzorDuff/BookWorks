#!/usr/bin/env python3
import argparse, hashlib, shutil
from pathlib import Path
import yaml

def sha(path):
    h=hashlib.sha256()
    with path.open('rb') as f:
        for chunk in iter(lambda:f.read(1024*1024), b''): h.update(chunk)
    return h.hexdigest()

def main():
    ap=argparse.ArgumentParser(description='Copy a reconciled source corpus into a checksum-verified external BookWorks archive.')
    ap.add_argument('--manifest',required=True); ap.add_argument('--source-root',required=True); ap.add_argument('--archive-root',required=True); ap.add_argument('--dry-run',action='store_true')
    a=ap.parse_args(); m=yaml.safe_load(Path(a.manifest).read_text()); sr=Path(a.source_root).expanduser(); ar=Path(a.archive_root).expanduser()
    copied=existing=0
    for e in m['entries']:
        expected=e['sha256']; candidates=[]
        for rel in e['observed_paths']:
            p=sr/rel
            if p.is_file() and sha(p)==expected: candidates.append(p)
        if not candidates: raise SystemExit(f"No verified source for {e['id']} ({expected})")
        dest=ar/e['archive_path']
        if dest.exists():
            if sha(dest)!=expected: raise SystemExit(f"Archive collision/checksum mismatch: {dest}")
            existing+=1; continue
        print(f"{'Would copy' if a.dry_run else 'Copy'} {candidates[0]} -> {dest}")
        if not a.dry_run:
            dest.parent.mkdir(parents=True,exist_ok=True); shutil.copy2(candidates[0],dest)
            if sha(dest)!=expected: raise SystemExit(f"Post-copy verification failed: {dest}")
        copied+=1
    print(f"Verified {len(m['entries'])} unique source(s); {'would copy' if a.dry_run else 'copied'} {copied}; already archived {existing}.")
if __name__=='__main__': main()
