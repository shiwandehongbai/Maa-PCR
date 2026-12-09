"""Prepare two independent copies of official R104 with synthetic state."""
from hashlib import file_digest, sha256
from pathlib import Path
import json
import sys
from zipfile import ZipFile

root = Path(__file__).resolve().parent
sys.path.insert(0, str(root))
from legacy_attempts import exercise


baseline = root / 'previous/Maa-PCR-v0.2.16-win-x64.zip'
with baseline.open('rb') as source:
    assert file_digest(source, 'sha256').hexdigest() == 'b7d1390c1d09f9abe1273081780b6ea1c0e0ca00946b399598a28d93ac6a879c'

fixtures = {
    'pcr-alpha-v1/appsettings.json': '{"NoAutoStart":"True","ReleaseFixture":"R105"}',
    '.runtime/daily-control/r105-acceptance-ledger.jsonl': '{"event":"synthetic-unsettled"}',
    'data/r105-acceptance-cache.txt': 'R105 synthetic cache',
}

for route in ('delta', 'full'):
    case = root / route
    case.mkdir()
    player = case / 'p'
    with ZipFile(baseline) as package:
        package.extractall(player)
    assert sha256((player / 'package-manifest.json').read_bytes()).hexdigest() == '2bcc9a6d857e1351084c561b2fefde76a2be9db6ded33a90534fc4a283a2ec38'
    private = list(exercise(player, create=True))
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
