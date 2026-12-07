"""Prepare two isolated copies of the known official R103 package with synthetic state."""
from hashlib import file_digest, sha256
from pathlib import Path
import json
from zipfile import ZipFile


root = Path(__file__).resolve().parent
baseline = root / 'previous/Maa-PCR-v0.2.15-win-x64.zip'
with baseline.open('rb') as source:
    assert file_digest(source, 'sha256').hexdigest() == '799e148819e752a30294fd72a22486d4ff97075688972bf0e3328e038863ebf7'

fixtures = {
    'pcr-alpha-v1/appsettings.json': '{"NoAutoStart":"True","ReleaseFixture":"R104"}',
    'pcr-alpha-v1/config/r104-acceptance-settings.json': '{"name":"synthetic-settings","schedule":true}',
    '.runtime/daily-control/r104-acceptance-ledger.jsonl': '{"event":"synthetic-unsettled"}',
    '.runtime/labyrinth-work/r104-acceptance-ledger.jsonl': '{"event":"synthetic-labyrinth"}',
    'data/r104-acceptance-cache.txt': 'R104 synthetic cache',
}

for route in ('delta', 'full'):
    case = root / route
    case.mkdir()
    player = case / 'p'
    with ZipFile(baseline) as package:
        package.extractall(player)
    assert sha256((player / 'package-manifest.json').read_bytes()).hexdigest() == '522c980f6b1996f25ef26cec218d676a8480c09b4a8ec77f5cc284498b5401a0'
    for name, text in fixtures.items():
        path = player / name
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open('x', encoding='utf-8') as stream:
            stream.write(text)
    hashes = {name: sha256((player / name).read_bytes()).hexdigest() for name in fixtures}
    (case / 'private-before.json').write_text(json.dumps(hashes, indent=2), encoding='utf-8')
