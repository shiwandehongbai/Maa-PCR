"""Prepare two independent copies of official R109 with synthetic state."""
from hashlib import file_digest, sha256
from pathlib import Path
import json
import subprocess
from zipfile import ZipFile

root = Path(__file__).resolve().parent


baseline = root / 'previous/Maa-PCR-v0.2.21-win-x64.zip'
with baseline.open('rb') as source:
    assert file_digest(source, 'sha256').hexdigest() == '55bda87970c9f04eb8d3b97c596faab949f2658640b04848e0edbcc75b4a46a2'

fixtures = {
    'pcr-alpha-v1/appsettings.json': '{"NoAutoStart":"True","ReleaseFixture":"R110"}',
    '.runtime/daily-control/r110-acceptance-ledger.jsonl': '{"event":"synthetic-unsettled"}',
    'data/r110-acceptance-cache.txt': 'R110 synthetic cache',
}

for route in ('delta', 'full'):
    case = root / route
    case.mkdir()
    player = case / 'p'
    with ZipFile(baseline) as package:
        package.extractall(player)
    assert sha256((player / 'package-manifest.json').read_bytes()).hexdigest() == '4c1d43f9a62478f7fafb5e69f0b3b2f36b04631a4bdcc213a75a9751aaca0a1e'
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
