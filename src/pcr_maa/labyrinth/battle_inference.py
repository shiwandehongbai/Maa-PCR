"""Batch R3 inference for two views of the same verified CN battle.

The training vocabulary, ONNX weights and calibration stay fixed. One view adds
only new units, the other also refreshes existing static features. Neither view
represents a newly trained model or an observed win rate.
"""
from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path
import stat
import statistics

import numpy as np

from .. import ocr_texts
from . import battle_estimator as base
from . import battle_catalog
from .battle_estimator import EstimationError, RELEASE
from .battle_catalog import CANDIDATE_DB, PANELS, SOURCE_DB


def _model_root(source):
    root = source.parents[2]  # pcr_maa/labyrinth/<file>
    return root.parent if root.name == 'src' else root


DEFAULT_ROOT = _model_root(Path(__file__).resolve())
_BUNDLED = Path('assets', 'labyrinth', 'model', RELEASE)
_PRIVATE = Path('models', 'limingjie', RELEASE)
CANDIDATE_SHA256 = '17ab48624f3695692712324e8306e4d9c910fe7af36e5fe16c029426f1c76645'
STATIC_ONLY = frozenset(battle_catalog.KNOWN_ADDITIONS)
CONTEXT_FIELDS = base.SAMPLE_FIELDS - {'team_unit_ids'}
# CN labyrinth_relic_mark_series, in relic_mark_id order. The HUD has a different order.
MARK_ORDER = (ocr_texts.text('labyrinth.mark.haste'), ocr_texts.text('labyrinth.mark.weaken_variant'),
              ocr_texts.text('labyrinth.mark.crit_variant'), ocr_texts.text('labyrinth.mark.enhance'),
              ocr_texts.text('labyrinth.mark.guard'))


def _present(root, relative):
    # exists()/is_dir() can suppress access errors. Only true absence permits
    # falling back or offering a download. Do not walk through reparse points.
    folder = root
    for name in relative.parts:
        folder /= name
        try:
            info = folder.lstat()
        except FileNotFoundError:
            return False
        if not stat.S_ISDIR(info.st_mode) or getattr(info, 'st_file_attributes', 0) & 0x400:
            raise PermissionError('invalid_model_directory')
    return True


def model_location(root=None):
    """Pin the preferred release once per operation. An existing bundle always wins."""
    root = DEFAULT_ROOT if root is None else Path(root)
    try:
        if _present(root, _BUNDLED):
            return root / _BUNDLED, 'bundled'
    except OSError as exc:
        raise EstimationError('invalid_bundle_path') from exc
    return root / _PRIVATE, 'private' if _present(root, _PRIVATE) else None


def _panel(row):
    values = [row['panel_' + key] for key in PANELS]
    return [math.log1p(max(0., x)) for x in values[:3]] + values[3:]


def _old_scale(rows):
    # Keep the original population normalization when appending unseen roles.
    norms = [(statistics.fmean(c), statistics.pstdev(c))
             for c in zip(*(_panel(r) for r in rows.values()), strict=True)]

    def scaled(row):
        return [(v - mean) / std if std else 0.0
                for v, (mean, std) in zip(_panel(row), norms, strict=True)]

    if any(not np.allclose(scaled(r), r['static_feats'][7:17], atol=1e-10, rtol=0)
           for r in rows.values()):
        raise EstimationError('training_scale_mismatch')
    return scaled


