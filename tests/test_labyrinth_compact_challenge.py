"""12.6.1 challenge footer. Captures from player accounts stay outside the tree."""
import json
import re
from types import SimpleNamespace as NS

import numpy as np
import pytest

from pcr_maa import native, ocr_texts
from pcr_maa.labyrinth import scene
from pcr_maa.labyrinth.movement import movement_pipeline

def _resolved_pipeline(name):
    document = json.loads((native.RESOURCE / 'pipeline' / name).read_text('utf8'))
    for node, fields in ocr_texts.expand_pipeline_nodes(document, source=name).items():
        document[node].update(fields)
        document[node].pop('ocrKey', None)
        document[node].pop('ocrParams', None)
    return document


PIPELINE = _resolved_pipeline('labyrinth.json')
BUTTON = 'BATTLE_CHALLENGE_BUTTON'
MAP = 'BATTLE_CHALLENGE_VIEW_MAP_BUTTON'


class Frame:
    def __init__(self, header='战斗格子（普通）', *, missing=None):
        self.image = np.zeros((720, 1280, 3), dtype=np.uint8)
        self.image[580:640, 1015:1220] = (245, 166, 65)
        self.words = {'LabyCompactChallengeHeader': header, 'LabyCompactChallengeText': '挑战',
                      'LabyCompactChallengeSkip': '跳过', 'LabyCompactChallengeMap': '地图'}
        self.words.pop(missing, None)

    def run_recognition(self, name, image):
        assert image is self.image
        if name == 'LabyCompactChallengeFooter':
            rule = PIPELINE[name]
            assert rule['recognition'] == 'And'
            return NS(hit=all(self.run_recognition(k, image).hit for k in rule['all_of']))
        if name.startswith('LabySceneWord_'):
            key = name[len('LabySceneWord_'):]
            if key not in ('NORMAL', 'EXTREME', 'BOSS'):
                return None
            text = self.words.get('LabyCompactChallengeHeader', '')
            pattern, box = scene._OCR[key]
        elif name.startswith('LabyCompactChallenge'):
            rule = PIPELINE[name]
            text = self.words.get(name, '')
            pattern, box = rule['expected'], rule['roi']
        else:
            return None
        return NS(hit=bool(re.fullmatch(pattern, text)), reco_id=1,
                  raw_detail={'filtered': [dict(text=text, score=.97, box=box)]})

    def observe(self, **guard):
        argv = NS(image=self.image, custom_recognition_param=dict(
            probe_kinds=sorted(scene.CHALLENGE_PAGES), **guard))
        return scene.SceneRecognition().analyze(self, argv)


@pytest.mark.parametrize('title,kind', [
    ('战斗格子（普通）', 'normal_challenge'), ('战斗格子(极难)', 'ex_challenge'),
    ('战斗格子（极限）', 'ex_challenge'), ('首领战格子', 'boss_challenge')])
def test_typed_compact_controls_and_fresh_layout_guard(title, kind):
    frame = Frame(title)
    assert scene.challenge_visible(frame, frame.image)
    observed = frame.observe()
    assert observed.detail['kind'] == kind
    controls = observed.detail['payload']['controls']
    assert controls[BUTTON]['text'] == '挑战' and controls[BUTTON]['box'][0] > 1000
    assert controls[MAP]['text'] == '地图' and sum(controls[MAP]['box'][::2]) < 780
    assert all(value.get('text') != '跳过' for value in controls.values())
    assert frame.observe(kind=kind, control_logical=MAP, compact=False).box is None
    assert frame.observe(kind=kind, control_logical=MAP, compact=True).box is not None


@pytest.mark.parametrize('label', ['Header', 'Text', 'Map', 'Skip'])
def test_incomplete_footer_fails_closed(label):
    frame = Frame(missing='LabyCompactChallenge' + label)
    assert not scene.challenge_visible(frame, frame.image)
    assert frame.observe().detail['kind'] == 'unknown'


def test_dimmed_footer_and_unrelated_title_are_not_challenges():
    frame = Frame()
    frame.image //= 2
    assert frame.observe().detail['kind'] == 'unknown'
    assert Frame('普通关卡').observe().detail['kind'] == 'unknown'


def test_classic_template_and_both_movement_labels():
    ctx = NS(run_recognition=lambda name, image: NS(hit=name == 'LabySceneTemplate_' + BUTTON + '_0'))
    assert scene.challenge_visible(ctx, None)
    pattern = movement_pipeline()['LabyNodeChallengeMapLabel']['expected']
    assert re.fullmatch(pattern, '地图') and re.fullmatch(pattern, '查看地图')
    assert not re.fullmatch(pattern, '跳过')
    assert PIPELINE['LabyClassicChallengeMap']['expected'] == '^查看地图$'
    assert PIPELINE['LabyNormalChallengeOnce']['all_of'][0] == 'LabyNormalChallengeButton'


@pytest.mark.parametrize('missing', [None, 'Title', 'Body', 'Return'])
def test_data_update_never_exposes_background_or_return_button(missing):
    frame = Frame()
    frame.image[178:212, 355:490] = (245, 166, 65)
    frame.image[238:287, 450:830] = 255
    words = {'Title': '数据下载', 'Body': '检测到新数据。', 'Return': '返回标题'}
    original = frame.run_recognition

    def recognize(name, image):
        if not name.startswith('LabyDataUpdate'):
            return original(name, image)
        assert image is frame.image
        key = name[len('LabyDataUpdate'):]
        rule = scene.scene_pipeline()[name]
        assert rule['action'] == 'DoNothing' and not rule['next']
        if key == missing:
            return None
        return NS(hit=True, reco_id=1, raw_detail={'filtered': [
            dict(text=words[key], score=.99, box=rule['roi'])]})

    frame.run_recognition = recognize
    observed = frame.observe()
    expected = 'unknown' if missing else 'game_data_update_required'
    assert observed.detail['kind'] == expected
    assert not observed.detail['payload']['controls']
    assert frame.observe(kind='normal_challenge', control_logical=BUTTON).box is None
    frame.image //= 2
    assert frame.observe().detail['kind'] == 'unknown'
