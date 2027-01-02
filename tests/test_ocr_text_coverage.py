"""Coverage guard: every catalog key is consumed and every consumer key exists."""
import re
from pathlib import Path

from pcr_maa import ocr_texts

ROOT = Path(__file__).resolve().parents[1]
CALL_RE = re.compile(r"ocr_texts\.(?:text|pattern|resolve|evidence|matches|fullmatches|plain)\(\s*['\"]([a-z][a-z0-9_]*(?:\.[a-z][a-z0-9_]*)+)['\"]")


def _walk_ocr_keys(value, found):
    if isinstance(value, dict):
        for key, item in value.items():
            if key == 'ocrKey' and isinstance(item, str):
                found.add(item)
            _walk_ocr_keys(item, found)
    elif isinstance(value, list):
        for item in value:
            _walk_ocr_keys(item, found)


def _referenced_keys():
    import json
    found = set()
    sources = [ROOT / 'assets/resource/pipeline']
    sources.append(ROOT / 'assets/resource/axis-calibrations')
    sources.append(ROOT / 'assets/resource/clan-battle-calibrations')
    for source in sources:
        if source.is_dir():
            for path in sorted(source.rglob('*.json')):
                try:
                    document = json.loads(path.read_text(encoding='utf-8'))
                except (OSError, ValueError):
                    continue
                _walk_ocr_keys(document, found)
    for path in sorted((ROOT / 'src/pcr_maa').rglob('*.py')):
        text = path.read_text(encoding='utf-8')
        found.update(match.group(1) for match in CALL_RE.finditer(text))
    return found


def test_catalog_keys_match_consumers():
    catalog = ocr_texts.load_catalog(ROOT / 'assets/ocr-texts/ocr-texts.json')
    referenced = _referenced_keys()
    configured = set(catalog.keys())
    missing = sorted(referenced - configured)
    unused = sorted(configured - referenced)
    assert not missing, f'keys referenced in code/assets but missing from catalog: {missing}'
    assert not unused, f'catalog keys without any consumer (zombie entries): {unused}'


def test_packaging_entry_points_include_catalog():
    release = (ROOT / 'scripts/build_release.py').read_text(encoding='utf-8')
    candidate = (ROOT / 'scripts/build_pcr_player_candidate.py').read_text(encoding='utf-8')
    assert 'assets/ocr-texts/ocr-texts.json' in release
    assert 'assets/ocr-texts/ocr-texts.json' in candidate
    assert "ROOT/'assets/ocr-texts'" in candidate
    assert (ROOT / 'assets/ocr-texts/ocr-texts.json').is_file()
