"""Shared screenshot backend configuration: names, default, UI order, mask mapping."""
import pytest

from pcr_maa import capture_backend as backend


def test_default_is_the_first_ui_backend_and_ui_is_a_subset():
    assert backend.DEFAULT in backend.ALL
    assert backend.UI[0] == backend.DEFAULT
    assert len(backend.UI) == 4
    assert set(backend.UI).issubset(set(backend.ALL))
    # raw-netcat is protocol-only: accepted but not offered in the settings UI.
    assert 'raw-netcat' in backend.ALL and 'raw-netcat' not in backend.UI
    # emulator-extras is one backend; the Owner auto-detects the vendor and only
    # the MuMu 12 route has device evidence.
    assert backend.TESTED_EMULATOR_EXTRAS_KIND == 'mumu'
    assert backend.EMULATOR_EXTRAS_KINDS == ('mumu', 'ldplayer', 'androws')


def test_screencap_masks_are_distinct_maafw_single_methods():
    masks = {name: backend.screencap_mask(name) for name in backend.ALL}
    assert masks == backend.SCREENCAP_METHODS
    assert set(masks.values()) == {2, 4, 8, 32, 64}
    assert backend.screencap_mask('emulator-extras') == 64
    assert len(backend.EXPECTED_LOG_NAMES['emulator-extras']) == 3
    assert len({name for value in backend.EXPECTED_LOG_NAMES.values()
                for name in (value if isinstance(value, tuple) else (value,))}) == 7


@pytest.mark.parametrize('value', ['', 'bogus', None, 1, ['raw-gzip']])
def test_validate_rejects_unknown_backends(value):
    with pytest.raises(ValueError, match='capture_backend_invalid'):
        backend.validate(value)


def test_validate_passes_known_backends():
    for name in backend.ALL:
        assert backend.validate(name) == name
