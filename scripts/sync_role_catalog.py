"""Sync the character catalog from a pinned upstream file, or check the local pack."""

import argparse
from hashlib import sha256
import json
from pathlib import Path
import re
from tempfile import NamedTemporaryFile

ROOT = Path(__file__).resolve().parents[1]
PACK = 'assets/labyrinth/character-pack'
CATALOG = PACK + '/characters.landosolroster.json'
PROVENANCE = PACK + '/PROVENANCE.json'
MANIFEST = 'docs/LABYRINTH_SOURCES.json'
ATTRIBUTES = ('FIRE', 'WATER', 'WIND', 'LIGHT', 'DARK')


def catalog_rows(catalog):
    if (not isinstance(catalog, dict) or catalog.get('schemaVersion') != 1
            or not isinstance(catalog.get('characters'), list)):
        raise ValueError('unsupported character catalog schema')
    rows = {}
    for row in catalog['characters']:
        if not isinstance(row, dict):
            raise ValueError('invalid character catalog row')
        identity = row.get('id')
        if not isinstance(identity, str) or not re.fullmatch(r'[0-9]{4}', identity) or identity in rows:
            raise ValueError(f'invalid or duplicate character ID: {identity!r}')
        if row.get('attribute') not in (*ATTRIBUTES, None):
            raise ValueError(f'invalid character attribute: {identity}')
        rows[identity] = row
    return rows


def merge_catalog(previous, upstream, local_edits):
    old_rows = catalog_rows(previous)
    rows = {identity: dict(row) for identity, row in catalog_rows(upstream).items()}
    if missing := old_rows.keys() - rows.keys():
        raise ValueError('review upstream character removals first: ' + ', '.join(sorted(missing)))
    for identity, row in rows.items():
        old_attribute = old_rows.get(identity, {}).get('attribute')
        if old_attribute is not None and row.get('attribute') not in (None, old_attribute):
            raise ValueError(f'conflicting character attribute: {identity}')
        row['attribute'] = old_attribute if old_attribute is not None else row.get('attribute')
    for edit in local_edits:
        if edit['path'] != CATALOG or edit['field'] == 'characters[].attribute':
            continue
        match = re.fullmatch(r'characters\[id=([0-9]{4})\]\.officialName', edit['field'])
        if not match:
            raise ValueError(f'unsupported catalog correction: {edit["field"]}')
        row = rows[match[1]]
        if row.get('officialName') not in (edit['before'], edit['after']):
            raise ValueError(f'upstream changed a corrected official name: {match[1]}')
        row['officialName'] = edit['after']
    return {**upstream, 'characters': list(rows.values())}


def json_bytes(value, original):
    result = json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + '\n'
    return (result.replace('\n', '\r\n') if b'\r\n' in original else result).encode('utf-8')


def write_files(root, previous, pending):
    staged = {}
    try:
        for relative, data in pending.items():
            path = root / relative
            with NamedTemporaryFile(dir=path.parent, prefix=path.name + '.', suffix='.tmp', delete=False) as stream:
                staged[path] = Path(stream.name)
                stream.write(data)
        if any((root / relative).read_bytes() != data for relative, data in previous.items()):
            raise ValueError('character pack changed during sync')
        for path, temporary in staged.items():
            temporary.replace(path)
    finally:
        for temporary in staged.values():
            temporary.unlink(missing_ok=True)


def sync(root, upstream=None, *, repository=None, commit=None, expected_sha256=None, write=False):
    root = Path(root)
    previous = {name: (root / name).read_bytes() for name in (CATALOG, PROVENANCE, MANIFEST)}
    catalog, provenance, manifest = (json.loads(previous[name]) for name in previous)
    package, = (entry for entry in manifest['asset_packages'] if entry['local_root'] == PACK)
    files = {entry['local']: entry for entry in package['files']}
    if sha256(previous[CATALOG]).hexdigest() != files[CATALOG]['local_sha256']:
        raise ValueError('local catalog SHA-256 mismatch: restore the last reviewed catalog before syncing')
    source = files[CATALOG]['upstream']
    if any(value is not None for value in (repository, commit, expected_sha256)):
        if upstream is None or None in (repository, commit, expected_sha256):
            raise ValueError('a new source requires the upstream file, repository, commit and SHA-256')
    else:
        repository, commit, expected_sha256 = source['repository'], source['commit'], source['sha256']
    if (not re.fullmatch(r'[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+', repository)
            or not re.fullmatch(r'[a-f0-9]{40}', commit)
            or not re.fullmatch(r'[a-f0-9]{64}', expected_sha256)):
        raise ValueError('invalid upstream repository, full commit or SHA-256')
    if upstream is None:
        if write:
            raise ValueError('sync writes require a pinned upstream file')
        incoming = catalog
    else:
        data = Path(upstream).read_bytes()
        if sha256(data).hexdigest() != expected_sha256:
            raise ValueError('upstream catalog SHA-256 mismatch')
        incoming = json.loads(data)
    catalog = merge_catalog(catalog, incoming, package['local_edits'])

    source.update(repository=repository, commit=commit, sha256=expected_sha256)
    provenance['source_documents'][source['path'].replace('/', '\\')] = expected_sha256
    outputs = {
        CATALOG: json_bytes(catalog, previous[CATALOG]),
        PROVENANCE: json_bytes(provenance, previous[PROVENANCE]),
    }
    package['provenance']['sha256'] = sha256(outputs[PROVENANCE]).hexdigest()
    if len(files) != package['file_count'] or len(files) != len(package['files']):
        raise ValueError('character pack inventory count mismatch')
    for name, entry in files.items():
        if not name.startswith(PACK + '/') or '..' in Path(name).parts:
            raise ValueError(f'invalid character pack inventory path: {name}')
        if name in outputs:
            entry['local_sha256'] = sha256(outputs[name]).hexdigest()
        elif sha256((root / name).read_bytes()).hexdigest() != entry['local_sha256']:
            raise ValueError(f'character pack file SHA-256 mismatch: {name}')
    inventory = ''.join(f'{name}\t{files[name]["local_sha256"]}\n' for name in sorted(files))
    package['inventory_sha256'] = sha256(inventory.encode('utf-8')).hexdigest()
    outputs[MANIFEST] = json_bytes(manifest, previous[MANIFEST])
    pending = {name: content for name, content in outputs.items() if previous[name] != content}
    if pending and not write:
        raise ValueError('character pack sources are out of date: ' + ', '.join(pending))
    if pending:
        write_files(root, previous, pending)
    return package['inventory_sha256']


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument('--root', type=Path, default=ROOT)
    parser.add_argument('--upstream', type=Path)
    parser.add_argument('--upstream-repository')
    parser.add_argument('--upstream-commit')
    parser.add_argument('--upstream-sha256')
    parser.add_argument('--write', action='store_true', help='publish checked catalog and inventory changes')
    args = parser.parse_args(argv)
    try:
        print(sync(args.root, args.upstream, repository=args.upstream_repository,
                   commit=args.upstream_commit, expected_sha256=args.upstream_sha256, write=args.write))
    except (KeyError, OSError, TypeError, ValueError) as exc:
        parser.exit(1, f'{exc}\n')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