class _CatalogView(base._Catalog):
    """Allocate indices only from the immutable release, independently of feature rows."""
    def __init__(self, baseline, candidate, mode, *, snapshot=None):
        super().__init__(baseline)
        current_version = snapshot.version if snapshot is not None else CANDIDATE_DB
        if (self.version != SOURCE_DB or candidate['db_version'] != current_version
                or snapshot is not None and candidate['db_sha256'] != snapshot.sha256
                or candidate['schema_version'] != 2 or baseline['schema_version'] != 2
                or candidate.keys() != baseline.keys()
                or any(baseline[k] != candidate[k] for k in baseline if
                       k not in {'units', 'db_sha256', 'db_version', 'catalog_sha256'})):
            raise EstimationError('incompatible_feature_pack')
        old_rows = self.rows['units']
        current = {int(k): row for k, row in candidate['units'].items()}
        self.static_only = current.keys() - old_rows.keys()
        if (len(old_rows) != 308 or not old_rows.keys() <= current.keys()
                or len(current) != len(candidate['units'])
                or snapshot is None and self.static_only != STATIC_ONLY
                or any(row['unit_id'] != uid or len(row['static_feats']) != 49
                       or not all(math.isfinite(x) for x in row['static_feats'])
                       for uid, row in current.items())):
            raise EstimationError('unexpected_unit_set_or_features')
        if mode == 'append':
            scaled = _old_scale(old_rows)
            for uid in sorted(self.static_only):
                row = current[uid]
                feats = row['static_feats']
                old_rows[uid] = {**row, 'static_feats': [*feats[:7], *scaled(row), *feats[17:]]}
        elif mode == 'refresh':
            # Refresh the complete set using the current population normalization.
            self.rows['units'] = current
        else:
            raise EstimationError('invalid_catalog_view')
        self.indices['units'].update(dict.fromkeys(self.static_only, 0))
        self.version = current_version

    def _add_group(self, tensors, kind, prefix, ids, length, width, mask):
        super()._add_group(tensors, kind, prefix, ids, length, width, mask)
        if kind == 'units':
            # Training drops the ID embedding only. Real units still occupy active slots.
            tensors[mask] = np.arange(length)[None, :] < len(ids)


def load_views(bundle_dir=None, candidate_path=None, *, snapshot=None, pin=None):
    """Verify data before loading sessions. No discovery in the working directory or network."""
    bundle = Path(bundle_dir) if bundle_dir is not None else model_location()[0]
    pack = Path(candidate_path) if candidate_path is not None else bundle / 'local-v2.json'
    if bundle.is_symlink() or bundle.is_junction() or pack.parent.is_symlink() or pack.parent.is_junction():
        raise EstimationError('invalid_bundle_path')
    if snapshot is not None and candidate_path is not None:
        raise EstimationError('catalog_database_mismatch')
    if snapshot is None:
        candidate = json.loads(base._read_verified(pack.parent, pack.name, CANDIDATE_SHA256))
        candidate_digest = CANDIDATE_SHA256
    baseline = json.loads(base._read_verified(bundle, 'feature_pack.json', base._JSON_DIGESTS['feature_pack.json']))
    if snapshot is not None:
        # The account owner pins the database before entering the worker.
        # Never trust a stale, writable local-v2.json for an account run.
        candidate = battle_catalog.build_candidate(baseline, snapshot)
        # Use the same JSON byte convention as the optional fixed pack, so
        # the two installation paths have comparable diagnostics.
        candidate_digest = hashlib.sha256(json.dumps(
            candidate, indent=2, ensure_ascii=False, allow_nan=False,
        ).replace('\n', '\r\n').encode()).hexdigest()
    catalogs = [(mode, _CatalogView(baseline, candidate, mode, snapshot=snapshot))
                for mode in ('append', 'refresh')]
    # Both views share the fully verified CPU sessions. The golden comparison
    # always uses the unmodified training catalog, including its original order.
    model = base.BattleEstimator(bundle, pin=pin) if pin else base.BattleEstimator(bundle)
    if not model.checks['inference_verified'] or model.checks['golden_cases'] != 7:
        raise EstimationError('model_unverified')
    source = 'database' if snapshot is not None else 'fixed'
    return tuple(_View(model, catalog, mode, source, candidate_digest) for mode, catalog in catalogs)


