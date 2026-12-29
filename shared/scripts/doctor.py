#!/usr/bin/env python3
from __future__ import annotations
import shutil, subprocess, sys
from importlib.metadata import version as package_version
from pathlib import Path

try:
    from engine_context import ENGINE_ROOT, engine_version, enter_collection
except ModuleNotFoundError:
    from shared.scripts.engine_context import ENGINE_ROOT, engine_version, enter_collection

collection, _ = enter_collection()

print('BookWorks environment check')
print('---------------------------')
print(f'Python executable: {sys.executable}')
print(f'Python version:    {sys.version.split()[0]}')
print(f'Engine root:       {ENGINE_ROOT} (v{engine_version()})')
print(f'Collection root:   {collection}')

for mod in ['yaml', 'jsonschema']:
    try:
        m = __import__(mod)
        version = package_version({'yaml': 'PyYAML'}.get(mod, mod))
        print(f'{mod:16} OK {version}')
    except Exception as exc:
        print(f'{mod:16} MISSING: {exc}')

pandoc = shutil.which('pandoc')
print(f"pandoc:          {'OK ' + pandoc if pandoc else 'not found'}")
if pandoc:
    try:
        version = subprocess.check_output([pandoc, '--version'], text=True).splitlines()[0]
        print(f'pandoc version:  {version}')
    except Exception as exc:
        print(f'pandoc version:  unable to read ({exc})')
else:
    print('Install pandoc for DOCX/HTML/PDF builds: brew install pandoc')
    print('For PDF output, also install a TeX engine or use HTML/DOCX only at first.')

