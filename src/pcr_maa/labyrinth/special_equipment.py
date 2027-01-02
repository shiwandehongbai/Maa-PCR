"""Guarded team-page equipment flow, adapted from wbero's b809b196 snapshot.

Code: CC BY-NC-SA 4.0. Template origins/rights: special_equipment/PROVENANCE.json.
Equipment confirmation is dispatched once; a missing result is never success.
"""
from functools import lru_cache
from pathlib import Path
import json
import time

import cv2
import numpy as np
from maa.custom_recognition import CustomRecognition

from .. import native, ocr_texts
from ..frame_recognition import same_frame_context
from . import equipment_state
from .batch import BatchStopped
from .equipment_state import applies
from .ocr_evidence import remember as _remember_evidence
from .scene import runtime_resource


NAME = 'LabyrinthSpecialEquipment'
READ = 'LabySpecialEquipmentObserved'
TAP = 'LabySpecialEquipmentTapOnce'
TEAM_GUARD = 'LabySpecialEquipmentTeamGuard'
PREVIOUS_TEAM = 'LabySpecialEquipmentPreviousTeam'
# Maa normalizes the formation page and its OCR regions to 1280 x 720.
PREVIOUS_LABEL = [902, 585, 90, 36]
PREVIOUS_SCORE = .90
ASSETS = Path(__file__).resolve().parents[3] / 'assets/resource/image/labyrinth/special_equipment'
RECTS = {
    'auto_button': (995, 922, 387, 71),
    'auto_dialog_anchor': (760, 56, 400, 58),
    'auto_dialog_confirm_button': (982, 917, 396, 91),
    'battle_team_button': (1180, 858, 97, 97),
    'dialog_anchor': (46, 42, 50, 58),
    'dialog_title': (835, 59, 264, 54),
    'equip_confirm_disabled': (1428, 917, 396, 81),
    'equip_confirm_enabled': (1428, 917, 396, 81),
}
MAIN_CANCEL = (101, 922, 387, 71)
CORE = (1487, 933, 276, 48)
# Network-backed dialog transitions can leave the previous controls visible.
# Keep the existing eight-second step budget, including all re-observations.
RETRY_INTERVAL = 3.0
MAX_ATTEMPTS = 3


def scaled(rect, image):
    height, width = image.shape[:2]
    x, y, w, h = rect
    left, top = round(x * width / 1920), round(y * height / 1080)
    return [left, top, round((x + w) * width / 1920) - left,
            round((y + h) * height / 1080) - top]


@lru_cache(maxsize=2)
def _templates(width, height):
    result = {}
    shape = np.empty((height, width, 3), dtype=np.uint8)
    for key, rect in RECTS.items():
        image = cv2.imdecode(np.fromfile(ASSETS / ('special_equipment_' + key + '.png'), dtype=np.uint8), cv2.IMREAD_COLOR)
        if image is None or image.shape[:2] != (rect[3], rect[2]):
            raise BatchStopped('special_equipment_resources_invalid')
        _, _, w, h = scaled(rect, shape)
        result[key] = cv2.resize(image, (w, h), interpolation=cv2.INTER_AREA)
    return result


def recognize(image):
    """Layer identity and button evidence all come from this one image."""
    if (not isinstance(image, np.ndarray) or image.ndim != 3 or image.shape[2] != 3
            or image.shape[0] < 720 or image.shape[1] < 1280
            or image.shape[1] * 9 != image.shape[0] * 16):
        return dict(stage=None, entry=None, confidence=0., enabled=None)
    templates = _templates(image.shape[1], image.shape[0])
    scores = {}
    for key, rect in RECTS.items():
        x, y, w, h = scaled(rect, image)
        score = float(cv2.matchTemplate(image[y:y+h, x:x+w], templates[key], cv2.TM_CCOEFF_NORMED)[0, 0])
        scores[key] = score if np.isfinite(score) else 0.
    auto = min(scores['auto_dialog_anchor'], scores['auto_dialog_confirm_button'])
    if auto >= .70:
        return dict(stage='auto', confidence=auto, enabled=None, entry=None)
    main = min(scores['dialog_anchor'], scores['dialog_title'], scores['auto_button'],
        max(scores['equip_confirm_enabled'], scores['equip_confirm_disabled']))
    if main >= .70:
        x, y, w, h = scaled(CORE, image)
        pixels = image[y:y+h:3, x:x+w:3].astype(float)
        blue, green, red = pixels.mean(axis=(0, 1))
        luminance = red * .2126 + green * .7152 + blue * .0722
        blue_minus_red = blue - red
        enabled = True if luminance >= 120 and blue_minus_red >= 101 else (
            False if luminance < 120 and blue_minus_red < 101 else None)
        return dict(stage='main', confidence=main, enabled=enabled, entry=None,
            luminance=luminance, blue_minus_red=blue_minus_red)
    score = scores['battle_team_button']
    return dict(stage=None, confidence=score, enabled=None,
        entry=scaled(RECTS['battle_team_button'], image) if score >= .70 else None)


