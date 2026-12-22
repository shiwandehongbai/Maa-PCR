"""Prepare two independent copies of official v0.3.2 with synthetic state."""
from hashlib import file_digest, sha256
from pathlib import Path
import json
import subprocess
from zipfile import ZipFile

root = Path(__file__).resolve().parent


baseline = root / 'previous/Maa-PCR-v0.3.2-win-x64.zip'
with baseline.open('rb') as source:
    assert file_digest(source, 'sha256').hexdigest() == 'c6129f9acc4f136b06fab6576b806ad084a12ac4934f1fce5a84e1c28abf99d9'

fixtures = {
    'pcr-alpha-v1/appsettings.json': '{"NoAutoStart":"True","ReleaseFixture":"v0.3.3"}',
    '.runtime/daily-control/v033-acceptance-ledger.jsonl': '{"event":"synthetic-unsettled"}',
    'data/v033-acceptance-cache.txt': 'v0.3.3 synthetic cache',
}

for route in ('delta', 'full'):
    case = root / route
    case.mkdir()
    player = case / 'p'
    with ZipFile(baseline) as package:
        assert package.testzip() is None and all((player/name).resolve().is_relative_to(player.resolve()) for name in package.namelist())
        package.extractall(player)
    assert sha256((player / 'package-manifest.json').read_bytes()).hexdigest() == 'adb649f391bb554859b671f884a4bc264c155de9e4aaf9ab5aa3fa651c5f07f1'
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
