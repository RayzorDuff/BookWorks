#!/usr/bin/env python3
from pathlib import Path
import sys, yaml
try:
    import collection_extensions
    from engine_context import enter_collection
except ModuleNotFoundError:
    from shared.scripts import collection_extensions
    from shared.scripts.engine_context import enter_collection
root, _ = enter_collection()
EXTENSIONS = collection_extensions.load(root)[0]
ALLOWED={'table','generic','source_index','timeline','relationships','lineage','assertion_summary','issue_summary','current_state','unresolved_questions','operative_provisions','private_markdown'}
errors=[]
def validate_generated(path, generated, location):
    if not isinstance(generated,dict):
        errors.append(f'{path}: {location} must be a mapping'); return
    for key,cfg in generated.items():
        if cfg is None: cfg={}
        if not isinstance(cfg,dict): errors.append(f'{path}: {location}.{key} must be a mapping'); continue
        renderer=cfg.get('renderer') or cfg.get('format') or 'table'
        if renderer not in ALLOWED and renderer not in EXTENSIONS: errors.append(f'{path}: {location}.{key} uses unsupported renderer {renderer!r}')
        if renderer in {'source_index','relationships','lineage','timeline','unresolved_questions','operative_provisions'} and not cfg.get('catalog'):
            errors.append(f'{path}: {location}.{key} renderer {renderer!r} requires catalog')
        for field in EXTENSIONS.get(renderer, {}).get('requires', ()):
            if not cfg.get(field):
                errors.append(f'{path}: {location}.{key} renderer {renderer!r} requires {field}')
        if renderer == 'private_markdown':
            if not cfg.get('workspace') or not cfg.get('path'):
                errors.append(f'{path}: {location}.{key} renderer {renderer!r} requires workspace and path')
        for filter_name in ('include_ids', 'exclude_ids', 'record_types'):
            values = cfg.get(filter_name)
            if values is not None and (not isinstance(values, list) or not all(isinstance(value, str) for value in values)):
                errors.append(f'{path}: {location}.{key}.{filter_name} must be a list of strings')

for path in sorted(Path('publications').glob('*/book.yml')):
    data=yaml.safe_load(path.read_text()) or {}
    validate_generated(path, data.get('generated_content') or {}, 'generated_content')
    for profile_name, profile in (data.get('profiles') or {}).items():
        if isinstance(profile, dict) and 'generated_content' in profile:
            validate_generated(path, profile.get('generated_content') or {}, f'profiles.{profile_name}.generated_content')
if errors:
    print('Generated content configuration errors:')
    for e in errors: print('  - '+e)
    sys.exit(1)
print('Validated generated content configuration.')