def _neighbor_box(context, image, params):
    tab = params.get('boss_tab')
    if params.get('page') != 'boss' or tab not in (2, 3):
        cancel = context.run_recognition('LabySpecialEquipmentTeamCancel', image)
        return list(cancel.box) if cancel is not None and cancel.hit and cancel.box is not None else None

    # On boss tabs 2/3 this white button goes back to the previous team. Its
    # outline alone can look like Cancel. Verify the label on the tap frame too.
    from .scene import _primitive
    if type(tab) is not int or image.shape[:2] != (720, 1280):
        return None
    word = _primitive(context.run_recognition(PREVIOUS_TEAM, image), PREVIOUS_TEAM)
    if (not word or type(word['reco_id']) is not int or word['reco_id'] <= 0
            or word['text'] != f'队伍{tab - 1}' or word['score'] < PREVIOUS_SCORE
            or word['box'] != PREVIOUS_LABEL):
        return None
    raw = word['native']
    if raw.get('all') != raw['filtered'] or raw.get('best') != raw['filtered'][0]:
        return None
    # Text may remain readable beneath a dimmed modal. Check both sides of the face.
    for x in (877, 995):
        face = image[590:618:3, x:x+22:3, :3]
        low, high = face.min(axis=2), face.max(axis=2)
        if float(((low >= 190) & (high - low < 45)).mean()) < .8:
            return None
    return word['box']


class EquipmentRecognition(CustomRecognition):
    def analyze(self, context, argv):
        try:
            params = json.loads(argv.custom_recognition_param)
            if params.get('mode') not in ('read', 'tap') or context.tasker.stopping:
                return None
            context = same_frame_context(context, argv.image)
            connection = context.run_recognition('HomeDataConnection', argv.image)
            if connection is not None and connection.hit:
                if params['mode'] == 'tap':
                    return None
                return self.AnalyzeResult([0, 0, 1, 1], dict(stage=None, entry=None,
                    team_verified=False, team_stable=False, connecting=True))
            observed = recognize(argv.image)
            observed['team_verified'] = False
            if observed['stage'] is None:
                result = context.run_recognition(TEAM_GUARD, argv.image)
                raw = result.raw_detail if result is not None and result.hit else None
                if type(raw) is str:
                    raw = json.loads(raw)
                detail = raw.get('best', {}).get('detail') if type(raw) is dict else None
                expected = params.get('expected_selected')
                verified = (type(detail) is dict and detail.get('page') == params.get('page')
                    and type(expected) is list
                    and expected == sorted(set(expected)) and 1 <= len(expected) <= 5
                    and detail.get('selected') == expected
                    and len(detail.get('members', ())) == len(expected)
                    and all(c.get('trusted') is True for c in detail['members'])
                    and sorted(c['character_id'] for c in detail['members']) == expected
                    and (params.get('page') != 'boss' or detail.get('boss_tab') == params.get('boss_tab')))
                observed['team_verified'] = verified
                observed['team_stable'] = verified and detail.get('stable') is True
                entry = observed['entry']
                box = _neighbor_box(context, argv.image, params) if observed['team_stable'] and entry else None
                if not (box is not None and entry is not None
                        and entry[0]+entry[2]/2 < box[0]+box[2]/2
                        and abs(entry[1]+entry[3]/2-box[1]-box[3]/2) <= max(entry[3], box[3])/2):
                    observed['entry'] = None
            target = [0, 0, 1, 1]
            if params['mode'] == 'tap':
                tap = params.get('tap')
                if tap == 'entry' and observed['stage'] is None:
                    target = observed['entry']
                elif tap == 'auto' and observed['stage'] == 'main':
                    target = scaled(RECTS['auto_button'], argv.image)
                elif tap == 'auto_confirm' and observed['stage'] == 'auto':
                    target = scaled(RECTS['auto_dialog_confirm_button'], argv.image)
                elif tap == 'equip_confirm' and observed['stage'] == 'main' and observed['enabled'] is True:
                    target = scaled(RECTS['equip_confirm_enabled'], argv.image)
                elif (tap == 'cancel' and observed['stage'] == 'main'
                        and (params.get('abandon') is True or observed['enabled'] is not True)):
                    target = scaled(MAIN_CANCEL, argv.image)
                else:
                    return None
                if target is None:
                    return None
            if context.tasker.stopping:
                return None
            return self.AnalyzeResult(target, observed)
        except Exception:
            return None


