from hashlib import sha256
import json
from pathlib import Path
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
import sync_role_catalog as sync  # noqa: E402


def catalog(*rows):
    return {'schemaVersion': 1, 'characters': list(rows)}


NAME_FIX = {
    'path': sync.CATALOG, 'field': 'characters[id=1357].officialName',
    'before': '', 'after': '日和莉（沙漠）',
}
PIN = {
    'repository': 'test/upstream', 'commit': 'a' * 40, 'sha256': '1' * 64,
    'path': 'android/assets/characters.landosolroster.json',
}


def save(root, relative, value):
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    data = sync.json_bytes(value, b'')
    path.write_bytes(data)
    return {'local': relative, 'local_sha256': sha256(data).hexdigest()}


def test_committed_character_pack_matches_source_inventory():
    assert sync.sync(ROOT)


def test_pinned_catalog_sync_preserves_approved_data_and_icon_inventory(tmp_path):
    current = catalog({'id': '1357', 'officialName': NAME_FIX['after'], 'attribute': 'FIRE'})
    catalog_entry = {**save(tmp_path, sync.CATALOG, current), 'upstream': PIN}
    provenance_entry = save(tmp_path, sync.PROVENANCE, {
        'source_documents': {PIN['path'].replace('/', '\\'): PIN['sha256']},
    })
    icons = sync.PACK + '/icons.json'
    icon_entry = save(tmp_path, icons, {'characterIcons': [{'ownerId': '1357'}]})
    save(tmp_path, sync.MANIFEST, {'asset_packages': [{
        'local_root': sync.PACK, 'file_count': 3, 'local_edits': [
            NAME_FIX, {'path': sync.CATALOG, 'field': 'characters[].attribute'},
        ],
        'files': [catalog_entry, provenance_entry, icon_entry],
        'provenance': {'sha256': provenance_entry['local_sha256']},
    }]})
    upstream = tmp_path / 'upstream.json'
    incoming = catalog({'id': '1999', 'officialName': '新增'},
                       {'id': '1357', 'officialName': '', 'name': '上游新名称'})
    upstream.write_bytes(sync.json_bytes(incoming, b''))
    source = {'repository': 'test/upstream', 'commit': 'b' * 40,
              'expected_sha256': sha256(upstream.read_bytes()).hexdigest()}

    with pytest.raises(ValueError, match='upstream catalog SHA-256 mismatch'):
        sync.sync(tmp_path, upstream, write=True)
    inventory = sync.sync(tmp_path, upstream, write=True, **source)
    output = json.loads((tmp_path / sync.CATALOG).read_bytes())
    assert output == catalog({'id': '1999', 'officialName': '新增', 'attribute': None},
        {'id': '1357', 'officialName': NAME_FIX['after'], 'name': '上游新名称', 'attribute': 'FIRE'})
    package = json.loads((tmp_path / sync.MANIFEST).read_bytes())['asset_packages'][0]
    expected_hash = source['expected_sha256']
    assert package['files'][0]['upstream']['commit'] == source['commit']
    assert package['files'][0]['upstream']['sha256'] == expected_hash
    assert package['files'][2] == icon_entry
    assert sync.sync(tmp_path) == sync.sync(tmp_path, upstream, **source) == inventory

    # A direct replacement must not become the next baseline for local attributes.
    (tmp_path / sync.CATALOG).write_bytes(upstream.read_bytes())
    with pytest.raises(ValueError, match='local catalog SHA-256 mismatch'):
        sync.sync(tmp_path, upstream, write=True, **source)


@pytest.mark.parametrize(('incoming', 'error'), [
    ([], 'review upstream character removals'),
    ([{'id': '1357', 'attribute': 'DARK'}], 'conflicting character attribute'),
    ([{'id': '1357', 'officialName': '不同官方名'}], 'upstream changed a corrected official name'),
    ([{'id': '1357'}, {'id': '1357'}], 'duplicate character ID'),
])
def test_catalog_sync_refuses_unreviewed_identity_changes(incoming, error):
    prior = catalog({'id': '1357', 'officialName': NAME_FIX['after'], 'attribute': 'FIRE'})
    with pytest.raises(ValueError, match=error):
        sync.merge_catalog(prior, catalog(*incoming), [NAME_FIX])
