"""Load reviewed, bundled calibration for the requested battle capability."""
from pathlib import Path
import re

from ._clan_calibration_pin import INDEX_SHA256
from .clan_battle_calibration_data import (INDEX_PATH, _json, _path, _read, parse_index, read_profile,
    resolve_markers, resolve_profile_files, valid_period)


def select_entry(index, server, version):
    """Use an exact match first. Never revive an archived or intermediate version."""
    rows = [row for row in index['entries'] if row['server'] == server]
    exact = [row for row in rows if row['content_version'] == version]
    if len(exact) == 1:
        return exact[0]
    if (not exact and rows and index.get('version') == 2 and server == 'cn-bilibili'
            and type(version) is str and re.fullmatch(r'[1-9][0-9]{11}', version)):
        latest = max(rows, key=lambda row: row['content_version'])
        if version > latest['content_version']:
            return latest
    raise RuntimeError('clan_battle_calibration_missing')


def _apply_season(root, profile, entry, plan):
    # Only a layout with independently checked names and levels can cross versions.
    layout = profile.get('layout_period')
    same_version = entry['content_version'] == plan['content_version']
    if layout is None:
        if not same_version:
            raise RuntimeError('clan_battle_calibration_missing')
        return
    period = plan.get('period')
    if not valid_period(period) or period < layout:
        raise RuntimeError('clan_battle_period_invalid')
    if same_version and period == layout:
        return
    from .clan_calculator_master import open_master, battle_layout
    from .clan_battle_native import _boss_name_pattern
    phases = set(profile['phase_labels'].values())
    with open_master(root, plan['content_version']) as info:
        names, levels = battle_layout(info.path, period, phases)
    old = _boss_name_pattern(profile, range(1, 6), with_level=False)
    for slot, name in enumerate(names, 1):
        profile['boss_targets'][str(slot)]['name'] = name
    new = _boss_name_pattern(profile, range(1, 6), with_level=False)
    for page in ('boss_detail', 'target'):
        spec = profile['pages'][page]
        guards = [label for label in spec['labels'] if label.get('roi') == spec['fields']['boss']
                  and label.get('expected') == old]
        if len(guards) != 1:
            raise ValueError('clan_battle_nameplate_guard_missing')
        guards[0]['expected'] = new
    profile['pages']['boss_detail']['nameplate_levels'] = levels


def load_calibration(plan, *, root=None, capability='simulation', catalog=None):
    """The optional root is a Python test dependency, never a task/config field."""
    from . import native
    if capability not in ('simulation', 'formal', 'carryover'):
        raise ValueError('clan_battle_calibration_capability_invalid')
    root = Path(native.ROOT if root is None else root).resolve()
    if not _path(root, INDEX_PATH).is_file():
        raise RuntimeError('clan_battle_calibration_missing')
    _, data = _read(root, INDEX_PATH, INDEX_SHA256, limit=1024 * 1024)
    index = parse_index(root, data)
    entry = select_entry(index, plan.get('server'), plan.get('content_version'))
    capabilities = entry.get('capabilities', ['simulation'])
    if capability not in capabilities:
        raise RuntimeError('clan_battle_calibration_capability_missing:' + capability)
    calibration = read_profile(root, entry)
    resolve_markers(calibration, catalog=catalog)
    if index['version'] == 1 or calibration['version'] == 1:
        if set(capabilities) - {'simulation'}:
            raise ValueError('clan_battle_calibration_legacy_capability_invalid')
        if plan.get('auto') is not True or plan.get('switches') != []:
            raise RuntimeError('clan_battle_calibration_auto_only')
    elif plan.get('switches') and 'timed' not in capabilities:
        raise RuntimeError('clan_battle_calibration_capability_missing:timed')
    _apply_season(root, calibration, entry, plan)
    resolve_profile_files(root, calibration, capabilities)
    from .clan_battle_native import calibration_pipeline, timing_capability
    calibration_pipeline(calibration, plan, capability=capability)
    if 'daily' in calibration or capability in ('formal', 'carryover') or 'carryover' in capabilities:
        from .clan_battle_daily_native import daily_pipeline, require_daily_execution
        if capability in ('formal', 'carryover') or 'carryover' in capabilities or calibration['daily'].get('version') == 2:
            require_daily_execution(calibration, plan, require_scope=capability in ('formal', 'carryover'),
                                    capability=capability, require_carry_pages='carryover' in capabilities)
        else:
            daily_pipeline(calibration, plan)
    if 'timed' in capabilities and timing_capability(calibration).get('validated') is not True:
        raise ValueError('clan_battle_timing_not_calibrated')
    return calibration