def equipment_pipeline():
    from .scene import _anchors
    cancel = _anchors()['BATTLE_TEAM_CANCEL_BUTTON']
    _remember_evidence(PREVIOUS_TEAM, 'labyrinth.equipment.previous_team')
    return {
        READ: dict(recognition='Custom', custom_recognition=NAME, action='DoNothing',
            custom_recognition_param=dict(mode='unqualified'), next=[], timeout=1500, pre_delay=0, post_delay=0),
        TAP: dict(recognition='Custom', custom_recognition=NAME, action='Click', target=True,
            custom_recognition_param=dict(mode='unqualified'), max_hit=1, next=[], timeout=1500, pre_delay=0, post_delay=0),
        TEAM_GUARD: dict(recognition='Custom', custom_recognition='LabyrinthCharacters', action='DoNothing',
            custom_recognition_param=dict(mode='unqualified'), next=[], pre_delay=0, post_delay=0),
        PREVIOUS_TEAM: dict(recognition='OCR', roi=PREVIOUS_LABEL.copy(), expected=ocr_texts.text('labyrinth.equipment.previous_team'),
            only_rec=True, threshold=PREVIOUS_SCORE, action='DoNothing', next=[], pre_delay=0, post_delay=0),
        'LabySpecialEquipmentTeamCancel': dict(recognition='TemplateMatch', template=cancel['template'],
            roi=cancel['rois'][0], threshold=.70, method=5, action='DoNothing', next=[], pre_delay=0, post_delay=0),
    }


