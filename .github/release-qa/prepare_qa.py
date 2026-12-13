"""Prepare two independent copies of official R108 with synthetic state."""
from hashlib import file_digest, sha256
from pathlib import Path
import json
import subprocess
from zipfile import ZipFile

root = Path(__file__).resolve().parent


baseline = root / 'previous/Maa-PCR-v0.2.20-win-x64.zip'
with baseline.open('rb') as source:
    assert file_digest(source, 'sha256').hexdigest() == '4ef7d6ef6a23896e60463a8ee21c3cdd5e106fe5fc29950234aecd76ec0a126e'

fixtures = {
    'pcr-alpha-v1/appsettings.json': '{"NoAutoStart":"True","ReleaseFixture":"R109"}',
    '.runtime/daily-control/r109-acceptance-ledger.jsonl': '{"event":"synthetic-unsettled"}',
    'data/r109-acceptance-cache.txt': 'R109 synthetic cache',
}

for route in ('delta', 'full'):
    case = root / route
    case.mkdir()
    player = case / 'p'
    with ZipFile(baseline) as package:
        package.extractall(player)
    assert sha256((player / 'package-manifest.json').read_bytes()).hexdigest() == '8020f756e88739217e20441262a8eef2c9ebf589e7b9e10dd7aeaa82f137d37d'
    # Use the old installation's Python and dependencies to create its saved state.
    old_python = player / 'runtime/python/python.exe'
    created = subprocess.check_output([str(old_python), '-X', 'utf8', '-B',
        str(root / 'legacy_attempts.py'), str(player), '--create'], cwd=player, encoding='utf-8', timeout=60)
    private = [player / relative for relative in json.loads(created)]
    for name, text in fixtures.items():
        path = player / name
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open('x', encoding='utf-8') as stream:
            stream.write(text)
        private.append(path)
    hashes = {path.relative_to(player).as_posix(): sha256(path.read_bytes()).hexdigest() for path in private}
    assert len(hashes) == 6
    (case / 'private-before.json').write_text(json.dumps(hashes, indent=2), encoding='utf-8')
    print(json.dumps(dict(route=route, private_fixtures=len(hashes), legacy_ready_verified=True)))