class _View:
    def __init__(self, model, catalog, mode, source='fixed', candidate_digest=CANDIDATE_SHA256):
        self._catalog = catalog
        self._model = model
        self.checks = {
            **model.checks, 'training_db_version': SOURCE_DB, 'db_version': catalog.version,
            'mode': mode, 'weights_updated': False, 'candidate_sha256': candidate_digest,
            'calibration_db_version': SOURCE_DB, 'static_only_ids': sorted(catalog.static_only),
            'catalog_source': source,
        }

    def mark_stacks_for_relics(self, relic_ids):
        """Sum series for a verified complete inventory, matching FeatureCatalog's ID slots."""
        ids = base._numbers({'relic_ids': relic_ids}, 'relic_ids', 1, 999999, 0, 32)
        if len(set(ids)) != len(ids):
            raise EstimationError('duplicate_relic')
        stacks = [0] * len(MARK_ORDER)
        for rid in ids:
            relic = self._catalog.rows['relics'].get(rid)
            if relic is None:
                raise EstimationError('unknown_relic')
            mark, count = relic['relic_mark_id'], relic['relic_mark_count']
            if (mark, count) == (0, 0):
                continue
            if not 1 <= mark <= len(stacks) or count <= 0:
                raise EstimationError('invalid_relic_mark')
            stacks[mark - 1] += count
        return stacks

    def _encode_batch(self, context, teams):
        if type(context) is not dict or context.keys() != CONTEXT_FIELDS:
            raise EstimationError('unexpected_or_missing_context_fields')
        if not isinstance(teams, (list, tuple)) or not 1 <= len(teams) <= 64:
            raise EstimationError('invalid_batch_size')
        if any(not isinstance(t, (list, tuple)) or len(t) != 5 for t in teams):
            raise EstimationError('invalid_team_size')
        first, seed, roster, effects = self._catalog.encode_seed(
            {**context, 'team_unit_ids': list(teams[0])}, for_selection=True)
        if self.mark_stacks_for_relics(context['relic_ids']) != context['mark_stacks']:
            raise EstimationError('mark_stacks_mismatch')
        if context['revive_available'] and 50002 not in context['relic_ids']:
            raise EstimationError('revive_without_relic')
        if len(teams) == 1:
            return first, seed

        units = self._catalog.rows['units']
        positions = {uid: i for i, uid in enumerate(roster)}
        rows = [seed]
        for team in teams[1:]:
            if any(type(uid) is not int or uid not in positions for uid in team) or len(set(team)) != 5:
                raise EstimationError('invalid_roster_or_team')
            ordered = self._catalog.order_units(team)
            rows.append(base._team_features([units[uid] for uid in ordered],
                                            [positions[uid] for uid in ordered], effects))
        return first, {k: np.concatenate([row[k] for row in rows], axis=0) for k in rows[0]}

    def affinity(self, context, units):
        """Tower A orders the five seed units first, then the rest by front distance."""
        first, _ = self._encode_batch(context, [units[:5]])
        model = self._model
        values = base._infer(model._sessions[0], model._names[0], first)
        layout = self._catalog.order_units(units[:5], units)
        return {u: (float(values['unit_affinity'][0, i]), float(values['unit_affinity_speed'][0, i]))
                for i, u in enumerate(layout)}

    def evaluate_batch(self, context, teams):
        """Accept a full, verified current context and 1..64 five-unit teams. No default values."""
        first, second = self._encode_batch(context, teams)
        model = self._model
        bridge = base._infer(model._sessions[0], model._names[0], first)
        second.update({k: np.repeat(bridge[k], len(teams), axis=0) for k in base._BRIDGE})
        out = base._infer(model._sessions[1], model._names[1], second)
        quest = self._catalog.rows['quests'][context['quest_id']]
        fit = model._calibration['buckets'].get(quest['bucket'], model._calibration['global'])
        if out['outcome_probs'].shape != (len(teams), 3):
            raise EstimationError('invalid_model_shape')
        for k in ('damage_mean', 'win_rem_time', 'p_win_epistemic_std'):
            if out[k].shape != (len(teams), 1) or np.any((out[k] < 0) | (out[k] > 1)):
                raise EstimationError('invalid_model_value')
        results = []
        for i, raw in enumerate(out['outcome_probs']):
            win, timeout, wipe = base._calibrate(raw, fit)
            results.append(dict(
                p_win=win, p_timeout=timeout, p_wipe=wipe, bucket=quest['bucket'],
                damage_ratio=float(out['damage_mean'][i, 0]),
                win_remaining_seconds=float(out['win_rem_time'][i, 0]) * quest['limit_time'],
                p_win_epistemic_std=float(out['p_win_epistemic_std'][i, 0]),
            ))
        return results