class EquipmentRuntime:
    def __init__(self, tasker):
        self.tasker = tasker
        self.resource = runtime_resource(tasker)
        self.observer = EquipmentRecognition()
        if (not self.resource.override_pipeline(equipment_pipeline())
                or not self.resource.register_custom_recognition(NAME, self.observer)):
            raise BatchStopped('special_equipment_install_failed')
        self.rounds = {}
        self.last_action = -float('inf')

    def _run(self, params, *, tap=False):
        from .game_session import _root
        node = TAP if tap else READ
        if not self.resource.override_pipeline({node: dict(custom_recognition_param=params)}):
            if tap:
                raise native.NativeInputNotSent(dict(input_execution='not_sent', pre_input_validation_failed=True,
                    reason='special_equipment_guard_failed'))
            raise BatchStopped('special_equipment_guard_failed')
        receipt = native.run(self.tasker, node, reset_hits=(node,) if tap else ())
        if tap:
            native.require_native_input(receipt, (node,))
        root = _root(receipt, node)
        if tap:
            if root.get('action', {}).get('success') is not True:
                raise BatchStopped('special_equipment_input_unknown')
            return None, receipt
        detail = root.get('recognition', {}).get('best', {}).get('detail')
        if type(detail) is not dict or detail.get('stage') not in (None, 'main', 'auto'):
            raise BatchStopped('special_equipment_readback_unknown')
        return detail, receipt

    def equip(self, batch, stamp, enter_id, block_id, kind, desired, *, page, roster, boss_tab=None):
        strategy = getattr(batch.settings, 'strategy', None)
        if not applies(strategy, kind) or not desired:
            return False
        signature = tuple(sorted(desired))
        if (not 1 <= len(signature) <= 5 or len(set(signature)) != len(signature)
                or not set(signature) <= set(roster)
                or (kind == 'BOSS' and (page != 'boss' or type(boss_tab) is not int or not 1 <= boss_tab <= 3))
                or (kind != 'BOSS' and (page != 'battle' or boss_tab is not None))):
            raise BatchStopped('special_equipment_guard_failed')
        # A retry of an uncertain action is forbidden independently of the
        # evidence used to reuse a prior ordinary battle's completed check.
        key = (getattr(batch, 'run_id', None), enter_id, block_id, kind, boss_tab, signature)
        attempt = getattr(batch, '_equipment_attempt', None)
        if key in self.rounds:
            if self.rounds[key] is False:
                raise BatchStopped('special_equipment_already_attempted')
            if self.rounds[key] is attempt:
                return False
        self.rounds[key] = False
        def complete(performed, result):
            self.rounds[key] = attempt
            equipment_state.readback(batch, enter_id, block_id, kind, signature, result)
            statistics = getattr(batch, 'statistics', None)
            if statistics is not None:
                statistics.event('equipment', block_id=block_id, boss_tab=boss_tab,
                    result=result, team=list(signature))
            return performed
        params = dict(page=page, expected_selected=list(signature), boss_tab=boss_tab)
        guard = dict(mode='read', page=page, roster=list(roster), members_only=True)
        # The retained character callback owns its matcher; nested reads use the same frame.
        if not self.resource.override_pipeline({TEAM_GUARD: dict(custom_recognition_param=guard)}):
            raise BatchStopped('special_equipment_guard_failed')
        self.last_action = native.active_now()

        def read(deadline):
            batch.checkpoint()
            if native.active_now() >= deadline:
                raise BatchStopped('special_equipment_timeout')
            token = native.RUN_DEADLINE.set(min(native.RUN_DEADLINE.get(), deadline))
            try:
                value, _ = self._run(dict(params, mode='read'))
                batch.checkpoint()
                if native.active_now() >= deadline:
                    raise BatchStopped('special_equipment_timeout')
                return value
            finally:
                native.RUN_DEADLINE.reset(token)

        def pause(deadline):
            batch.checkpoint()
            time.sleep(min(.05, max(0, deadline-native.active_now())))

        def send(tap, deadline, *, abandon=False):
            while native.active_now()-self.last_action < .6:
                if native.active_now() >= deadline:
                    raise BatchStopped('special_equipment_timeout')
                pause(deadline)
            batch.checkpoint()
            if native.active_now() >= deadline:
                raise BatchStopped('special_equipment_timeout')
            fields = dict(enter_id=enter_id, block_id=block_id, equipment_action=tap,
                team=list(signature), **({'boss_tab': boss_tab} if boss_tab is not None else {}))
            def dispatch(oid):
                batch.checkpoint()
                token = native.RUN_DEADLINE.set(min(native.RUN_DEADLINE.get(), deadline))
                try:
                    _, receipt = self._run(dict(params, mode='tap', tap=tap, abandon=abandon), tap=True)
                finally:
                    native.RUN_DEADLINE.reset(token)
                self.last_action = native.active_now()
                return stamp(operation_id=oid, source='maa', **fields, native=receipt,
                    input_native=receipt, input_action_verified=True)
            batch.transaction('special_equipment_'+tap, fields, dispatch)

        def deadline():
            return min(native.RUN_DEADLINE.get(), native.active_now()+8)

        def team_returned(limit):
            stable = 0
            while True:
                value = read(limit)
                stable = stable+1 if value.get('stage') is None and value.get('team_stable') is True else 0
                if stable >= 2 and native.active_now()-self.last_action >= .6:
                    return
                pause(limit)

        def abandon():
            batch.emit_log('特别装备：当前步骤超时，放弃本次穿戴')
            escape = deadline()
            value = read(escape)
            if value.get('stage') == 'main':
                send('cancel', escape, abandon=True)
                team_returned(escape)
                return complete(True, 'skipped')
            if value.get('team_verified') is True:
                team_returned(escape)
                return complete(True, 'skipped')
            raise BatchStopped('special_equipment_dialog_unresolved')

        label = f'首领第 {boss_tab} 队' if page == 'boss' else '当前队伍'
        limit = deadline()
        misses = 0
        while True:
            current = read(limit)
            if current.get('stage') is not None:
                raise BatchStopped('special_equipment_unowned_dialog')
            if current.get('team_stable') is True:
                if current.get('entry') is not None:
                    break
                # A single settling frame can still obscure the button.
                misses += 1
                if misses >= 2:
                    batch.emit_log(f'特别装备：{label}未找到可信入口，跳过穿戴')
                    return complete(False, 'skipped')
            else:
                misses = 0
            pause(limit)
        if equipment_state.can_reuse(batch, enter_id, block_id, kind, signature):
            batch.emit_log('特别装备：普通战队伍未变，期间未获得新装备，沿用上次穿戴')
            return complete(False, 'reused')
        batch.emit_log(f'特别装备：自动穿戴{label}')
        send('entry', limit)
        for expected, action, previous_tap in (('main', 'auto', 'entry'), ('auto', 'auto_confirm', 'auto')):
            limit = deadline()
            attempts = 1
            while True:
                try:
                    current = read(limit)
                except BatchStopped as error:
                    if str(error) != 'special_equipment_timeout':
                        raise
                    return abandon()
                if current.get('stage') == expected:
                    send(action, limit)
                    break
                unchanged = ((previous_tap == 'entry' and current.get('entry') is not None)
                    or (previous_tap == 'auto' and current.get('stage') == 'main'))
                if unchanged and attempts < MAX_ATTEMPTS and native.active_now()-self.last_action >= RETRY_INTERVAL:
                    try:
                        send(previous_tap, limit)
                    except BatchStopped as error:
                        # The dialog can open between the read and the guarded retry.
                        if (error.args != ('native_input_not_sent',)
                                or not isinstance(error.__cause__, native.NativeInputNotSent)
                                or read(limit).get('stage') != expected):
                            raise
                        send(action, limit)
                        break
                    attempts += 1
                pause(limit)
        limit = deadline()
        observed_since = None
        previous, frames = object(), 0
        attempts = 1
        while True:
            try:
                current = read(limit)
            except BatchStopped as error:
                if str(error) != 'special_equipment_timeout':
                    raise
                return abandon()
            if current.get('stage') == 'main':
                if observed_since is None:
                    observed_since = native.active_now()
                evidence = current.get('enabled')
                frames = frames+1 if evidence is previous else 1
                previous = evidence
                if frames >= 2 and native.active_now()-observed_since >= 1:
                    action = 'equip_confirm' if evidence is True else 'cancel'
                    send(action, limit)
                    try:
                        team_returned(deadline())
                    except BatchStopped as error:
                        if str(error) != 'special_equipment_timeout':
                            raise
                        # Neither a click ACK nor an unchanged panel proves that
                        # the final change took effect. Preserve the scene.
                        raise BatchStopped('special_equipment_result_unknown') from error
                    if evidence is True:
                        batch.emit_log(f'特别装备：{label}已穿戴并返回编组')
                        return complete(True, 'confirmed')
                    if evidence is False:
                        batch.emit_log(f'特别装备：{label}本次未变更，已返回编组')
                        return complete(True, 'unchanged')
                    batch.emit_log(f'特别装备：{label}确认按钮状态不明，已取消并返回编组')
                    return complete(True, 'skipped')
            else:
                observed_since = None
                previous, frames = object(), 0
                if (current.get('stage') == 'auto' and attempts < MAX_ATTEMPTS
                        and native.active_now()-self.last_action >= RETRY_INTERVAL):
                    try:
                        send('auto_confirm', limit)
                    except BatchStopped as error:
                        if (error.args != ('native_input_not_sent',)
                                or not isinstance(error.__cause__, native.NativeInputNotSent)
                                or read(limit).get('stage') != 'main'):
                            raise
                    attempts += 1
            pause(limit)


def equipment_runtime(tasker):
    resource = runtime_resource(tasker)
    runtime = getattr(resource, '_labyrinth_special_equipment', None)
    if runtime is None:
        runtime = EquipmentRuntime(tasker)
        resource._labyrinth_special_equipment = runtime
    return runtime
