"""Axis runner native port for the training-ground startup and axis execution.

Only the reviewed bundled calibration may produce input. Every click is a
single guarded node that re-reads the full state afterwards, and any unknown
page, team, control, speed or clock stops the run without a retry.
"""
import hashlib
import json
import math
from pathlib import Path
import re
import time

import cv2
import numpy as np
from maa.custom_recognition import CustomRecognition

from . import native, ocr_texts, player_log
from .axis_report import result_page_text
from .axis_contract import (DELAY_UNIT_ID, END_MODE_FULL, END_MODE_PAUSE_01, END_MODE_RESULT,
    MAX_BATTLE_SECONDS, MIN_BATTLE_SECONDS, RETURN_TIME_SCENES, START_PAGE_FORMATION,
    START_SCENE_CLAN_FORMAL, START_SCENE_CLAN_SIMULATION, START_SCENE_TRAINING,
    START_SCENE_TRAINING_GROUND, battle_plan, readback_words, slots_of, units_of)
from .frame_recognition import same_frame_context
from .labyrinth.character_recognition import load_character_pack, scrollbar

_CATALOG = None


def _catalog():
    """Load the OCR catalog once per process; language follows the session."""
    global _CATALOG
    if _CATALOG is None:
        _CATALOG = ocr_texts.load_catalog()
    return _CATALOG


HUD = (720, 1280, 3)
CLOCK = re.compile(r'^(?:1[:：][0-5][0-9]|0[:：][0-5][0-9])$')
BADGE_SIZES = range(34, 49)
# Formation avatar templates are matched at these pack downscales; the largest
# one sets the fully-visible window checked by axis_calibration.
CHARACTER_BOX_SIZES = (124, 126, 128)
# Pausing later than this leaves the training-ground opening state unproven.
OPENING_MIN_SECONDS = 84
OPENING_MAX_SECONDS = 90
# The opening pause happens at 84 < remaining <= 90 and the menu/resume reads
# consume about a second, so a saved step above 85 can never be reached.
MAX_EXECUTABLE_SECONDS = 85
SPEED_CYCLE = {1: 2, 2: 4, 4: 1}
# Battle-time polling cannot keep up with 4x (about 250 ms per game second).
EXECUTION_SPEEDS = (1, 2)
# Display order is ⑤…① left to right; `units_of` is ①…⑤, `slots_of` reverses it.
SLOT_MARKS = '①②③④⑤'
# Result/summary field OCR markers: the profile only carries their ROIs.
# The WIN! title art is stylised and scores lower than the plain page labels.
RESULT_FIELDS = {
    'title_result': dict(node='AXResultTitleResult', source='title',
        expected=ocr_texts.text('axis.result.title_result', catalog=_catalog()),
        threshold=.9, floor=.9),
    'title_win': dict(node='AXResultTitleWin', source='title',
        expected=ocr_texts.text('axis.result.title_win', catalog=_catalog()),
        threshold=.8, floor=.8),
    'damage': dict(node='AXResultDamage', source='damage', expected=r'^\d{1,12}$',
        threshold=.9, floor=.9),
    'score': dict(node='AXResultScore', source='score', expected=r'^\d{1,12}$',
        threshold=.9, floor=.9),
    'ratio': dict(node='AXResultRatio', source='ratio', expected=r'^\d{1,3}(?:\.\d{1,2})?%$',
        threshold=.9, floor=.9),
}
# The gold "就绪" badge hides while a skill cut-in plays, the TP gauge stays
# readable; poll it instead of a template that disappears several times a battle.
TICK_SLEEP = .04
TICK_NODE_TIMEOUT = 600
# A cut-in can flash the clock HUD for a moment; a few unreadable reads are not
# a page loss, but a sustained run of failures stops the run.
MAX_READ_FAILURES = 6
# The battle HUD is polled continuously. A union-burst release is the character's
# UB gauge dropping sharply; the release must land on the recorded second.
# The loop's next read is dominated by the read itself, so the idle gap stays
# short: every millisecond here widens the countdown interval between samples.
MONITOR_SLEEP = .005
# The gauge reading is the fill BOUNDARY of the calibrated bar: how many of its
# columns still hold the filled colour. A filled column is a saturated cyan and
# an empty column is the dark neutral track (2026-11-29 live measurement on a
# frozen 1280x720 frame: fill B251 G221 R64 = S189 V251, track B55 G50 R51 =
# S26 V55). The boundary is a hard edge of one or two pixels, so one column is
# about 0.84 % of the gauge and a real release is a large, unambiguous leftward
# move.
#
# The classification deliberately avoids a brightness threshold. Overlays (pause
# menu close, UB cut-in bloom, TP-grant sparkle) scale the HUD's brightness and
# used to fake a release: a full bar read 0.983 -> 0.655 without the gauge moving
# at all (2026-11-29 16:24 live: 千爱瑠's step 13 at 23 s was confirmed right after
# 碧's release although her gauge stayed full). A brightness overlay leaves the
# saturation unchanged, while a wash towards white drops it, so saturation
# separates "the gauge was emptied" from "the pixels were repainted".
GAUGE_FILL_SATURATION = 150
GAUGE_TRACK_SATURATION = 120
GAUGE_FILL_HUE_LOW = 80
GAUGE_FILL_HUE_HIGH = 110
GAUGE_FILL_VALUE = 60
# A column that is neither filled nor track makes the whole frame untrusted: the
# executor then drops it instead of reading it as a reset. Live still bars leave
# 0..2 such columns (the rounded cap), a washed frame leaves 25 or more.
GAUGE_UNKNOWN_COLUMNS = 6
# The calibrated bar is this many pixels wide, so one column is about 0.84 % of
# the gauge; the runner refuses a calibration whose bars differ.
GAUGE_COLUMNS = 119
# A release is the boundary moving left. Three columns is about 2.5 % of the
# gauge: far below what a release produces even when a TP grant refills the gauge
# between two polls (the old 0.25 drop threshold missed such releases, see
# 2026-11-28: 0.218 -> 0.000 at the recorded 31 s), and far above the ±1 column
# jitter of a still bar. A confirming read is only rejected when the boundary
# climbs back to within this tolerance of the pre-release value.
GAUGE_RELEASE_COLUMNS = 3
GAUGE_RELEASE_DROP = GAUGE_RELEASE_COLUMNS / GAUGE_COLUMNS
GAUGE_RELEASE_CONFIRM = .05
# A splash flash can shorten one gauge reading, so a drop is only accepted after
# one later TRUSTED frame still reads the boundary low. An unreadable or washed
# confirmation frame proves nothing and must never confirm a release; the
# bounded sample exists only to absorb a short overlay, not to lower the bar.
RELEASE_CONFIRM_READS = 3
# A long cut-in can leave hundreds of washed frames in a row; the report keeps a
# bounded sample of them and hud_artifacts carries the real count.
UNTRUSTED_EVIDENCE_LIMIT = 40
# A washed frame is not evidence either way, so a row whose window is closing gets
# this many more frames to let the overlay clear before it is reported unconfirmed.
UNTRUSTED_SETTLE_TICKS = 8
# The gauge can reset one display second before the recorded cut-in second: the
# TP reset is read on the frame, while the axis records the countdown the cut-in
# freezes. A release confirmed in the second right before the target is kept and
# accepted as soon as the recorded second itself arrives without a release of its
# own (waiting for the second to pass would lose a same-second row's window).
EARLY_RELEASE_SECONDS = 1
# TP gain can vary by a display second. A later row can shorten the wait.
# An unconfirmed release invalidates the remainder of the axis.
LATE_RELEASE_SECONDS = 1
# The battle countdown draws digits on a light pill, and the calibrated clock
# ROI also contains the animated scene margin around that pill. Two frames show
# the same countdown when the inner band's grayscale patterns correlate: NCC is
# insensitive to the brightness changes the animated background introduces,
# while different countdowns stay far below this threshold.
CLOCK_MATCH_MARGIN_X = 10
CLOCK_MATCH_MARGIN_Y = 8
CLOCK_MATCH_NCC = .9
PAUSE_SECONDS = 4
PAUSE_MAX_ATTEMPTS = 3
BATTLE_END_SECONDS = 20
RESULT_SECONDS = 210
RETURN_SECONDS = 30
# A live battle countdown keeps moving; UB/skill cut-ins freeze it for seconds
# (a 2026-11-27 run measured 17 s), so only a countdown that makes no progress
# at all is a stall: stuck HUD, frozen emulator, or a disconnect shown as a
# battle frame. There is deliberately no overall battle-time budget because an
# axis legitimately takes as long as its countdown plus pause/cut-in wall time;
# the whole run is still bounded by the Owner grant deadline.
BATTLE_STALL_SECONDS = 60
# 结束设置 01暂停: the run keeps waiting after the axis until the battle clock
# reads this last second, opens the paused menu and confirms the paused page,
# and only then reads the top-left 伤害合计 counter from an in-memory copy of
# the exact 01 frame that read_tick identified (AXPauseDamage custom mode,
# read-only; never the later paused/new frame). A miss is retried a few times
# after the pause; the pause is already confirmed, so an unreadable counter is
# reported as 读不到 without ever costing the 01-second click window.
PAUSE_AT_SECONDS = 1
PAUSE_DAMAGE_ATTEMPTS = 3
DAMAGE_PATTERN = r'^\d{1,12}$'
DAMAGE = re.compile(DAMAGE_PATTERN)
# The start page is any boss detail page with the 挑战 button: the training
# ground and the guild-battle simulation page share that title and button. The
# markers below mirror the reviewed clan-battle calibration
# (assets/resource/clan-battle-calibrations/cn-bilibili-202610141448/profile.json:
# pages.boss_detail / pages.formation / pages.lobby). They are read-only: every
# click still uses the axis calibration, they only classify the start page and
# the page 下一步 returned to.
CLAN_MODE_LABEL = dict(recognition='OCR', roi=[128, 112, 135, 33],
    expected=ocr_texts.text('clan_battle.mode_label', catalog=_catalog()))
# The formation-page warning is drawn with a leading red mark: OCR reads
# "！设定为模拟战。", so the leading exclamation must be allowed and the ROI
# must include it (the mark sits left of x=810 on the current content version).
CLAN_SIMULATION_LABEL = dict(recognition='OCR', roi=[780, 640, 175, 40],
    expected=ocr_texts.text('clan_battle.simulation_notice', catalog=_catalog()))
# The guild-battle simulation formation start button. Reading it is also the
# final start guard must recognise a simulation-specific label on the click frame.
SIMULATION_START_LABEL = ocr_texts.text('clan_battle.start_simulation', catalog=_catalog())
CLAN_LOBBY_LABELS = (
    dict(recognition='OCR', roi=[80, 15, 125, 55],
        expected=ocr_texts.text('clan_battle.lobby_title', catalog=_catalog())),
    dict(recognition='OCR', roi=[398, 525, 135, 35],
        expected=ocr_texts.text('common.remaining_challenges', catalog=_catalog())))
# The guild-battle simulation formation button reads 模拟战开始/开始模拟战, the
# training ground keeps 战斗开始. Only the calibrated label text differs; the
# clicked point still comes from the calibrated action ROI.
START_LABEL = ocr_texts.text('clan_battle.start_label', catalog=_catalog())
# The game uses 战斗开始 for both formal and training formations. A formal
# scene is an explicit player choice and may consume a real attempt, so the
# runner auto-starts it and confirms its spend/carry dialogs; training from a
# formation page stays manual because that page cannot prove the scene.
FORMAL_START_WARNING = ('打轴器：公会战正式战会在配队完成后自动点“战斗开始”并确认消耗挑战次数，'
    '可能消耗真实挑战次数；请核对目标和剩余次数。')
FORMAL_START_UNVERIFIED = '打轴器：未能识别公会战正式战的开始按钮，已停止且未发出开战输入，请核对编队页。'
FORMAL_RETURN_WARNING = ('打轴器：正式战返时刀：本次战斗 {seconds} 秒（原 90 秒 → 整体前移 {offset} 秒），'
    '请先在游戏内选好“使用延长时间”并停在队伍编组页；配队完成后程序会自动点“战斗开始”，'
    '若出现返还时间确认会自动确认“战斗”。')
AUTO_START_TIMEOUT = 45
PLAYER_START_TIMEOUT = 90
SIMULATION_RETURN_NOTICE = ('打轴器：返时模拟战：本次战斗 {seconds} 秒（原 90 秒 → 整体前移 {offset} 秒）；'
    '将自动点击“模拟战开始”并直接进入战斗（返时模拟战不弹返还确认）；'
    '等待战斗画面最多 {wait} 秒。')
# 开始设置 player words: the configured scene and the actually-detected variant.
START_SCENE_LABELS = {START_SCENE_TRAINING: '训练模式',
    START_SCENE_TRAINING_GROUND: '大家的训练场',
    START_SCENE_CLAN_SIMULATION: '公会战模拟战',
    START_SCENE_CLAN_FORMAL: '公会战正式战'}
START_ACTUAL_LABELS = {'clan': '会战页面', 'training': '非会战页面',
    'clan_simulation': '模拟战编队'}
# The guild battle can ask whether to spend extension time before the formation
# page (2026-11-29 12:27 live: 确认使用延长时间 blocked 挑战 and the start flow
# stopped with "页面识别超时"). The axis is recorded for the standard 90-second
# battle, so the runner picks 不使用延长时间; only the dialog's own 挑战 button is
# clicked (the dialog is a read-only page classification, no other click is sent).
EXTENSION_TITLE_LABEL = dict(recognition='OCR', roi=[510, 28, 270, 44],
    expected=ocr_texts.text('clan_battle.extension_title', catalog=_catalog()))
EXTENSION_SKIP_LABEL = dict(recognition='OCR', roi=[330, 300, 180, 42],
    expected=ocr_texts.text('clan_battle.extension_skip', catalog=_catalog()))
EXTENSION_SKIP_BUTTON = dict(recognition='OCR', roi=[800, 370, 110, 48],
    expected=ocr_texts.text('common.challenge', catalog=_catalog()))
# 普通刀确认有时被玩家关闭。确认框只读识别；确认按钮只在正式战自动开战时
# 由执行器调用，点击点取同帧识别出的“战斗”文字中心。
FORMAL_CONFIRM_TITLE_LABEL = dict(recognition='OCR', roi=[535, 175, 235, 45],
    expected=ocr_texts.text('clan_battle.formal_confirm_title', catalog=_catalog()))
FORMAL_CONFIRM_MESSAGE_LABEL = dict(recognition='OCR', roi=[445, 225, 400, 50],
    expected=ocr_texts.text('clan_battle.formal_confirm_message', catalog=_catalog()))
FORMAL_CONFIRM_BUTTON = dict(recognition='OCR', roi=[735, 467, 105, 55],
    expected=ocr_texts.text('clan_battle.battle_button', catalog=_catalog()))
# 使用“返还时间”（补偿刀）时“团队战开始确认”换成另一版式：标题相同，提示
# “要使用返还时间进行团队战吗？”，“战斗”按钮在下方。锚点来自已审核公会战
# 校准 daily.execution.carry_start_confirmation。此处只能看见确认框，读不到返时秒数。
CARRY_CONFIRM_TITLE_LABEL = dict(recognition='OCR', roi=[535, 35, 235, 45],
    expected=ocr_texts.text('clan_battle.formal_confirm_title', catalog=_catalog()))
CARRY_CONFIRM_MESSAGE_LABEL = dict(recognition='OCR', roi=[475, 95, 345, 37],
    expected=ocr_texts.text('clan_battle.carry_confirm_message', catalog=_catalog()))
CARRY_CONFIRM_BUTTON = dict(recognition='OCR', roi=[735, 610, 105, 55],
    expected=ocr_texts.text('clan_battle.battle_button', catalog=_catalog()))
# 正式战战斗结束后的“获得挑战报酬！”弹窗会盖住 RESULT 页字段和“下一步”。
# 锚点/点击点取自同一份公会战校准 daily.execution.result_reward；先点弹窗中央
# 确认露出结果页，再读取结果或继续返回。
RESULT_REWARD_LABELS = (
    dict(recognition='OCR', roi=[445, 165, 450, 105],
        expected=ocr_texts.text('clan_battle.result_reward', catalog=_catalog())),
    dict(recognition='OCR', roi=[1109, 34, 95, 34],
        expected=ocr_texts.text('labyrinth.damage_report', catalog=_catalog())),
)
RESULT_REWARD_TARGET = [639, 226, 2, 2]
# 公会战编队带“支援”角色时，点“战斗开始”后会先弹“支援角色确认”：
# 标题“支援角色确认”、提示“要借用这个角色吗？”、底部“确认”。2026-12-25
# 以提示语与按钮位置区分不同对话框，确认时使用同帧识别出的文字中心。
SUPPORT_CONFIRM_TITLE_LABEL = dict(recognition='OCR', roi=[520, 28, 240, 50],
    expected=ocr_texts.text('clan_battle.support_confirm_title', catalog=_catalog()))
SUPPORT_CONFIRM_MESSAGE_LABEL = dict(recognition='OCR', roi=[505, 76, 260, 44],
    expected=ocr_texts.text('clan_battle.support_confirm_message', catalog=_catalog()))
SUPPORT_CONFIRM_BUTTON = dict(recognition='OCR', roi=[720, 602, 150, 66],
    expected=ocr_texts.text('common.confirm', catalog=_catalog()))


def _roi(value):
    if (type(value) is not list or len(value) != 4 or any(type(n) is not int for n in value)
            or value[0] < 0 or value[1] < 0 or value[2] <= 0 or value[3] <= 0
            or value[0] + value[2] > 1280 or value[1] + value[3] > 720):
        raise ValueError('axis_calibration_roi_invalid')
    return value


def _marker_expected(spec):
    """Resolve one calibration OCR marker: catalog key first, legacy expected second."""
    key = spec.get('ocrKey')
    if key is not None:
        params = spec.get('ocrParams')
        return (ocr_texts.pattern(key, params, catalog=_catalog()), key, params)
    return spec['expected'], None, None


def _node(spec, *, expected=None, name=None):
    """Convert one calibration marker into a read-only pipeline node."""
    algorithm = spec.get('recognition')
    value = dict(recognition=algorithm, roi=_roi(list(spec['roi'])), action='DoNothing', next=[],
                 timeout=1000, pre_delay=0, post_delay=0)
    if algorithm == 'OCR':
        if expected is None:
            expected, key, params = _marker_expected(spec)
            if name is not None and key is not None:
                ocr_texts.remember_evidence(name, key, params=params, catalog=_catalog())
        value['expected'] = expected
        value['threshold'] = .9
    elif algorithm == 'TemplateMatch':
        value['template'] = spec['template']
        value['threshold'] = .9
    else:
        raise ValueError('axis_calibration_algorithm_invalid')
    return value


def _group(all_of, **values):
    node = dict(recognition='And', all_of=list(all_of), action='DoNothing', next=[], timeout=1000,
                pre_delay=0, post_delay=0)
    node.update(values)
    return node


def _group_any(any_of, **values):
    node = dict(recognition='Or', any_of=list(any_of), action='DoNothing', next=[], timeout=1000,
                pre_delay=0, post_delay=0)
    node.update(values)
    return node


def _custom(mode, *, click=False, next_nodes=(), timeout=15000, rate_limit=None, **params):
    node = dict(recognition='Custom', custom_recognition='AxisCharacters',
                custom_recognition_param=dict(mode=mode, **params), action='Click' if click else 'DoNothing',
                target=True, next=list(next_nodes), timeout=timeout, pre_delay=0, post_delay=300 if click else 0,
                on_error=[])
    if rate_limit is not None:
        node['rate_limit'] = rate_limit
    if click:
        node['max_hit'] = 1
    return node


def _names(value):
    names = value['template']
    return names if type(names) is list else [names]


def _digests(value):
    digests = value['sha256']
    return digests if type(digests) is list else [digests]


def build_pipeline(calibration):
    """Build every guarded node used by the startup flow."""
    nodes = {}
    pages = calibration['pages']
    for page in ('boss_detail', 'formation', 'abandon', 'training_list', 'training_mode',
                 'character_detail'):
        for index, label in enumerate(pages[page]['labels']):
            nodes[f'AXLabel_{page}_{index}'] = _node(label, name=f'AXLabel_{page}_{index}')
        nodes['AXPage_' + page] = _group(f'AXLabel_{page}_{index}'
            for index in range(len(pages[page]['labels'])))
    battle = pages['battle']
    for index, label in enumerate(battle['labels']):
        nodes[f'AXLabel_battle_{index}'] = _node(label, name=f'AXLabel_battle_{index}')
    nodes['AXBattleClock'] = dict(recognition='OCR', roi=_roi(list(battle['fields']['remaining_seconds'])),
        expected=CLOCK.pattern, threshold=.9, action='DoNothing', next=[], timeout=1000, pre_delay=0, post_delay=0)
    # The top-left 伤害合计 counter as a calibrated read-only OCR node. The live
    # tick never uses it; 01暂停 reads the saved 01 frame through AXPauseDamage
    # after the pause is confirmed. Kept read-only and never sending input.
    nodes['AXBattleDamage'] = dict(recognition='OCR', roi=_roi(list(battle['fields']['damage'])),
        expected=DAMAGE_PATTERN, threshold=.9, action='DoNothing', next=[], timeout=1000,
        pre_delay=0, post_delay=0)
    nodes['AXPage_battle'] = _group(['AXLabel_battle_0', 'AXLabel_battle_1'])
    paused = pages['paused']
    for index, label in enumerate(paused['labels']):
        nodes[f'AXLabel_paused_{index}'] = _node(label, name=f'AXLabel_paused_{index}')
    nodes['AXPage_paused'] = _group(f'AXLabel_paused_{index}' for index in range(len(paused['labels'])))
    for speed, marker in paused['speed'].items():
        nodes['AXPausedSpeed' + speed] = _node(marker, name='AXPausedSpeed' + speed)
    result = pages['result']
    for index, label in enumerate(result['labels']):
        nodes[f'AXLabel_result_{index}'] = _node(label, name=f'AXLabel_result_{index}')
    nodes['AXPage_result'] = _group_any(
        f'AXLabel_result_{index}' for index in range(len(result['labels'])))
    for key, marker in RESULT_FIELDS.items():
        nodes[marker['node']] = dict(recognition='OCR', roi=_roi(list(result['fields'][key])),
            expected=marker['expected'], threshold=marker['threshold'], action='DoNothing', next=[],
            timeout=1000, pre_delay=0, post_delay=0)
    for name, key in (('AXResultTitleResult', 'axis.result.title_result'),
                      ('AXResultTitleWin', 'axis.result.title_win')):
        ocr_texts.remember_evidence(name, key, catalog=_catalog())
    nodes['AXResultRead'] = _custom('result_read')
    # The reward overlay shares the 伤害报告 label with the result. Require an
    # unobstructed result on the actual input frame, not only on a previous tick.
    nodes['AXPage_result_clear'] = _custom('result_clear', timeout=1000)
    nodes['AXResultNext'] = _group(['AXPage_result_clear'], action='Click',
        target=_roi(list(result['next_step'])), max_hit=1, timeout=5000, post_delay=600)
    # The executor polls the battle HUD continuously; this recognition node
    # never sends input. Union bursts are released by the game's AUTO/SET state,
    # never by tapping a card.
    nodes['AXBattleTick'] = _custom('tick', timeout=TICK_NODE_TIMEOUT)
    # 01暂停 的伤害合计：只读 read_tick 在识别到 01 的那一帧留下的内存副本
    # （自定义模式 pause_damage，见 AxisCharacters.analyze）。暂停确认后才调用，
    # 不读取暂停后的当前画面，不落盘，也不发送任何输入。
    nodes['AXPauseDamage'] = _custom('pause_damage', timeout=5000)
    actions = calibration['actions']
    for name in ('challenge', 'start', 'cancel', 'abandon', 'abandon_confirm', 'character_detail_confirm'):
        nodes['AXActionLabel_' + name] = _node(actions[name]['label'],
            name=None if name == 'start' else 'AXActionLabel_' + name)
    nodes['AXChallenge'] = _custom('action', click=True, timeout=5000, action_name='challenge')
    nodes['AXStartBattle'] = _custom('start', click=True, timeout=5000)
    nodes['AXCancel'] = _custom('action', click=True, timeout=5000, action_name='cancel')
    nodes['AXAbandon'] = _custom('action', click=True, timeout=5000, action_name='abandon')
    nodes['AXAbandonConfirm'] = _custom('action', click=True, timeout=5000, action_name='abandon_confirm')
    nodes['AXDetailConfirm'] = _custom('action', click=True, timeout=5000, action_name='character_detail_confirm')
    nodes['AXReadTeam'] = _custom('read')
    nodes['AXEditTeam'] = _custom('edit', click=True, timeout=3000)
    nodes['AXOpenMenu'] = _group(['AXPage_battle'], action='Click', target=[1204, 31, 6, 6],
        max_hit=1, timeout=5000, post_delay=300)
    nodes['AXOpeningRead'] = _custom('opening_read')
    nodes['AXOpeningConfirmed'] = _custom('opening_read')
    nodes['AXOpeningAuto'] = _custom('opening_auto', click=True, next_nodes=['AXOpeningConfirmed'])
    nodes['AXOpeningSet'] = _custom('opening_set', click=True, next_nodes=['AXOpeningConfirmed'])
    nodes['AXOpeningSpeed'] = _custom('opening_speed', click=True, next_nodes=['AXOpeningConfirmed'])
    nodes['AXOpeningResume'] = _custom('opening_resume', click=True)
    nodes['AXResumeConfirmed'] = _custom('battle_read', timeout=5000)
    # The start page is any boss detail page with the 挑战 button: the training
    # ground and the guild-battle simulation page share both markers, while the
    # phase badge only exists on the training ground page.
    nodes['AXPage_boss_detail'] = _group(['AXLabel_boss_detail_0', 'AXActionLabel_challenge'])
    # A phase badge provides positive training evidence on the detail page.
    # A standalone 战斗开始 button cannot distinguish formal from training.
    nodes['AXPage_training_detail'] = _group(['AXLabel_boss_detail_0', 'AXLabel_boss_detail_1',
        'AXActionLabel_challenge'])
    nodes['AXTrainingStart'] = _node(actions['start']['label'], name='AXTrainingStart')
    nodes['AXActionLabel_start']['expected'] = START_LABEL
    # Read-only markers for the guild-battle simulation variant: 行会模式 tells
    # the two boss-detail variants apart; 设定为模拟战 must be present before any
    # formation input so a formal battle is never started; the lobby labels
    # confirm the page 下一步 returned to.
    nodes['AXClanMode'] = _node(CLAN_MODE_LABEL)
    nodes['AXSimulationMarker'] = _node(CLAN_SIMULATION_LABEL)
    # The 挑战 click can pop the extension-time confirmation dialog; the runner
    # classifies it and answers 不使用延长时间 so the axis keeps the standard
    # 90-second battle.
    nodes['AXExtensionTitle'] = _node(EXTENSION_TITLE_LABEL)
    nodes['AXExtensionSkipLabel'] = _node(EXTENSION_SKIP_LABEL)
    nodes['AXActionLabel_extension_skip'] = _node(EXTENSION_SKIP_BUTTON)
    nodes['AXPage_extension'] = _group(['AXExtensionTitle', 'AXExtensionSkipLabel'])
    nodes['AXExtensionSkip'] = _custom('action', click=True, timeout=5000,
        action_name='extension_skip')
    # Both spend dialogs are recognised read-only; their confirm buttons are
    # clicked only by the formal auto-start flow. The game can also skip them.
    nodes['AXFormalConfirmTitle'] = _node(FORMAL_CONFIRM_TITLE_LABEL)
    nodes['AXFormalConfirmMessage'] = _node(FORMAL_CONFIRM_MESSAGE_LABEL)
    nodes['AXActionLabel_formal_confirm'] = _node(FORMAL_CONFIRM_BUTTON)
    nodes['AXPage_formal_confirm'] = _group(['AXFormalConfirmTitle',
        'AXFormalConfirmMessage', 'AXActionLabel_formal_confirm'])
    nodes['AXFormalConfirm'] = _custom('action', click=True, timeout=5000,
        action_name='formal_confirm')
    # 使用返还时间的团队战开始确认（补偿刀版式，提示与“战斗”按钮位置不同）。
    nodes['AXCarryConfirmTitle'] = _node(CARRY_CONFIRM_TITLE_LABEL)
    nodes['AXCarryConfirmMessage'] = _node(CARRY_CONFIRM_MESSAGE_LABEL)
    nodes['AXActionLabel_carry_confirm'] = _node(CARRY_CONFIRM_BUTTON)
    nodes['AXPage_carry_confirm'] = _group(['AXCarryConfirmTitle',
        'AXCarryConfirmMessage', 'AXActionLabel_carry_confirm'])
    nodes['AXCarryConfirm'] = _custom('action', click=True, timeout=5000,
        action_name='carry_confirm')
    # A clan formation containing a borrowed 支援 character asks 支援角色确认
    # right after 战斗开始 (before 团队战开始确认 in the formal scene).
    nodes['AXSupportConfirmTitle'] = _node(SUPPORT_CONFIRM_TITLE_LABEL)
    nodes['AXSupportConfirmMessage'] = _node(SUPPORT_CONFIRM_MESSAGE_LABEL)
    nodes['AXActionLabel_support_confirm'] = _node(SUPPORT_CONFIRM_BUTTON)
    nodes['AXPage_support_confirm'] = _group(['AXSupportConfirmTitle',
        'AXSupportConfirmMessage', 'AXActionLabel_support_confirm'])
    nodes['AXSupportConfirm'] = _custom('action', click=True, timeout=5000,
        action_name='support_confirm')
    # Clan formal results can open with a 获得挑战报酬！ reward overlay; confirm it
    # before reading the RESULT fields or pressing 下一步.
    for index, label in enumerate(RESULT_REWARD_LABELS):
        nodes['AXRewardLabel_' + str(index)] = _node(label)
    nodes['AXPage_result_reward'] = _group(
        'AXRewardLabel_' + str(index) for index in range(len(RESULT_REWARD_LABELS)))
    nodes['AXResultRewardConfirm'] = _group(['AXPage_result_reward'], action='Click',
        target=_roi(list(RESULT_REWARD_TARGET)), max_hit=1, timeout=5000, post_delay=600)
    nodes['AXSimulationStart'] = _node(actions['start']['label'], expected=SIMULATION_START_LABEL)
    for index, label in enumerate(CLAN_LOBBY_LABELS):
        nodes['AXClanLobbyLabel_' + str(index)] = _node(label)
    nodes['AXPage_clan_lobby'] = _group(
        'AXClanLobbyLabel_' + str(index) for index in range(len(CLAN_LOBBY_LABELS)))
    formation = calibration['formation']
    nodes['AXList_formation_top'] = _node(formation['top'], name='AXList_formation_top')
    nodes['AXList_formation_bottom'] = _node(formation['bottom'], name='AXList_formation_bottom')

    def scroll_node(begin_roi, delta_y, duration, post_delay):
        # A short slow drag along the gutter between two avatar columns. The
        # normalized 1280x720 distance is scaled to the device resolution by Maa's
        # pointer mapping; the slow drag keeps the game's scroll step inside the
        # matchable window and the gutter keeps a long press off every card.
        begin = list(begin_roi)
        end = [begin[0], begin[1] + delta_y, begin[2], begin[3]]
        return dict(recognition='Custom', custom_recognition='AxisCharacters',
            custom_recognition_param=dict(mode='scroll', page='formation'), next=[], timeout=1000,
            pre_delay=0, post_delay=post_delay, action='Swipe',
            begin=_roi(begin), end=_roi(end), duration=duration)

    for name, spec, direction in (('AXScrollTop', 'characters_top', 1),
                                  ('AXScrollNext', 'characters_next', -1)):
        nodes[name] = scroll_node(actions[spec]['begin'], direction * actions[spec]['distance'],
            actions[spec]['duration'], actions[spec].get('post_delay', 200))
    # Small recovery nudges for an avatar cut by the scan area's top/bottom edge.
    nudge = formation['nudge']
    for name, spec, direction in (('AXNudgeTopClip', 'characters_top', 1),
                                  ('AXNudgeBottomClip', 'characters_next', -1)):
        nodes[name] = scroll_node(actions[spec]['begin'], direction * nudge,
            actions[spec]['duration'], actions[spec].get('post_delay', 200))
    catalog = _catalog()
    for name, key, params in (
            ('AXClanMode', 'clan_battle.mode_label', None),
            ('AXSimulationMarker', 'clan_battle.simulation_notice', None),
            ('AXExtensionTitle', 'clan_battle.extension_title', None),
            ('AXExtensionSkipLabel', 'clan_battle.extension_skip', None),
            ('AXActionLabel_extension_skip', 'common.challenge', None),
            ('AXFormalConfirmTitle', 'clan_battle.formal_confirm_title', None),
            ('AXFormalConfirmMessage', 'clan_battle.formal_confirm_message', None),
            ('AXActionLabel_formal_confirm', 'clan_battle.battle_button', None),
            ('AXCarryConfirmTitle', 'clan_battle.formal_confirm_title', None),
            ('AXCarryConfirmMessage', 'clan_battle.carry_confirm_message', None),
            ('AXActionLabel_carry_confirm', 'clan_battle.battle_button', None),
            ('AXSupportConfirmTitle', 'clan_battle.support_confirm_title', None),
            ('AXSupportConfirmMessage', 'clan_battle.support_confirm_message', None),
            ('AXActionLabel_support_confirm', 'common.confirm', None),
            ('AXRewardLabel_0', 'clan_battle.result_reward', None),
            ('AXRewardLabel_1', 'labyrinth.damage_report', None),
            ('AXSimulationStart', 'clan_battle.start_simulation', None),
            ('AXClanLobbyLabel_0', 'clan_battle.lobby_title', None),
            ('AXClanLobbyLabel_1', 'common.remaining_challenges', None)):
        ocr_texts.remember_evidence(name, key, params=params, catalog=catalog)
    return nodes


def _load_image(path):
    image = cv2.imdecode(np.frombuffer(Path(path).read_bytes(), np.uint8), cv2.IMREAD_COLOR)
    if image is None:
        raise RuntimeError('axis_runner_template_unreadable')
    return image


def box_inside(box, roi):
    return (type(box) is list and len(box) == 4 and type(roi) in (list, tuple) and len(roi) == 4
        and all(type(value) is int for value in (*box, *roi))
        and box[2] > 0 and box[3] > 0 and roi[2] > 0 and roi[3] > 0
        and box[0] >= roi[0] and box[1] >= roi[1]
        and box[0] + box[2] <= roi[0] + roi[2] and box[1] + box[3] <= roi[1] + roi[3])


def parse_clock(text):
    if type(text) is not str or re.fullmatch(r'[0-9][:：][0-9]{2}', text) is None:
        raise RuntimeError('axis_runner_clock_unknown')
    minute, second = text.replace('：', ':').split(':')
    value = int(minute) * 60 + int(second)
    if not 0 <= value <= 90:
        raise RuntimeError('axis_runner_clock_unknown')
    return value


def _clock_correlation(first, second):
    """Normalized cross-correlation of two same-shape grayscale crops."""
    a = first.astype(np.float32)
    b = second.astype(np.float32)
    a -= a.mean()
    b -= b.mean()
    denominator = float(np.sqrt(float((a * a).sum()) * float((b * b).sum())))
    return float((a * b).sum()) / denominator if denominator else 1.0


def _gauge_released(gauge, previous):
    """True when two gauges show the fill boundary moving left.

    The readings are boundaries, not brightness-weighted lengths, so any leftward
    move is the gauge actually losing TP: no magnitude threshold has to cover the
    case where a TP grant fills the gauge and the release happens between two
    polls, because that case still moves the boundary by many columns. Overlays
    that repaint the pixels do not move the boundary at all and are rejected as
    untrusted frames before they reach this comparison.
    """
    if gauge is None or previous is None:
        return False
    return gauge <= previous - GAUGE_RELEASE_DROP


def _guarded_no_input(receipt, node):
    """Affirmative receipt proof that one guarded dispatch never sent input.

    The axis runner dispatches every click as a single guarded node (a page or
    character guard plus one action). A recognition miss leaves exactly that node
    in the receipt with ``completed == False`` and no action record at all: Maa
    records an action only after it runs, so the click cannot have started. A
    missing/empty receipt, a different node set, a completed node or any recorded
    action (even a failed one) proves nothing, so callers must treat it as an
    unknown outcome instead of re-sending the click.
    """
    if type(receipt) is not dict or receipt.get('native_ok') is not False:
        return False
    proof = receipt.get('native_evidence')
    if (type(proof) is dict and proof.get('source') == 'native_task_events'
            and proof.get('complete') is True and proof.get('started') is True
            and proof.get('finished') is True and proof.get('recognition_failed') is True
            and proof.get('action_started') is False):
        return True
    if receipt.get('tasker_inited') is not True:
        return False
    task_id = receipt.get('task_id')
    if type(task_id) is not int or task_id <= 0:
        return False
    nodes = receipt.get('nodes')
    if type(nodes) is not list or len(nodes) != 1:
        return False
    entry = nodes[0]
    if type(entry) is not dict or entry.get('name') != node:
        return False
    return entry.get('completed') is False and entry.get('action') is None


def _input_outcome_unknown(error):
    """True for the runner's "click may have started" dispatch failure."""
    return (isinstance(error, RuntimeError)
            and str(error).startswith('axis_runner_input_outcome_unknown:'))


def _detail(receipt):
    try:
        detail = receipt['nodes'][-1]['recognition']['best']['detail']
        detail = json.loads(detail) if type(detail) is str else detail
        if type(detail) is not dict:
            raise ValueError()
        return detail
    except (KeyError, IndexError, TypeError, ValueError):
        raise RuntimeError('axis_runner_native_detail_unknown') from None


def _raw_word(receipt):
    try:
        raw = receipt['nodes'][-1]['recognition']
        words = raw.get('filtered')
        if (type(words) is not list or len(words) != 1 or type(words[0]) is not dict
                or type(words[0].get('text')) is not str or raw.get('best') != words[0]):
            raise ValueError()
        return words[0]['text']
    except (KeyError, IndexError, TypeError, ValueError, AttributeError):
        raise RuntimeError('axis_runner_word_unknown') from None


class AxisCharacters(CustomRecognition):
    """Calibrated formation/paused/battle reader; every mode fails closed."""

    def __init__(self, request, calibration):
        super().__init__()
        self.request = request
        self.calibration = calibration
        self.team = units_of(request)
        self.slots = slots_of(request)
        self.target_sets = {int(unit): value for unit, value in request['set_by_unit'].items()}
        self.last_error = None
        entries, images, _ = load_character_pack()
        self.templates = {uid: [] for uid in self.team}
        for entry, rgb in zip(entries, images):
            uid = int(entry['character_id']) * 100 + 1
            if uid not in self.templates:
                continue
            for size in CHARACTER_BOX_SIZES:
                icon = cv2.resize(rgb[:, :, ::-1], (size, size))
                x, y, right, bottom = int(size * .12), int(size * .22), int(size * .82), int(size * .68)
                self.templates[uid].append((icon[y:bottom, x:right].copy(), x, y, size))
        if any(not values for values in self.templates.values()):
            raise RuntimeError('axis_runner_character_resources_missing')
        self.battle = calibration['pages']['battle']
        self.paused = calibration['pages']['paused']
        self.result = calibration['pages']['result']
        self.formation = calibration['formation']
        self.tp_bars = self.battle['ub']['tp_bars']
        # The release threshold is expressed in columns, so the calibrated bar
        # width is a run precondition instead of a hidden assumption.
        if [bar[2] for bar in self.tp_bars] != [GAUGE_COLUMNS] * 5:
            raise RuntimeError('axis_runner_ub_bar_width_changed')
        self.ub_targets = self.battle['ub']['targets']
        self.tp_ready = self.battle['ub']['ready_fraction']
        self.tp_idle = self.battle['ub']['idle_fraction']
        self.battle_auto_target = self.battle['controls']['auto']
        self.empty_template = self._template(self.formation['empty'])
        # The calibrated empty-slot threshold: the leftmost empty slots match the
        # shared template at ~0.93 but the rightmost slot's background matches at
        # ~0.83 on the axis page, while an occupied slot stays below ~0.17. The
        # 0.85 default counted a truly empty rightmost slot as an unknown member
        # (2026-11-29 01:22 live stop after the team was cleared).
        self.empty_threshold = float(self.formation['empty'].get('threshold', .85))
        self.paused_badge = self._template(self.paused['set_badge'])
        self.paused_auto = {True: self._template(self.paused['auto_on']),
                            False: self._template(self.paused['auto_off'])}
        self.battle_badge = self._template(self.battle['set_badge'])
        self.battle_auto = {True: self._template(self.battle['auto_on']),
                            False: self._template(self.battle['auto_off'])}
        self.badges = [cv2.resize(self.battle_badge, (width, width + 1)) for width in BADGE_SIZES]
        # The battle tick runs many times per second, so its page label is matched
        # locally with the calibrated template, ROI and threshold instead of one
        # nested native recognition per read. The pipeline keeps the same node for
        # the navigation/opening flows.
        battle_label = self.battle['labels'][0]
        self.battle_labels = self._templates(battle_label)
        self.battle_label_roi = tuple(battle_label['roi'])
        # The countdown renders once per game second and freezes during cut-ins,
        # so most ticks show the same reading. Cache the last accepted reading
        # with its grayscale crop: a crop that correlates with it is the same
        # countdown; an unreadable crop still yields None and is never cached.
        self.clock_roi = tuple(self.battle['fields']['remaining_seconds'])
        clock_x, clock_y, clock_width, clock_height = self.clock_roi
        self.clock_read_roi = (clock_x + CLOCK_MATCH_MARGIN_X,
            clock_y + CLOCK_MATCH_MARGIN_Y,
            clock_width - 2 * CLOCK_MATCH_MARGIN_X,
            clock_height - 2 * CLOCK_MATCH_MARGIN_Y)
        self.clock_read = None
        self.clock_hits = 0
        self.clock_misses = 0
        self.clock_fresh_reads = 0
        # Previous tick's five gauge readings. A drop between two ticks is the
        # release signature, and the countdown on that frame must be read fresh
        # instead of reused from the correlation cache (the cut-in flash starts on
        # the same frame, which is exactly when a cached second can be wrong).
        self.tick_gauges = None
        # The exact in-memory copy of the frame whose tick identified remaining
        # == PAUSE_AT_SECONDS (1). 01暂停 reads 伤害合计 only from this saved frame
        # after the pause is confirmed; it is never written to disk and never
        # OCRed before the pause click. A new AxisCharacters (a new run) starts
        # with no saved frame.
        self.pause_frame = None
        self.pause_frame_sha256 = None
        # 暂停菜单的槽位→角色顺序只在首次 read_paused 时用头像模板定位一次；
        # 同场后续直接复用这个内存顺序，SET/AUTO/倍速/时钟仍每次重新读取。
        # 不落盘、不进报告；新的 AxisCharacters/新一场从 None 重新定位。
        self.paused_team_order = None

    def _templates(self, marker):
        names, digests = _names(marker), _digests(marker)
        templates = []
        for name, digest in zip(names, digests):
            path = native.RESOURCE / 'image' / name
            if hashlib.sha256(path.read_bytes()).hexdigest() != digest:
                raise RuntimeError('axis_runner_template_changed:' + name)
            templates.append(_load_image(native.RESOURCE / 'image' / name))
        return templates

    def _template(self, marker):
        return self._templates(marker)[0]

    def _battle_page(self, frame):
        """Local AXLabel_battle_0: same template, ROI, threshold and method.

        The tick must fail closed, so an unreadable crop is simply a miss; the
        executor then treats the page as unknown and stops after the usual
        transient retries.
        """
        x, y, width, height = self.battle_label_roi
        if frame.shape[0] < y + height or frame.shape[1] < x + width:
            return False
        crop = frame[y:y + height, x:x + width]
        for template in self.battle_labels:
            if crop.shape[0] < template.shape[0] or crop.shape[1] < template.shape[1]:
                continue
            if float(cv2.minMaxLoc(cv2.matchTemplate(crop, template, cv2.TM_CCOEFF_NORMED))[1]) >= .9:
                return True
        return False

    def _hit(self, context, image, name):
        seen = context.run_recognition(name, image)
        return seen is not None and getattr(seen, 'hit', False) is True

    def _box(self, context, image, name):
        seen = context.run_recognition(name, image)
        if seen is None or getattr(seen, 'hit', False) is not True or getattr(seen, 'box', None) is None:
            raise RuntimeError('axis_runner_page_unknown:' + name)
        return [int(value) for value in seen.box]

    def _word(self, context, image, name, *, floor=.9):
        seen = context.run_recognition(name, image)
        raw = getattr(seen, 'raw_detail', None) if seen is not None and getattr(seen, 'hit', False) is True else None
        words = raw.get('filtered') if type(raw) is dict else None
        if (type(words) is not list or len(words) != 1 or type(words[0]) is not dict
                or type(words[0].get('text')) is not str or raw.get('best') != words[0]
                or type(words[0].get('score')) not in (int, float)
                or not math.isfinite(words[0]['score']) or not floor <= words[0]['score'] <= 1):
            raise RuntimeError('axis_runner_word_unknown:' + name)
        return words[0]['text']

    def _require_page(self, context, image, page):
        if not self._hit(context, image, 'AXPage_' + page):
            raise RuntimeError('axis_runner_page_unknown:' + page)

    def match(self, frame, uid, roi, *, threshold=.88):
        x, y, width, height = roi
        best = None
        for template, tx, ty, size in self.templates[uid]:
            scores = cv2.matchTemplate(frame[y:y + height, x:x + width], template, cv2.TM_CCOEFF_NORMED)
            _, score, _, point = cv2.minMaxLoc(scores)
            box = [x + point[0] - tx, y + point[1] - ty, size, size]
            if score >= threshold and (best is None or score > best['score']):
                best = dict(unit_id=uid, score=float(score), box=box)
        return best

    @staticmethod
    def _score(frame, template, roi):
        x, y, width, height = roi
        if frame.shape[0] < y + height or frame.shape[1] < x + width:
            return None
        crop = frame[y:y + height, x:x + width]
        if crop.shape[0] < template.shape[0] or crop.shape[1] < template.shape[1]:
            return None
        return float(cv2.minMaxLoc(cv2.matchTemplate(crop, template, cv2.TM_CCOEFF_NORMED))[1])

    # ---- formation -----------------------------------------------------
    def read_formation(self, context, image):
        self._require_page(context, image, 'formation')
        members, boxes, occupied, unknown = [], [], 0, 0
        for index, roi in enumerate(self.formation['slots']):
            hits = [row for uid in self.team if (row := self.match(image, uid, roi))]
            empty_score = self._score(image, self.empty_template, roi)
            empty = empty_score is not None and empty_score >= self.empty_threshold
            if len(hits) > 1 or (hits and empty):
                raise RuntimeError('axis_runner_formation_ambiguous')
            if hits:
                occupied += 1
                members.append(hits[0]['unit_id'])
                boxes.append(hits[0]['box'])
            elif empty:
                members.append(None)
                boxes.append(None)
            else:
                # A member outside the planned team: clearing may remove it, but
                # its identity is unknown and it can never be reused.
                occupied += 1
                unknown += 1
                members.append(None)
                boxes.append(list(roi))
        chosen = [uid for uid in members if uid is not None]
        if len(set(chosen)) != len(chosen) or occupied != sum(1 for uid in members if uid is not None) + unknown:
            raise RuntimeError('axis_runner_formation_ambiguous')
        return dict(page='formation', unit_ids=members, boxes=boxes, member_count=occupied,
            unknown_count=unknown)

    def require_slots(self, detail, *, page):
        # The game fills the rightmost empty slot by itself, so the five characters
        # only have to match as a set: the axis keys steps and SET states by unit
        # id, never by formation slot.
        units = [uid for uid in (detail.get('unit_ids') or []) if uid is not None]
        if detail.get('member_count') != 5 or sorted(units) != sorted(self.slots):
            raise RuntimeError('axis_runner_team_mismatch:' + page)

    # ---- paused controls ----------------------------------------------
    def read_paused(self, context, image):
        self._require_page(context, image, 'paused')
        if self.paused_team_order is None:
            # First paused-menu read in this run: locate the five avatars and
            # prove a unique five-member set. Only that proven order is cached;
            # a failed lookup (exception/multiple/no match/set mismatch) leaves
            # the cache empty so the next read locates again.
            scale = self.paused['team_scale']
            frame = cv2.resize(image, None, fx=scale, fy=scale)
            located = []
            for index, roi in enumerate(self.paused['team_slots']):
                scaled = [int(round(value * scale)) for value in roi]
                matches = [row for uid in self.team if (row := self.match(frame, uid, scaled))]
                if len(matches) != 1:
                    raise RuntimeError('axis_runner_paused_portrait_unknown:' + str(index))
                located.append(matches[0]['unit_id'])
            if len(set(located)) != 5 or set(located) != set(self.slots):
                raise RuntimeError('axis_runner_paused_team_mismatch')
            # The placement is proven now; a later SET/AUTO/speed read failure
            # does not invalidate it, so keep this order for the rest of the run.
            self.paused_team_order = list(located)
        # Same run, later reads: reuse the measured slot→unit order without
        # resizing the frame, matching avatars or re-checking the member set.
        # The page guard above and every mutable control/clock read below still
        # run on the current paused image, so click confirmation stays authoritative.
        members = list(self.paused_team_order)
        badge_base = self.paused['set_badge']['roi']
        sets, slot_evidence = [], []
        for index in range(5):
            badge = self._score(image, self.paused_badge,
                [badge_base[0] + 116 * index, badge_base[1], badge_base[2], badge_base[3]])
            strip = image[286:346, 358 + 116 * index:363 + 116 * index]
            hsv = cv2.cvtColor(strip, cv2.COLOR_BGR2HSV)
            cyan = float(((hsv[:, :, 0] >= 75) & (hsv[:, :, 0] <= 105) & (hsv[:, :, 1] >= 70)
                          & (hsv[:, :, 2] >= 100)).mean())
            red = float(((((hsv[:, :, 0] <= 15) | (hsv[:, :, 0] >= 170)) & (hsv[:, :, 1] >= 70)
                          & (hsv[:, :, 2] >= 100))).mean())
            on = badge is not None and badge >= .85
            # The badge is the per-character 立即发动 (SET) marker. The border
            # glow colour follows the character/element and its sampled width
            # varies between frames (calibration ~0.71, live 2026-11-29 ~0.43),
            # so it is kept only as evidence: a missing badge means SET off, a
            # mid score stays unknown.
            sets.append(True if on else False if badge is not None and badge < .65 else None)
            slot_evidence.append(dict(badge=badge, cyan_border=cyan, red_border=red))
        if any(value is None for value in sets):
            raise RuntimeError('axis_runner_paused_set_unknown')
        auto = [value for value, template in self.paused_auto.items()
                if (score := self._score(image, template, self.paused['auto_on']['roi'])) is not None and score >= .9]
        speeds = [speed for speed in (1, 2, 4)
                  if self._hit(context, image, 'AXPausedSpeed' + str(speed))]
        if len(auto) != 1 or len(speeds) != 1:
            raise RuntimeError('axis_runner_paused_controls_unknown')
        # The battle countdown stays visible behind the paused menu and shows the
        # second the pause froze the battle on. It is read here as evidence only
        # (dimmed text, so an unreadable clock is None and never blocks the read).
        try:
            remaining = parse_clock(self._word(context, image, 'AXBattleClock'))
        except RuntimeError:
            remaining = None
        return dict(unit_ids=members, sets=sets, auto=auto[0], battle_speed=speeds[0], paused=True,
            remaining_seconds=remaining,
            same_frame=True, source='maa', slot_evidence=slot_evidence,
            frame_pixel_sha256=hashlib.sha256(image.tobytes()).hexdigest())

    # ---- live battle ---------------------------------------------------
    def read_battle(self, context, image):
        self._require_page(context, image, 'battle')
        if self._hit(context, image, 'AXPage_paused'):
            raise RuntimeError('axis_runner_battle_paused')
        members = []
        for index, roi in enumerate(self.battle['team_slots']):
            matches = [row for uid in self.team if (row := self.match(image, uid, roi, threshold=.86))]
            if len(matches) != 1:
                raise RuntimeError('axis_runner_battle_portrait_unknown:' + str(index))
            members.append(matches[0]['unit_id'])
        # The five characters only have to match as a set: the axis keys steps and
        # SET states by unit id, and the battle-time display order is measured from
        # this HUD read (the paused read must agree with it before the axis runs),
        # so a formation whose slot order differs from the saved axis is not a team
        # mismatch and no longer fails only after the battle has started.
        if len(set(members)) != 5 or set(members) != set(self.slots):
            raise RuntimeError('axis_runner_battle_team_mismatch')
        sets = []
        for index in range(5):
            roi = self.battle['badge_rois'][index]
            x, y, width, height = roi
            crop = image[y:y + height, x:x + width]
            score = max(float(cv2.minMaxLoc(cv2.matchTemplate(crop, template, cv2.TM_CCOEFF_NORMED))[1])
                        for template in self.badges)
            sets.append(True if score >= .88 else False if score < .65 else None)
        if any(value is None for value in sets):
            raise RuntimeError('axis_runner_battle_set_unknown')
        auto_hits = []
        for value, template in self.battle_auto.items():
            score = self._score(image, template, self.battle['auto_on']['roi'])
            if score is not None and score >= .9:
                auto_hits.append(value)
        if len(auto_hits) != 1:
            raise RuntimeError('axis_runner_battle_auto_unknown')
        remaining = parse_clock(self._word(context, image, 'AXBattleClock'))
        return dict(unit_ids=members, sets=sets, auto=auto_hits[0], remaining_seconds=remaining,
            paused=False, same_frame=True, source='maa',
            frame_pixel_sha256=hashlib.sha256(image.tobytes()).hexdigest())

    # ---- battle tick ---------------------------------------------------
    def _tp_reading(self, image, slot):
        """Fill boundary of one slot's UB gauge, plus its unclassifiable columns.

        The calibrated bar is a filled cyan segment anchored to its left edge
        followed by the dark neutral track, so the reading is the length of that
        leading segment. Every column is classified as filled, as empty track, or
        as unknown (neither colour): the unknown count is what lets the executor
        refuse a washed frame instead of reading it as a reset.
        """
        x, y, width, height = self.tp_bars[slot]
        crop = image[y:y + height, x:x + width]
        if crop.shape[0] != height or crop.shape[1] != width:
            raise RuntimeError('axis_runner_tick_frame_invalid')
        hsv = cv2.cvtColor(crop, cv2.COLOR_BGR2HSV)
        hue = hsv[:, :, 0].astype(int)
        saturation = hsv[:, :, 1].astype(int)
        filled = ((hue >= GAUGE_FILL_HUE_LOW) & (hue <= GAUGE_FILL_HUE_HIGH)
                  & (saturation >= GAUGE_FILL_SATURATION)
                  & (hsv[:, :, 2] >= GAUGE_FILL_VALUE))
        fill_columns = filled.mean(axis=0) > .5
        track_columns = saturation.mean(axis=0) <= GAUGE_TRACK_SATURATION
        unknown = int((~fill_columns & ~track_columns).sum())
        boundary = 0
        for column in range(width):
            if fill_columns[column]:
                boundary = column + 1
            elif column >= boundary:
                break
        return boundary / width, unknown

    def _clock_seconds(self, context, image):
        """Countdown seconds for the current frame; reuses a matching reading.

        The countdown is rendered inside a light pill while the ROI margin shows
        the animated battle scene, so the reading is compared on the inner band
        with normalized cross-correlation: brightness changes from the scene do
        not matter, while a different countdown never correlates. A single OCR
        is still used whenever the correlation is below the threshold, and an
        unreadable clock still yields None (nothing is cached on failure).
        """
        x, y, width, height = self.clock_read_roi
        if (width <= 0 or height <= 0 or image.shape[0] < y + height
                or image.shape[1] < x + width):
            return None
        gray = cv2.cvtColor(image[y:y + height, x:x + width], cv2.COLOR_BGR2GRAY)
        cached = self.clock_read
        if cached is not None and _clock_correlation(cached[0], gray) >= CLOCK_MATCH_NCC:
            self.clock_hits += 1
            return cached[1]
        self.clock_misses += 1
        try:
            remaining = parse_clock(self._word(context, image, 'AXBattleClock'))
        except RuntimeError:
            return None
        self.clock_read = (gray, remaining)
        return remaining

    def _fresh_clock_seconds(self, context, image):
        """Countdown for this exact frame with the NCC cache bypassed.

        A candidate release frame is the one moment the cached reading must not
        be trusted: the cut-in flash can change the clock crop exactly when the
        TP gauge resets, so the release's second is re-OCR'd on the same frame.
        The cache still accepts the fresh reading afterwards.
        """
        x, y, width, height = self.clock_read_roi
        if (width <= 0 or height <= 0 or image.shape[0] < y + height
                or image.shape[1] < x + width):
            return None
        gray = cv2.cvtColor(image[y:y + height, x:x + width], cv2.COLOR_BGR2GRAY)
        self.clock_misses += 1
        self.clock_fresh_reads += 1
        try:
            remaining = parse_clock(self._word(context, image, 'AXBattleClock'))
        except RuntimeError:
            return None
        self.clock_read = (gray, remaining)
        return remaining

    def _damage_counter(self, context, image):
        """Parse 伤害合计 from one already available frame; unreadable/odd stays None.

        Kept as a single-frame parsing helper used only by the read-only
        ``pause_damage`` recognition mode on the saved 01 frame after 01暂停 has
        confirmed AXPage_paused. ``read_tick`` never calls it and the counter is
        never read before the pause click (see ``_read_paused_damage``).
        """
        try:
            word = self._word(context, image, 'AXBattleDamage')
        except RuntimeError:
            return None
        if DAMAGE.fullmatch(word) is None:
            return None
        return int(word)

    def read_tick(self, context, image):
        """One battle read: clock, per-slot tappable UB, AUTO, or battle end.

        A momentarily unreadable clock, gauge or AUTO switch is returned as an
        unconfirmed field instead of failing the node: in the owner-bound path a
        failed nested node blocks the borrowed context for the whole run. The
        battle page label is matched locally (see ``_battle_page``); only the
        result-page check still uses a nested recognition.
        """
        if self._battle_page(image):
            remaining = self._clock_seconds(context, image)
            # The battle tick never reads 伤害合计: 01暂停 reads AXBattleDamage
            # only after the pause is confirmed, from the frozen paused frame.
            # Every tick leaves the damage unread (None).
            damage = None
            ready, evidence, unknown = [], [], []
            for slot in range(5):
                fraction, unsure = self._tp_reading(image, slot)
                if fraction >= self.tp_ready:
                    ready.append(True)
                elif fraction <= self.tp_idle:
                    ready.append(False)
                else:
                    ready.append(None)
                evidence.append(round(fraction, 3))
                unknown.append(unsure)
            auto = [value for value, template in self.battle_auto.items()
                    if (score := self._score(image, template, self.battle['auto_on']['roi']))
                    is not None and score >= .9]
            # A washed frame is not a gauge reading: the columns lost their colour
            # instead of being emptied, so neither the boundary nor the baseline
            # may be taken from it.
            trusted = max(unknown) <= GAUGE_UNKNOWN_COLUMNS
            previous_gauges = self.tick_gauges
            if trusted:
                self.tick_gauges = evidence
            drops = []
            if trusted and previous_gauges is not None:
                drops = [slot for slot, (before, after) in enumerate(zip(previous_gauges, evidence))
                         if _gauge_released(after, before)]
            drop_slot = drops[0] if drops else None
            clock_fresh = False
            if drop_slot is not None:
                refreshed = self._fresh_clock_seconds(context, image)
                if refreshed is not None:
                    remaining, clock_fresh = refreshed, True
            if remaining == PAUSE_AT_SECONDS:
                # This is the exact frame (same clock OCR) that identified 01.
                # Keep an in-memory copy only: no OCR here, no disk write, no
                # current/new frame read later. 01暂停 reads this copy after the
                # pause is confirmed, through the read-only AXPauseDamage mode.
                self.pause_frame = image.copy()
                self.pause_frame_sha256 = hashlib.sha256(
                    self.pause_frame.tobytes()).hexdigest()
            return dict(page='battle', paused=False, result=False, remaining_seconds=remaining,
                damage=damage, ub_ready=ready, ub_fractions=evidence, ub_unknown=unknown,
                gauges_trusted=trusted, auto=auto[0] if len(auto) == 1 else None,
                clock_fresh=clock_fresh, drop_slot=drop_slot, drop_slots=drops,
                same_frame=True, source='maa',
                frame_pixel_sha256=hashlib.sha256(image.tobytes()).hexdigest())
        self.tick_gauges = None
        if (self._hit(context, image, 'AXPage_result') or
                (self.request['start_scene'] == START_SCENE_CLAN_FORMAL
                 and self._hit(context, image, 'AXPage_result_reward'))):
            return dict(page='result', paused=False, result=True, damage=None, same_frame=True,
                source='maa', frame_pixel_sha256=hashlib.sha256(image.tobytes()).hexdigest())
        if self._hit(context, image, 'AXResultTitleWin'):
            # A defeated boss shows WIN! (or LOSE! on a wipe) while the HUD is
            # already gone. The RESULT page is still ahead: report a distinct
            # battle-ending transition, never result=True before AXPage_result.
            return dict(page=TICK_PAGE_ENDING, paused=False, result=False, damage=None,
                same_frame=True, source='maa',
                frame_pixel_sha256=hashlib.sha256(image.tobytes()).hexdigest())
        return dict(page='unknown', paused=False, result=False, damage=None, same_frame=True,
            source='maa', frame_pixel_sha256=hashlib.sha256(image.tobytes()).hexdigest())

    def _require_clear_result(self, context, image):
        self._require_page(context, image, 'result')
        # A missing receipt is not a negative observation. Even a partial
        # reward (title only) must prevent reading or advancing the result.
        title = context.run_recognition('AXRewardLabel_0', image)
        if getattr(title, 'hit', None) is not False:
            raise RuntimeError('axis_runner_result_reward_unverified')
        if (self.request['start_scene'] == START_SCENE_CLAN_FORMAL
                and not any(self._hit(context, image, name) for name in
                            ('AXResultTitleResult', 'AXResultTitleWin', 'AXResultDamage'))):
            raise RuntimeError('axis_runner_result_unverified')

    def read_result(self, context, image):
        """Read the result page. Unreadable fields degrade to unconfirmed."""
        self._require_clear_result(context, image)
        detail = dict(page='result', title=None, victory=None, damage=None, score=None,
            ratio=None, unconfirmed=[], same_frame=True, source='maa',
            frame_pixel_sha256=hashlib.sha256(image.tobytes()).hexdigest())
        words = {}
        for key, marker in RESULT_FIELDS.items():
            try:
                words[key] = self._word(context, image, marker['node'], floor=marker['floor'])
            except RuntimeError:
                words[key] = None
        win = words['title_win']
        if win is not None:
            text = win.replace('！', '!')
            detail['title'] = text
            upper = text.upper()
            detail['victory'] = (True if upper.startswith('WIN')
                                 else False if upper.startswith('LOSE') else None)
        elif words['title_result'] is not None:
            # "RESULT" is the ending without a victory banner; it is not a defeat call.
            detail['title'] = words['title_result']
        else:
            detail['unconfirmed'].append('title')
        for key, cast in (('damage', int), ('score', int)):
            if words[key] is None:
                detail['unconfirmed'].append(key)
            else:
                detail[key] = cast(words[key])
        if words['ratio'] is None:
            detail['unconfirmed'].append('ratio')
        else:
            detail['ratio'] = words['ratio']
        return detail

    # ---- recognition dispatch -----------------------------------------
    def analyze(self, context, argv):
        try:
            params = argv.custom_recognition_param
            params = json.loads(params) if isinstance(params, str) else dict(params or {})
            if params.get('mode') == 'pause_damage':
                # 01暂停 的伤害合计：只 OCR read_tick 在识别到 01 的那一帧
                # 留下的内存副本，不读取暂停后的当前画面。只读，不发送输入。
                if context.tasker.stopping or self.pause_frame is None:
                    return None
                context = same_frame_context(context, self.pause_frame)
                damage = self._damage_counter(context, self.pause_frame)
                if damage is None or context.tasker.stopping:
                    return None
                return self.AnalyzeResult(box=[0, 0, 1, 1], detail=dict(damage=damage))
            if context.tasker.stopping or argv.image is None or argv.image.shape != HUD:
                return None
            context = same_frame_context(context, argv.image)
            mode = params.get('mode')
            image = argv.image
            if mode in ('read', 'edit', 'start'):
                detail = self.read_formation(context, image)
                target = [0, 0, 1, 1]
                if mode == 'edit':
                    target = self._edit_target(context, image, detail, params)
                    if target is None:
                        return None
                elif mode == 'start':
                    self.require_slots(detail, page='formation')
                    target = self._box(context, image, 'AXActionLabel_start')
                return None if context.tasker.stopping else self.AnalyzeResult(box=target, detail=detail)
            if mode == 'scroll':
                if params.get('page') != 'formation':
                    return None
                self._require_page(context, image, params['page'])
                return None if context.tasker.stopping else self.AnalyzeResult(
                    box=[0, 0, 1, 1], detail=dict(page='formation'))
            if mode == 'action':
                name = params.get('action_name')
                pages = {'challenge': 'boss_detail', 'cancel': 'formation', 'abandon': 'paused',
                         'abandon_confirm': 'abandon', 'character_detail_confirm': 'character_detail',
                         'extension_skip': 'extension', 'support_confirm': 'support_confirm',
                         'formal_confirm': 'formal_confirm', 'carry_confirm': 'carry_confirm'}
                if name not in pages:
                    return None
                self._require_page(context, image, pages[name])
                box = self._box(context, image, 'AXActionLabel_' + name)
                target = [box[0] + box[2] // 2, box[1] + box[3] // 2, 1, 1]
                return None if context.tasker.stopping else self.AnalyzeResult(
                    box=target, detail=dict(page=pages[name], action=name))
            if mode == 'opening_read':
                state = self.read_paused(context, image)
                expected = {key: params[key] for key in ('unit_ids', 'sets', 'auto', 'battle_speed') if key in params}
                if any(state[key] != value for key, value in expected.items()):
                    return None
                return None if context.tasker.stopping else self.AnalyzeResult(box=[0, 0, 1, 1], detail=state)
            if mode in ('opening_auto', 'opening_set', 'opening_speed', 'opening_resume'):
                state = self.read_paused(context, image)
                controls = self.paused['controls']
                if any(state[key] != params[key] for key in ('unit_ids', 'sets', 'auto', 'battle_speed')
                       if key in params):
                    return None
                target = [0, 0, 1, 1]
                if mode == 'opening_auto':
                    if (type(params.get('previous')) is not bool or type(params.get('desired')) is not bool
                            or params['previous'] is params['desired'] or state['auto'] is not params['previous']):
                        return None
                    target = controls['auto']
                elif mode == 'opening_set':
                    slot = params.get('slot')
                    if (type(slot) is not int or not 0 <= slot < 5 or type(params.get('previous')) is not bool
                            or type(params.get('desired')) is not bool or params['previous'] is params['desired']
                            or state['sets'][slot] is not params['previous']):
                        return None
                    target = [controls['set_slot_base'][0] + 116 * slot, controls['set_slot_base'][1], 6, 6]
                elif mode == 'opening_speed':
                    target = controls['speed']
                else:
                    target = controls['resume']
                return None if context.tasker.stopping else self.AnalyzeResult(box=list(target), detail=state)
            if mode == 'battle_read':
                state = self.read_battle(context, image)
                expected = {key: params[key] for key in ('unit_ids', 'sets', 'auto') if key in params}
                if any(state[key] != value for key, value in expected.items()):
                    return None
                return None if context.tasker.stopping else self.AnalyzeResult(box=[0, 0, 1, 1], detail=state)
            if mode == 'tick':
                state = self.read_tick(context, image)
                return None if context.tasker.stopping else self.AnalyzeResult(
                    box=[0, 0, 1, 1], detail=state)
            if mode == 'result_clear':
                self._require_clear_result(context, image)
                return None if context.tasker.stopping else self.AnalyzeResult(
                    box=[0, 0, 1, 1], detail=dict(page='result_clear'))
            if mode == 'result_read':
                detail = self.read_result(context, image)
                return None if context.tasker.stopping else self.AnalyzeResult(box=[0, 0, 1, 1], detail=detail)
            return None
        except Exception as exc:
            self.last_error = str(exc) or type(exc).__name__
            return None

    def _edit_target(self, context, image, detail, params):
        action = params.get('action')
        if action == 'clear':
            if detail['member_count'] != params.get('count') or not detail['member_count']:
                return None
            box = next(box for box in reversed(detail['boxes']) if box)
            return [box[0] + box[2] // 2, box[1] + box[3] // 2, 1, 1]
        if action == 'add':
            uid = params.get('unit_id')
            if uid not in self.team or uid in detail['unit_ids'] or detail['member_count'] >= 5:
                return None
            hits = [(row, roi) for roi in self.formation['candidates']
                    if (row := self.match(image, uid, roi))]
            if len(hits) != 1:
                return None
            box, roi = hits[0][0]['box'], hits[0][1]
            point = [box[0] + box[2] // 2, box[1] + box[3] // 2, 1, 1]
            # The scan found the avatar fully visible, but the list still settles by
            # a few pixels between that frame and this click frame, so the box can
            # end up a few px outside the scan ROI. Only the click point has to be
            # on the card: 2026-11-29 01:39 live stop refused the ⑤ add although
            # the matched box was only 3 px above the ROI top (its centre was well
            # inside the visible card), and the node's three recognition retries
            # failed with the box still there.
            if not (roi[0] <= point[0] < roi[0] + roi[2]
                    and roi[1] <= point[1] < roi[1] + roi[3]):
                return None
            return point
        return None


def _stop_notice(reason, readback=None):
    """Short player-facing notice for a battle that was left paused."""
    if reason.startswith('axis_runner_no_executable_steps'):
        return '按本次返时后的实际目标换算，轴里没有任何可执行的步骤，本次未发出任何输入。请把返时时间调大或调整轴后再试。'
    if reason.startswith('axis_runner_battle_seconds_start_page_invalid'):
        return '返时刀本次未开始：返时模式必须从队伍编组页开始。请在游戏内手动选好“使用延长时间”并停在编队页后重试，本次未发出任何输入。'
    if reason.startswith('axis_runner_battle_seconds_invalid'):
        return '返时时间设置无效：只有公会战正式战与模拟战可以填写 6 到 90 秒的返时时间，训练模式固定 90 秒。本次未发出任何输入。'
    if reason == 'axis_runner_return_ticket_mismatch':
        return '本次选择了返时刀，游戏却提示消耗挑战次数。已停止，未点击确认，请核对返还时间。'
    if reason == 'axis_runner_carry_time_unverified':
        return '仅支持 90 秒普通刀。检测到返还时间确认框，程序已停止，未确认使用返还时间。'
    if reason == 'axis_runner_manual_start_timeout':
        return '等待手动确认超时（训练编队页手动开战）。请核对游戏画面；程序不会重试。'
    if reason == 'axis_runner_training_formal_dialog':
        return '训练模式出现正式挑战确认框，已停止。请取消该次挑战。'
    if reason.startswith('axis_runner_team_recognition_failed'):
        return '编队选人时无法识别角色，已停止，请手动核对游戏画面后处理。'
    if reason.startswith('axis_runner_miss:ub_release:'):
        parts = reason.split(':')
        return ('未确认第 ' + (parts[2] if len(parts) > 2 else '?')
            + ' 秒的 UB 发动，请检查 AUTO／SET 与 TP 状态后手动处理。')
    if reason.startswith('axis_runner_miss:passed_second'):
        return '错过了目标秒，请核对轴后手动处理。'
    if reason.startswith('axis_runner_opening_readback_mismatch'):
        words = readback_words(readback)
        return ('读取暂停菜单后与预期不一致'
            + ('（' + words + '）' if words else '') + '，请手动核对并处理。')
    if reason.startswith('axis_runner_battle_speed_unsupported'):
        return '战斗内倍速超出了可逐秒执行的范围，请手动核对后处理。'
    if reason.startswith('axis_runner_pause_unverified'):
        return '未能及时确认暂停，请核对当前画面，必要时手动暂停。'
    if reason == 'axis_runner_tick_page_unknown':
        return '未能确认当前是战斗 HUD 页面，请手动暂停并核对画面。'
    if reason == 'axis_runner_tick_clock_auto_unknown':
        return '战斗 HUD 的剩余秒数和 AUTO 状态读不到，请手动暂停并核对画面。'
    if reason == 'axis_runner_tick_clock_unknown':
        return '战斗 HUD 的剩余秒数读不到，请手动暂停并核对画面。'
    if reason == 'axis_runner_tick_auto_unknown':
        return '战斗 HUD 的 AUTO 状态读不到，请手动暂停并核对画面。'
    if reason.startswith('axis_runner_tick_'):
        return '战斗画面读取不明，请手动暂停并核对画面。'
    return '执行过程中停止，请手动核对并处理。'


HUD_TICK_PAGE_UNKNOWN = 'axis_runner_tick_page_unknown'
HUD_TICK_CLOCK_UNKNOWN = 'axis_runner_tick_clock_unknown'
HUD_TICK_AUTO_UNKNOWN = 'axis_runner_tick_auto_unknown'
HUD_TICK_CLOCK_AUTO_UNKNOWN = 'axis_runner_tick_clock_auto_unknown'
# The calibrated WIN!/LOSE! title is visible during the battle-ending animation
# before AXPage_result appears. That transition has already left the HUD, so it
# must hand off to wait_result instead of counting as an unreadable HUD tick.
TICK_PAGE_ENDING = 'ending'


def _hud_tick_problem(tick):
    """Name the exact HUD part that made one battle tick unusable.

    A page miss is kept separate from a clock or AUTO miss: the former means
    the frame is not a readable battle HUD, while the latter two mean the page
    was present but a required field was not.  The returned list is also the
    evidence vocabulary shared with the player log and feedback exporter.
    """
    if not isinstance(tick, dict) or tick.get('page') != 'battle':
        return HUD_TICK_PAGE_UNKNOWN, ['page']
    missing = []
    if tick.get('remaining_seconds') is None:
        missing.append('clock')
    if tick.get('auto') is None:
        missing.append('auto')
    if not missing:
        # This helper is called only for a tick the poll loop rejected.  Keep an
        # unexpected detail shape fail-closed and name the ambiguity directly.
        return HUD_TICK_PAGE_UNKNOWN, ['page']
    if len(missing) == 2:
        return HUD_TICK_CLOCK_AUTO_UNKNOWN, missing
    return (HUD_TICK_CLOCK_UNKNOWN if missing == ['clock'] else HUD_TICK_AUTO_UNKNOWN), missing


def _hud_problem_words(reason):
    """Log wording that follows '连续 N 次' for one specific HUD failure."""
    return {
        HUD_TICK_PAGE_UNKNOWN: '无法确认当前是战斗 HUD 页面',
        HUD_TICK_CLOCK_UNKNOWN: '无法读取战斗 HUD 的剩余秒数',
        HUD_TICK_AUTO_UNKNOWN: '无法读取战斗 HUD 的 AUTO 状态',
        HUD_TICK_CLOCK_AUTO_UNKNOWN: '无法读取战斗 HUD 的剩余秒数和 AUTO 状态',
    }.get(reason, '无法读取战斗 HUD')


def _readback_mismatch(expected, actual):
    """Fields whose paused readback disagrees; None when everything matched."""
    fields = {key: dict(expected=value, actual=actual.get(key))
              for key, value in expected.items() if actual.get(key) != value}
    if not fields:
        return None
    return dict(expected=dict(expected),
        actual={key: actual.get(key) for key in expected}, fields=fields)


class AxisBattleFinished(RuntimeError):
    """The battle reached its ending animation or result before the requested end."""

    def __init__(self, tick, *, step=None):
        super().__init__('axis_runner_battle_finished_early')
        self.tick = tick
        self.step = step


class NativeAxisRunner:
    def __init__(self, tasker, directory, request, calibration):
        self.tasker = tasker
        self.directory = Path(directory)
        self.directory.mkdir(parents=True, exist_ok=True)
        self.request = request
        self.calibration = calibration
        # 结束设置 for this run only: where the task ends after the axis / battle.
        self.end_mode = request['end_mode']
        # 开始设置 for this run only: the starting page and the scene to verify.
        self.start_page = request['start_page']
        self.start_scene = request['start_scene']
        # 返时刀 for this run only: return_mode records whether the 返时 field
        # was explicitly filled (including 130/1:30, T=90). An unfilled field is
        # the ordinary run. The uniform shift is offset = 90 - T; an explicit
        # 130 is return mode with offset 0 and no skipped rows.
        self.battle_seconds = request.get('battle_seconds', 90)
        if (type(self.battle_seconds) is int
                and MIN_BATTLE_SECONDS <= self.battle_seconds <= MAX_BATTLE_SECONDS):
            self.offset = 90 - self.battle_seconds
        else:
            self.offset = 0
        self.return_mode = request.get('return_mode') is True
        self._training_detail_verified = False
        self.characters = None
        # TP bar thresholds: "a bar reads empty" identifies a release/dim frame,
        # "a bar reads full" proves the gauge had a UB to release.
        self.tp_idle = float(calibration['pages']['battle']['ub']['idle_fraction'])
        self.tp_ready = float(calibration['pages']['battle']['ub']['ready_fraction'])
        self.sequence = 0
        self.inputs = []
        # 同场菜单点击位置：只有首次 AXOpenMenu 点击被证实成功且取得
        # 实际点击点后才缓存，仅保存在本 runner 实例内存中，每场重新识别。
        self.menu_click_point = None
        self._menu_click_direct = False
        self.battle_start = 'not_sent'
        # A sent or unknown transition stays pending across wrapped exceptions.
        # Error handlers may observe the page but must not send another input.
        self._pending_transition = None
        self._result_reward_attempted = False
        # Stage 2: executing the saved axis inside the battle.
        self.current_auto = None
        self.current_sets = {}
        self.current_remaining = None
        self.current_pending = None
        self.axis_rows = []
        self.axis_evidence = None
        self.set_actions = []
        self.tick_count = 0
        self.tick_times = []
        self.tick_clocks = []
        self.read_failures = 0
        self.read_failure_ticks = []
        self.last_tick_task = None
        # Paused-menu speed observed at each battle-time step; the game can change
        # it by itself, so it is evidence rather than a hidden hard requirement.
        self.speed_reads = []
        self.noted_speed = None
        # Set when a paused readback disagrees with the expected controls.
        self.readback_failure = None
        # Last UB-gauge reading per display slot; a sharp drop is a UB release.
        self.last_gauge = [None] * 5
        # Same-frame drops of other slots seen while an earlier row was monitored;
        # the later same-second row consumes its own record even though its first
        # tick can no longer show the drop.
        self.pending_drops = {}
        # Display order measured from the game for this run (battle HUD order); the
        # axis maps every gauge slot through it instead of the saved slot order.
        self.axis_display = []
        self.monitor_trace = []
        self.early_releases = []
        self.late_releases = []
        self.unconfirmed_steps = []
        self.state_skips = []
        self.release_evidence = []
        self.artifact_evidence = []
        self.hud_artifacts = 0
        # Kept for the run report's frozen key set; a release hidden behind an
        # overlay is recovered by the normal boundary comparison instead.
        self.dim_releases = []
        self.last_frame_gauges = None
        self.last_clock = None
        self.axis_total = 0
        # Last paused readback applied for one axis row; only used for player logs.
        self.last_applied = None

    # ---- player-facing progress words (display only, never decisions) ----
    def _unit_name(self, unit_id):
        for row in self.request['units']:
            if row['unit_id'] == unit_id:
                return row['name']
        return '未知角色'

    def _unit_slot(self, unit_id):
        units = units_of(self.request)
        return SLOT_MARKS[units.index(unit_id)] if unit_id in units else '?'

    def _display_sets(self, flags):
        """The ⑤④③②① ○／× pattern in display order."""
        return '⑤④③②① ' + ''.join('○' if flag else '×' for flag in flags)

    def _state_words(self, auto, flags):
        """One absolute state in player words: SET pattern plus AUTO."""
        return self._display_sets(list(flags)) + '，AUTO ' + ('开' if auto else '关')

    def _action_words(self, actions):
        """Paused-control changes in player words; unknown controls stay implied."""
        words = []
        for action in actions or ():
            control = action.get('control')
            if control == 'auto':
                words.append('AUTO ' + ('打开' if action.get('target') else '关闭'))
            elif control == 'set':
                words.append(self._unit_slot(action.get('unit_id')) + '号位 SET '
                    + ('打开' if action.get('target') else '关闭'))
            elif control == 'speed':
                words.append('倍速 ' + str(action.get('previous')) + '→'
                    + str(action.get('target')))
        return '、'.join(words)

    def _step_label(self, row):
        return '[' + str(row.get('index', 0) + 1) + '/' + str(self.axis_total) + '] '

    @staticmethod
    def _clock_words(seconds):
        """A countdown in the HUD's m:ss form, used only for return-mode words."""
        return str(seconds // 60) + ':' + str(seconds % 60).zfill(2)

    def _target_words(self, row):
        """The target second in words: T=90 keeps '第 N 秒'; return mode names both."""
        actual = row['remaining_seconds']
        source = row.get('source_remaining_seconds')
        if self.return_mode and type(source) is int:
            return ('原 ' + self._clock_words(source) + ' → 本次 '
                + self._clock_words(actual))
        return '第 ' + str(actual) + ' 秒'

    def _source_fields(self, row):
        """Evidence fields naming the saved axis target; return mode only."""
        source = row.get('source_remaining_seconds')
        if self.return_mode and type(source) is int:
            return dict(source_remaining_seconds=source)
        return {}

    def _step_words(self, row):
        """The row being waited for: recorded second plus character or 跳秒."""
        if row['unit_id'] == DELAY_UNIT_ID:
            return self._target_words(row) + ' 跳秒 ' + str(row['delay_ms']) + 'ms'
        return (self._target_words(row) + ' 角色「'
            + self._unit_name(row['unit_id']) + '」UB')

    def _done_words(self, row):
        if row['unit_id'] == DELAY_UNIT_ID:
            return self._target_words(row) + ' 跳秒已到点'
        return (self._target_words(row) + '「'
            + self._unit_name(row['unit_id']) + '」UB 已确认发动')

    def _live_clock_words(self):
        """The battle clock read right now, so the log can be compared with the HUD.

        A step line names the axis target ("第 67 秒"); this live reading shows
        where the battle is at that moment (e.g. "剩余 86 秒"). The value is the
        clock of the last battle tick (the resume read after a state apply), so no
        extra frame is consumed here. An unreadable clock is reported as such.
        """
        if self.current_remaining is None:
            return '计时未读到'
        return '剩余 ' + str(self.current_remaining) + ' 秒'

    def _recognition_words(self, detail):
        """Player words for the last character-recognition failure."""
        detail = str(detail or '')
        if detail.startswith('axis_runner_formation_ambiguous'):
            return '队伍站位里的角色识别到多个候选或成员身份不明'
        if detail.startswith('axis_runner_page_unknown'):
            return '当前画面不是可识别的队伍编组页'
        if detail.startswith('axis_runner_word_unknown'):
            return '编队页文字无法识别'
        if detail.startswith('axis_runner_tick_frame_invalid'):
            return '编队读取的画面尺寸不正确'
        return ('识别详情：' + detail) if detail else '未取得识别详情'

    def checkpoint(self):
        native._check_receipt(self.tasker)

    def _check_stop(self):
        """Raise when the owner stopped; wait() manages its own deadline."""
        native._check_receipt(self.tasker, deadline=False)

    def configure(self):
        nodes = build_pipeline(self.calibration)
        if self.start_scene == START_SCENE_CLAN_SIMULATION:
            nodes['AXActionLabel_start']['expected'] = SIMULATION_START_LABEL
            ocr_texts.remember_evidence('AXActionLabel_start', 'clan_battle.start_simulation',
                                        catalog=_catalog())
        else:
            nodes['AXActionLabel_start']['expected'] = nodes['AXTrainingStart']['expected']
            _, key, params = _marker_expected(self.calibration['actions']['start']['label'])
            if key is not None:
                ocr_texts.remember_evidence('AXActionLabel_start', key, params=params,
                                            catalog=_catalog())
        if self.tasker.resource.override_pipeline(nodes) is False:
            rejected = [name for name in nodes
                        if self.tasker.resource.override_pipeline({name: nodes[name]}) is False]
            raise RuntimeError('axis_runner_switch_pipeline_rejected:' + ','.join(rejected[:6]))
        self.characters = AxisCharacters(self.request, self.calibration)
        resource = getattr(self.tasker, '_resource_holder', None) or self.tasker.resource
        if not resource.register_custom_recognition('AxisCharacters', self.characters):
            raise RuntimeError('axis_runner_character_callback_registration_failed')

    def run(self, node, *, click=False, record=True, tolerate_failure=False):
        self.checkpoint()
        starting = click and node == 'AXStartBattle'
        if starting:
            if not self._can_send_start():
                raise RuntimeError('axis_runner_manual_start_required')
            self.battle_start = 'unknown'
        if (click and node == 'AXOpenMenu' and self.menu_click_point is not None
                and not self._menu_click_direct):
            # A cached point is only usable with the direct node installed.
            if not self._install_menu_click_override(self.menu_click_point):
                self.menu_click_point = None
        try:
            result = native.run(self.tasker, node, reset_hits=((node,) if click else ()),
                tolerate_failure=tolerate_failure)
        except native.NativeInputNotSent:
            if starting:
                self.battle_start = 'not_sent'
            raise
        if record or click:
            self.save_receipt(node, result)
        if result['native_ok'] is not True and tolerate_failure:
            # A failed tolerated dispatch is not proof that no input was sent: a
            # swallowed click and a missing detail both return a failure receipt.
            # Retrying is only allowed when this dispatch's own receipt proves the
            # single guarded node failed before any action; every other outcome is
            # unknown and the caller has to read the page instead of re-clicking.
            if _guarded_no_input(result, node):
                raise native.NativeInputNotSent(result, 'axis_runner_node_not_sent')
            raise RuntimeError('axis_runner_input_outcome_unknown:' + node)
        if click:
            try:
                native.require_native_input(result, (node,))
            except native.NativeInputNotSent:
                if starting:
                    self.battle_start = 'not_sent'
                raise
            self.inputs.append(node)
            if starting:
                self.battle_start = 'sent'
        if result['native_ok'] is not True:
            raise RuntimeError('axis_runner_page_unknown:' + node)
        if click and node == 'AXOpenMenu' and not self._menu_click_direct:
            # First proven menu click: reuse its actual click point for the rest
            # of this run. Only an accepted in-place override counts as cached.
            self._cache_menu_click(result)
        return result

    def _menu_point_from_receipt(self, receipt):
        """The actual clicked point of one successful AXOpenMenu receipt, if provable."""
        if type(receipt) is not dict or type(receipt.get('nodes')) is not list:
            return None
        points = []
        for entry in receipt['nodes']:
            if type(entry) is not dict or entry.get('name') != 'AXOpenMenu':
                continue
            action = entry.get('action')
            if (type(action) is not dict or action.get('name') != 'AXOpenMenu'
                    or action.get('success') is not True):
                continue
            raw = action.get('raw')
            point = raw.get('point') if type(raw) is dict else None
            if (type(point) in (list, tuple) and len(point) == 2
                    and all(type(value) is int for value in point)):
                points.append([point[0], point[1]])
        if len(points) != 1:
            return None
        x, y = points[0]
        if not (0 <= x < 1280 and 0 <= y < 720):
            return None
        return [x, y]

    def _direct_menu_node(self, point):
        """The cached-point DirectHit node: same single guarded Click, no recognition."""
        return dict(recognition='DirectHit', action='Click',
            target=[point[0], point[1], 1, 1], next=[], max_hit=1, timeout=5000,
            pre_delay=0, post_delay=300)

    def _install_menu_click_override(self, point):
        """Replace AXOpenMenu with the cached-point DirectHit node for this run.

        The override is in place only when the resource accepts it. A rejected
        or unavailable override leaves the protected AXOpenMenu node untouched
        and reports no cache.
        """
        if (type(point) not in (list, tuple) or len(point) != 2
                or any(type(value) is not int for value in point)):
            return False
        x, y = point
        if not (0 <= x < 1280 and 0 <= y < 720):
            return False
        override = getattr(self.tasker.resource, 'override_pipeline', None)
        if not callable(override):
            return False
        try:
            applied = override({'AXOpenMenu': self._direct_menu_node(point)})
        except Exception:
            return False
        if not applied:
            return False
        self.menu_click_point = [x, y]
        self._menu_click_direct = True
        return True

    def _cache_menu_click(self, receipt):
        """Cache the first proven AXOpenMenu click point in memory for this runner."""
        if self._menu_click_direct:
            return False
        point = self._menu_point_from_receipt(receipt)
        if point is None:
            return False
        return self._install_menu_click_override(point)

    def _click_transition(self, node, **kwargs):
        """Only a proven pre-dispatch miss allows another click before readback."""
        self._pending_transition = node
        try:
            self.run(node, click=True, **kwargs)
        except native.NativeInputNotSent:
            self._pending_transition = None
            raise

    def save_receipt(self, node, result):
        self.sequence += 1
        stem = self.directory / f'{self.sequence:03d}-{node}'
        stem.with_suffix('.json').write_text(json.dumps(result, ensure_ascii=False, indent=2),
            encoding='utf-8')
        frame = self.tasker.controller.cached_image
        if frame is not None:
            native.write_png(stem.with_suffix('.png'), frame)
        return stem

    def save_frame(self, label, detail=None):
        """One frame plus optional detail without a native task receipt."""
        self.sequence += 1
        stem = self.directory / f'{self.sequence:03d}-{label}'
        if detail is not None:
            stem.with_suffix('.json').write_text(
                json.dumps(detail, ensure_ascii=False, indent=2), encoding='utf-8')
        frame = self.tasker.controller.cached_image
        if frame is not None:
            native.write_png(stem.with_suffix('.png'), frame)
        return stem

    def choose(self, names, *, timeout=10000):
        deadline = min(time.monotonic() + timeout / 1000, native.RUN_DEADLINE.get())
        nodes = {'AXChoose': dict(recognition='DirectHit', action='DoNothing', next=names + ['AXUnknown'],
            timeout=timeout, pre_delay=0, post_delay=0),
            'AXUnknown': dict(recognition='DirectHit', action='DoNothing', next=[], pre_delay=0, post_delay=0)}
        try:
            # A rejected override can leave the previous candidate list active.
            if self.tasker.resource.override_pipeline(nodes) is False:
                return 'AXUnknown'
            result = self.run('AXChoose', tolerate_failure=True)
        except AxisBattleFinished:
            raise
        except RuntimeError:
            return 'AXUnknown'
        receipts = result.get('nodes')
        if not receipts or time.monotonic() >= deadline:
            return 'AXUnknown'
        page = receipts[-1]
        if not isinstance(page, dict) or page.get('completed') is not True:
            return 'AXUnknown'
        hit = page.get('name')
        return hit if hit in names else 'AXUnknown'

    def wait(self, names, *, seconds=30):
        end = min(time.monotonic() + seconds, native.RUN_DEADLINE.get())
        token = native.RUN_DEADLINE.set(end)
        try:
            while time.monotonic() < end:
                # choose() swallows a RuntimeError from a stopped owner and returns
                # AXUnknown. Check the boundary too: pressing 停止 during a wait
                # must leave this loop promptly, otherwise MaaTasker.Stop blocks
                # on the callback and the GUI reports 停止任务失败.
                self._check_stop()
                hit = self.choose(names)
                self._check_stop()
                if time.monotonic() >= end:
                    break
                if hit in names:
                    return hit
                time.sleep(max(0, min(.3, end - time.monotonic())))
            raise RuntimeError('axis_runner_page_timeout:' + ','.join(names))
        finally:
            native.RUN_DEADLINE.reset(token)

    def clan_start(self):
        """True when the start page is the guild-battle boss detail page.

        The guild-battle page shows 行会模式; the training-ground page does not.
        Two reads absorb a transient OCR miss (still read-only), and a read
        failure stays on the training-ground path. That path must still prove
        the training button before editing the party.
        """
        for _ in range(2):
            try:
                if self.choose(['AXClanMode']) == 'AXClanMode':
                    return True
            except Exception:
                return False
        return False

    def _simulation_marker(self):
        """True when a formation page shows the simulation marker/button."""
        try:
            return self.choose(['AXSimulationMarker', 'AXSimulationStart']) in (
                'AXSimulationMarker', 'AXSimulationStart')
        except Exception:
            return False

    def _require_training_formation(self):
        """A missing simulation marker alone cannot rule out a formal formation."""
        if self.choose(['AXTrainingStart'], timeout=3000) != 'AXTrainingStart':
            player_log.text('打轴器：未读到训练编队的“战斗开始”按钮，无法确认训练场景。'
                '本次未修改编队或开战，请核对编队页和开始设置。')
            raise RuntimeError('axis_runner_training_formation_unverified')

    def _require_formal_formation(self):
        # The generic button is enough to prepare the team, never to spend a
        # ticket. Unknown frames and failed reads are not evidence of formal play.
        if self._simulation_marker():
            self._scene_mismatch('clan_simulation')
        if self.choose(['AXTrainingStart'], timeout=3000) != 'AXTrainingStart':
            raise RuntimeError('axis_runner_start_scene_unverified:clan_formal:unknown')

    def _can_send_start(self):
        return (self.start_scene in (START_SCENE_CLAN_SIMULATION, START_SCENE_CLAN_FORMAL)
            or (self.start_scene in (START_SCENE_TRAINING, START_SCENE_TRAINING_GROUND)
                and self.start_page != START_PAGE_FORMATION and self._training_detail_verified))

    def _await_battle(self, *, clan, manual):
        # One bounded wait covers player input and every intervening dialog.
        # Support precedes a possible spend dialog. It may be confirmed once.
        # Only confirm the selected spend type, even for an explicit T=90. A return-time simulation has no carry dialog: it clicks
        # 模拟战开始 and enters battle directly. Only a training formation start
        # waits for the player.
        waiting_for_player = manual
        deadline = time.monotonic() + (
            PLAYER_START_TIMEOUT if waiting_for_player else AUTO_START_TIMEOUT)
        targets = ['AXPage_battle']
        if clan:
            targets.append('AXPage_support_confirm')
        formal_auto = (not manual and self.start_scene == START_SCENE_CLAN_FORMAL)
        if manual:
            targets += ['AXPage_carry_confirm', 'AXPage_formal_confirm']
        else:
            if formal_auto:
                targets.append('AXPage_formal_confirm')
            if formal_auto:
                # Formal auto-confirm carry; ordinary formal (返时栏留空) still
                # watches for an unexpected carry dialog to stop safely.
                # Simulation never shows this dialog, so it is not a wait target.
                targets.append('AXPage_carry_confirm')
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise RuntimeError('axis_runner_manual_start_timeout' if waiting_for_player
                    else 'axis_runner_page_timeout:AXPage_battle')
            try:
                hit = self.wait(targets, seconds=remaining)
            except RuntimeError as exc:
                if waiting_for_player and str(exc).startswith('axis_runner_page_timeout:'):
                    raise RuntimeError('axis_runner_manual_start_timeout') from exc
                raise
            if hit == 'AXPage_carry_confirm' and formal_auto and self.return_mode:
                if 'AXPage_carry_confirm' in targets:
                    player_log.text('打轴器：检测到“团队战开始确认：使用返还时间”，正在点击“战斗”。')
                    self.run('AXCarryConfirm', click=True)
                    targets.remove('AXPage_carry_confirm')
                continue
            if hit not in targets:
                raise RuntimeError('axis_runner_start_dialog_unexpected')
            if hit == 'AXPage_battle':
                if manual:
                    self.battle_start = 'player_observed'
                return
            if hit == 'AXPage_carry_confirm':
                raise RuntimeError('axis_runner_carry_time_unverified')
            if hit == 'AXPage_formal_confirm':
                if self.start_scene != START_SCENE_CLAN_FORMAL:
                    raise RuntimeError('axis_runner_training_formal_dialog')
                if self.return_mode:
                    raise RuntimeError('axis_runner_return_ticket_mismatch')
                if manual:
                    player_log.text('打轴器：确认是本次普通刀后，请在游戏内点“战斗”。')
                    targets = ['AXPage_battle', 'AXPage_carry_confirm']
                    continue
                player_log.text('打轴器：检测到“团队战开始确认”（将消耗挑战次数），正在点击“战斗”。')
                self.run('AXFormalConfirm', click=True)
                targets.remove('AXPage_formal_confirm')
                continue
            player_log.text('打轴器：检测到支援角色，正在确认借用。游戏可能扣除玛那。')
            self.run('AXSupportConfirm', click=True)
            targets.remove('AXPage_support_confirm')

    def _start_pages(self):
        """The 5 s start scan, with the configured 开始页面 checked first."""
        if self.start_page == START_PAGE_FORMATION:
            return ['AXPage_formation', 'AXPage_boss_detail', 'AXPage_battle',
                'AXPage_paused', 'AXPage_abandon', 'AXPage_training_list']
        return ['AXPage_boss_detail', 'AXPage_formation', 'AXPage_battle', 'AXPage_paused',
            'AXPage_abandon', 'AXPage_training_list']

    def _scene_mismatch(self, actual):
        """Refuse a start whose detected scene contradicts 开始设置; read-only."""
        player_log.text('打轴器：起始页与开始设置不一致（期望 '
            + START_SCENE_LABELS[self.start_scene] + '，实际 '
            + START_ACTUAL_LABELS[actual] + '），本次未发出任何输入。')
        raise RuntimeError('axis_runner_start_scene_mismatch:'
            + self.start_scene + ':' + actual)

    def _boss_detail_start_scene(self):
        """Classify the boss-detail start page against 开始场景 (read-only)."""
        scene = self.start_scene
        clan = self.clan_start()
        if scene in (START_SCENE_TRAINING, START_SCENE_TRAINING_GROUND):
            if clan:
                self._scene_mismatch('clan')
            self._training_detail_verified = (
                self.choose(['AXPage_training_detail']) == 'AXPage_training_detail')
            return False, 'training'
        # clan_simulation / clan_formal: the configured scene needs 行会模式.
        if not clan:
            self._scene_mismatch('training')
        return True, scene

    def _formation_start_scene(self):
        """Classify a formation-page start against 开始场景 (read-only).

        Every read here happens before the runner sends any formation input, so a
        wrong scene is refused while the game is still untouched. In particular a
        正式战 start whose page is a recognised 模拟战 formation is rejected here
        instead of clearing/rebuilding the party and only stopping at the start
        button. The generic formation label never grants permission to spend.
        """
        scene = self.start_scene
        if scene == START_SCENE_CLAN_SIMULATION:
            # The existing gate; a failure keeps axis_runner_clan_battle_not_simulation.
            self.require_clan_simulation()
            return True, 'clan_simulation'
        if scene == START_SCENE_CLAN_FORMAL:
            # A recognised simulation is still a scene mismatch.
            self._require_formal_formation()
            return True, 'clan_formal'
        if self._simulation_marker():
            self._scene_mismatch('clan_simulation')
        self._require_training_formation()
        return False, 'training'

    def _boss_detail_start_words(self, clan):
        """Player words for the confirmed boss-detail start page."""
        return {'training': '已确认起始页（团队战训练模式魔物详情页）。',
            'training_ground': '已确认起始页（大家的训练场魔物详情页）。',
            'clan_simulation': '已确认起始页（公会战模拟战魔物详情页）。',
            'clan_formal': '已确认起始页（公会战正式战魔物详情页）。'}[
                self.start_scene]

    def _formation_start_words(self):
        """Player words for the confirmed formation-page start."""
        return {'training': '已确认起始页（队伍编组页：训练模式）。',
            'training_ground': '已确认起始页（队伍编组页：大家的训练场）。',
            'clan_simulation': '已确认起始页（队伍编组页：公会战模拟战）。',
            'clan_formal': '已确认起始页（队伍编组页：公会战正式战）。'}[
                self.start_scene]

    def _formal_start_warning(self):
        """The formal-battle warning: return words for an explicit 返时 value."""
        if self.return_mode:
            return FORMAL_RETURN_WARNING.format(seconds=self.battle_seconds,
                offset=self.offset)
        return FORMAL_START_WARNING

    def require_clan_simulation(self):
        """Refuse any formation input unless this is a simulation formation.

        The simulation formation shows "！设定为模拟战。" and a 模拟战开始／开始
        模拟战 button. The final click also requires a simulation button. Either
        simulation marker is accepted for team preparation, and one
        retry absorbs a transient OCR miss on the warning line.
        """
        for _ in range(2):
            hit = self.choose(['AXSimulationMarker', 'AXSimulationStart'])
            if hit in ('AXSimulationMarker', 'AXSimulationStart'):
                return
        raise RuntimeError('axis_runner_clan_battle_not_simulation')

    def _read_team(self):
        if self.characters is not None:
            self.characters.last_error = None
        try:
            return _detail(self.run('AXReadTeam'))
        except RuntimeError:
            detail = getattr(self.characters, 'last_error', None)
            if not detail:
                raise
            player_log.text('打轴器：读取编队角色时无法识别（'
                + self._recognition_words(detail) + '），已停止。')
            raise RuntimeError('axis_runner_team_recognition_failed:' + str(detail)) from None

    def _click_edit(self, **params):
        if self.tasker.resource.override_pipeline(
                {'AXEditTeam': dict(custom_recognition_param=dict(mode='edit', **params))}) is False:
            raise RuntimeError('axis_runner_switch_pipeline_rejected')
        try:
            self.run('AXEditTeam', click=True)
        except native.NativeInputNotSent:
            raise self._refuse_edit(params) from None
        except RuntimeError as exc:
            if str(exc) != 'axis_runner_page_unknown:AXEditTeam':
                # Keep stop/deadline/switch failures as they are.
                raise
            raise self._refuse_edit(params) from None

    def _refuse_edit(self, params):
        """Player-facing refusal for an edit click that was never sent."""
        detail = self._edit_failure_words(params)
        player_log.text('打轴器：编队操作没有发出：' + detail + '，已停止。')
        return RuntimeError('axis_runner_team_recognition_failed:' + detail)

    def _edit_failure_words(self, params):
        if params.get('action') == 'add':
            unit_id = params.get('unit_id')
            return ('没有在角色列表里识别到 ' + self._unit_slot(unit_id) + '号位角色「'
                + self._unit_name(unit_id) + '」')
        if params.get('action') == 'clear':
            return '清空队员时没有识别到可点击的队员'
        return '编队操作无法识别'

    def _read_team_after_edit(self, previous_count, *, adding_uid=None):
        expected = previous_count + (1 if adding_uid is not None else -1)
        deadline = time.monotonic() + 5
        while True:
            team = self._read_team()
            if team['member_count'] == expected:
                if adding_uid is None or adding_uid in team['unit_ids']:
                    return team
            if time.monotonic() >= deadline:
                player_log.text('打轴器：编队修改后人数读回不符（期望 '
                    + str(expected) + ' 人，读到 ' + str(team['member_count']) + ' 人）。')
                raise RuntimeError('axis_runner_edit_readback_unknown')
            self.checkpoint()
            time.sleep(.05)

    def _list_position(self):
        frame = self.tasker.controller.cached_image
        if frame is None or frame.shape != HUD:
            player_log.text('打轴器：读取不到角色列表画面，已停止。')
            raise RuntimeError('axis_runner_list_position_unknown')
        return scrollbar(frame, 'battle', include_geometry=True)

    def _guard_frame(self):
        """Page-guard one fresh formation frame; scanning never needs the team."""
        try:
            self.run('AXPage_formation')
        except RuntimeError as exc:
            if str(exc) == 'axis_runner_page_unknown:AXPage_formation':
                player_log.text('打轴器：查找角色时无法确认队伍编组页，已停止。')
            raise
        frame = self.tasker.controller.cached_image
        if frame is None or frame.shape != HUD:
            player_log.text('打轴器：读取不到编队画面，已停止。')
            raise RuntimeError('axis_runner_frame_unknown')
        return frame

    def _scroll(self, node):
        """One list swipe plus its page guard; failures get player words first."""
        try:
            self.run(node, click=True)
            self.run('AXPage_formation')
        except native.NativeInputNotSent:
            player_log.text('打轴器：角色列表滑动没有发出，已停止。')
            raise
        except RuntimeError as exc:
            if str(exc) == 'axis_runner_page_unknown:AXPage_formation':
                player_log.text('打轴器：角色列表滑动后无法确认队伍编组页，已停止。')
            raise

    def _step_frame(self, node, before, *, down):
        """Run one list swipe and return the fresh frame once the list actually moved.

        A single dropped or frozen swipe must not stop the whole run (2026-11-29
        01:30 live stop: the fourth downward swipe of the scan did not move the
        list although its ADB command and the page guard both succeeded). First a
        fresh frame re-read proves whether the swipe landed late; only when that
        still shows no movement is the swipe repeated once. The repeat is safe
        because the list is settled by the time the frame is captured, and the
        double-step that a blind retry could cause would skip a whole row.
        """
        def moved(after):
            return after is not None and (after > before if down else after < before)

        self._scroll(node)
        frame = self.tasker.controller.cached_image
        if frame is None or frame.shape != HUD:
            player_log.text('打轴器：读取不到编队画面，已停止。')
            raise RuntimeError('axis_runner_frame_unknown')
        if moved(self._list_position()['absolute_top']):
            return frame
        frame = self._guard_frame()
        if moved(self._list_position()['absolute_top']):
            return frame
        player_log.text('打轴器：角色列表没有滚动，重试一次。')
        self._scroll(node)
        frame = self.tasker.controller.cached_image
        if frame is None or frame.shape != HUD:
            player_log.text('打轴器：读取不到编队画面，已停止。')
            raise RuntimeError('axis_runner_frame_unknown')
        if moved(self._list_position()['absolute_top']):
            return frame
        return None

    def _reset_list(self, *, find=None):
        """Scroll to the absolute list top; True only when `find` was actually seen."""
        # One short step per swipe: the live roster measures ~5.9k px of scroll,
        # so 64 steps of ~270 px cover it with margin (the other direction uses the
        # same gesture).
        for _ in range(64):
            geometry = self._list_position()
            at_top = (geometry['position'] is not None and geometry['position'] <= .06) or (
                geometry['position'] is None and geometry['can_scroll'] is False)
            if find is not None:
                frame = self._guard_frame()
                if self._scan_candidate(frame, find[0], strict=False) == 'full':
                    return True
                if geometry['absolute_top'] is None or geometry['absolute_top'] <= find[1]:
                    find = None
            if at_top:
                return False
            before = geometry['absolute_top']
            if before is None:
                player_log.text('打轴器：读不到角色列表的滚动位置，已停止。')
                raise RuntimeError('axis_runner_list_position_unknown')
            if self._step_frame('AXScrollTop', before, down=False) is None:
                player_log.text('打轴器：角色列表向上滚动后没有位移，已停止。')
                raise RuntimeError('axis_runner_list_unchanged_no_retry')
        player_log.text('打轴器：无法确认角色列表已回到顶部，已停止。')
        raise RuntimeError('axis_runner_list_top_not_verified')

    def _next_list(self):
        """One downward step; returns the fresh page-guarded frame or None at the end."""
        geometry = self._list_position()
        if geometry['position'] is None and geometry['can_scroll'] is False:
            return None
        if geometry['position'] is not None and geometry['position'] >= .98:
            return None
        before = geometry['absolute_top']
        if before is None:
            player_log.text('打轴器：读不到角色列表的滚动位置，已停止。')
            raise RuntimeError('axis_runner_list_position_unknown')
        frame = self._step_frame('AXScrollNext', before, down=True)
        if frame is None:
            player_log.text('打轴器：角色列表向下滚动后没有位移，已停止。')
            raise RuntimeError('axis_runner_list_unchanged_no_retry')
        return frame

    def _scan_candidate(self, frame, uid, *, strict=True):
        """Where one avatar is in the scan area: full / top-clip / bottom-clip / absent.

        A cut avatar is still a real sighting (the template keeps the middle band
        of the box), but only a full box can be clicked; the caller recovers it
        with a small nudge instead of guessing.
        """
        matches = [(row, roi) for roi in self.calibration['formation']['candidates']
                   if (row := self.characters.match(frame, uid, roi))]
        if len(matches) > 1:
            if not strict:
                return 'absent'
            player_log.text('打轴器：角色头像识别到多个候选匹配，无法确定，已停止。')
            raise RuntimeError('axis_runner_candidate_ambiguous')
        if not matches:
            return 'absent'
        candidate, roi = matches[0]
        box = candidate['box']
        if box_inside(box, roi) and box[1] + box[3] < roi[1] + roi[3]:
            return 'full'
        if box[1] + box[3] >= roi[1] + roi[3]:
            return 'bottom-clip'
        return 'top-clip'

    def _unclip(self, uid, state):
        """Nudge a clipped avatar fully into the scan area.

        The fast scan moves almost one matchable window per step, so a found
        avatar is often cut by the top or bottom edge of the scan area. One small
        nudge (~100 px, a seventh of a row) moves it fully inside; the nudge also
        does not start on a card. Two nudges absorb a settling frame, beyond that
        the caller keeps the clip fatal.
        """
        node = 'AXNudgeTopClip' if state == 'top-clip' else 'AXNudgeBottomClip'
        for _ in range(2):
            self._scroll(node)
            frame = self.tasker.controller.cached_image
            if frame is None or frame.shape != HUD:
                player_log.text('打轴器：读取不到编队画面，已停止。')
                raise RuntimeError('axis_runner_frame_unknown')
            found = self._scan_candidate(frame, uid)
            if found == 'full':
                return True
            if found == 'absent':
                return False
            node = 'AXNudgeTopClip' if found == 'top-clip' else 'AXNudgeBottomClip'
        return False

    def _find_unit(self, uid):
        """Full-roster fallback search: reset to the top and scan every row."""
        self._reset_list()
        frame = self._guard_frame()
        for page_index in range(64):
            state = self._scan_candidate(frame, uid)
            if state == 'full':
                return True
            if state in ('top-clip', 'bottom-clip'):
                player_log.text('打轴器：角色头像贴到列表边缘，先用小步滑动重新识别。')
                if self._unclip(uid, state):
                    return True
                player_log.text('打轴器：角色头像被角色列表边缘截断，无法确认，已停止。')
                raise RuntimeError('axis_runner_candidate_clipped')
            if page_index == 63:
                return False
            frame = self._next_list()
            if frame is None:
                return False
        return False

    @staticmethod
    def _frame_top(frame):
        return scrollbar(frame, 'battle', include_geometry=True)['absolute_top']

    def _add_unit(self, uid, team):
        mark = SLOT_MARKS[units_of(self.request).index(uid)]
        self._click_edit(action='add', unit_id=uid)
        team = self._read_team_after_edit(team['member_count'], adding_uid=uid)
        player_log.text('打轴器：已加入 ' + mark + '号位角色「' + self._unit_name(uid) + '」。')
        return team

    def _claim_sighting(self, uid, frame):
        """True when the avatar is clickable here; a cut avatar is nudged first."""
        state = self._scan_candidate(frame, uid)
        if state == 'full':
            return True
        if state in ('top-clip', 'bottom-clip'):
            return self._unclip(uid, state)
        return False

    def _select_units(self, units, team):
        """Click every configured character as soon as the roster pass shows it.

        The game fills the rightmost empty slot by itself, so the add order does not
        matter (the axis keys steps and SET states by unit id). The pass keeps the
        missing characters in memory only, adds one as soon as its avatar is
        clickable, and stops as soon as all five are in. A completed pass that never
        showed a character proves it is missing from the roster, so it never rescans
        the list for it.
        """
        pending = list(units)
        clipped = set()
        player_log.text('打轴器：正在按配置选人（扫到即加入，游戏自动从右往左填位）。')
        # The roster may be left scrolled from the previous run or the player, so the
        # one pass has to start at the list top before it can rely on covering rows.
        self._reset_list()
        frame = self._guard_frame()
        complete = False
        for _ in range(64):
            top = self._frame_top(frame)
            if top is None:
                break
            for uid in list(pending):
                if self._claim_sighting(uid, frame):
                    team = self._add_unit(uid, team)
                    pending.remove(uid)
                    # An add may re-render the roster or a nudge may have shifted it,
                    # so the remaining characters are matched on a fresh frame.
                    frame = self._guard_frame()
                elif self._scan_candidate(frame, uid, strict=False) != 'absent':
                    # Seen but not clickable here (a cut avatar the nudges could not
                    # recover); the fallback search retries it instead of reporting
                    # the character as missing.
                    clipped.add(uid)
            if not pending:
                complete = True
                break
            frame = self._next_list()
            if frame is None:
                complete = True
                break
        for uid in list(pending):
            if (complete and uid not in clipped) or not self._find_unit(uid):
                player_log.text('打轴器：没有找到 ' + SLOT_MARKS[units.index(uid)]
                    + '号位角色「' + self._unit_name(uid) + '」，已停止。')
                raise RuntimeError('axis_runner_character_not_found:' + str(uid))
            team = self._add_unit(uid, team)
            pending.remove(uid)
        return team

    def form_team(self):
        team = self._read_team()
        try:
            self.characters.require_slots(team, page='formation')
            player_log.text('打轴器：编队已是保存的五人，直接复用。')
            return team
        except RuntimeError:
            pass
        if team['member_count']:
            player_log.text('打轴器：编队与保存的五人不同（当前 '
                + str(team['member_count']) + ' 人），正在清空。')
        for _ in range(5):
            if team['member_count'] == 0:
                break
            self._click_edit(action='clear', count=team['member_count'])
            team = self._read_team_after_edit(team['member_count'])
        if team['member_count'] != 0:
            player_log.text('打轴器：未能清空原有编队（仍有 '
                + str(team['member_count']) + ' 人）。')
            raise RuntimeError('axis_runner_team_not_cleared')
        units = units_of(self.request)
        team = self._select_units(units, team)
        team = self._read_team()
        try:
            self.characters.require_slots(team, page='formation')
        except RuntimeError:
            player_log.text('打轴器：重建后编队仍与保存的站位不一致，已停止。')
            raise
        player_log.text('打轴器：五人编队已重建完成。')
        return team

    def read_clock(self):
        return parse_clock(_raw_word(self.run('AXBattleClock')))

    def _read_opening(self, *, timeout=3):
        """Read the paused menu; a transient animation miss is retried.

        The pause can freeze a UB/skill cut-in: the releasing character's card
        stays dimmed and its SET badge is not drawn (2026-11-29 05:14:
        axis_runner_paused_set_unknown failed three reads and blocked the scope).
        This read sends no input, so a miss is provisional; a card still stuck
        dimmed is handled by the pause retry in `_open_pause` (resume briefly).
        """
        end = time.monotonic() + timeout
        while True:
            self.checkpoint()
            try:
                return _detail(self.run('AXOpeningRead', tolerate_failure=True))
            except AxisBattleFinished:
                raise
            except RuntimeError:
                if time.monotonic() >= end:
                    raise
                time.sleep(.2)

    def _confirm_state(self, expected, *, timeout=4):
        """Read the paused menu until it matches `expected`; reads send no input."""
        end = time.monotonic() + timeout
        reading = None
        while True:
            self.checkpoint()
            try:
                reading = _detail(self.run('AXOpeningConfirmed', tolerate_failure=True))
            except AxisBattleFinished:
                raise
            except RuntimeError:
                reading = None
            if reading is not None and all(reading.get(key) == value
                    for key, value in expected.items()):
                return reading
            if time.monotonic() >= end:
                break
            time.sleep(.2)
        if reading is not None:
            raise RuntimeError('axis_runner_switch_readback_unknown')
        raise RuntimeError('axis_runner_switch_readback_unverified')

    def _toggle(self, node, *, params, confirmed):
        if self.tasker.resource.override_pipeline({
                node: dict(custom_recognition_param=params, next=[]),
                'AXOpeningConfirmed': dict(custom_recognition_param=dict(mode='opening_read', **confirmed))}) is False:
            raise RuntimeError('axis_runner_switch_pipeline_rejected')
        # The click itself must be proven; a recognition miss before the click is
        # safe to retry (no input started). The state check is a separate tolerant
        # read so a single unreadable confirmation frame cannot block the scope.
        for attempt in range(3):
            self.checkpoint()
            try:
                self.run(node, click=True)
                break
            except native.NativeInputNotSent:
                if attempt == 2:
                    raise
                time.sleep(.2)
        return self._confirm_state(confirmed)

    def _record_speed(self, speed):
        """Keep a battle-time speed change visible without turning it into input."""
        requested = self.request['battle_speed']
        self.speed_reads.append(dict(
            step=self.current_pending.get('index') if self.current_pending else None,
            requested=requested, observed=speed))
        if speed != requested and speed != self.noted_speed:
            self.noted_speed = speed
            player_log.text('打轴器：战斗内当前为 ' + str(speed) + ' 倍速（保存为 '
                + str(requested) + ' 倍速），按当前倍速继续执行。')

    def _apply_state(self, state, *, target_auto, target_sets, target_speed, actions=None):
        """Set the paused controls to an absolute state; every change is read back.

        AUTO is disabled before SET changes and re-enabled afterwards, matching
        the verified stage-1 opening order. `target_speed` is only passed at the
        opening; battle-time SET steps never change the running speed.
        """
        actions = actions if actions is not None else []

        def controls(source):
            return {key: (list(source[key]) if key == 'sets' else source[key])
                    for key in ('unit_ids', 'sets', 'auto', 'battle_speed')}

        def auto(desired):
            previous = state['auto']
            if previous is desired:
                return state
            current = controls(state)
            reading = self._toggle('AXOpeningAuto',
                params=dict(mode='opening_auto', previous=previous, desired=desired, **current),
                confirmed=dict(current, auto=desired))
            actions.append(dict(control='auto', previous=previous, target=desired))
            return reading

        def sets(slot, desired):
            previous = state['sets'][slot]
            if previous is desired:
                return state
            current = controls(state)
            after = list(current['sets'])
            after[slot] = desired
            reading = self._toggle('AXOpeningSet',
                params=dict(mode='opening_set', slot=slot, previous=previous, desired=desired, **current),
                confirmed=dict(current, sets=after))
            actions.append(dict(control='set', unit_id=state['unit_ids'][slot], slot=slot,
                previous=previous, target=desired))
            return reading

        def speed():
            previous = state['battle_speed']
            desired = SPEED_CYCLE[previous]
            current = controls(state)
            reading = self._toggle('AXOpeningSpeed',
                params=dict(mode='opening_speed', **current),
                confirmed=dict(current, battle_speed=desired))
            actions.append(dict(control='speed', previous=previous, target=desired))
            return reading

        if not target_auto:
            state = auto(False)
        for slot in range(5):
            state = sets(slot, target_sets[state['unit_ids'][slot]])
        if target_auto:
            state = auto(True)
        if target_speed is not None:
            for _ in range(3):
                if state['battle_speed'] == target_speed:
                    break
                state = speed()
            if state['battle_speed'] != target_speed:
                raise RuntimeError('axis_runner_speed_readback_unknown')
        final = self._read_opening()
        # The game orders the formation itself (the five characters are added in the
        # order the roster pass shows them), so read the SET state per unit from the
        # observed order instead of assuming the saved ⑤…① slot order.
        expected = dict(unit_ids=list(final['unit_ids']),
            sets=[target_sets[uid] for uid in final['unit_ids']], auto=target_auto)
        if target_speed is not None:
            expected['battle_speed'] = target_speed
        else:
            # A battle-time row never clicks the speed button, so the paused menu
            # only has to stay at an executable speed. The game can present the
            # other executable speed by itself (2026-11-26 guild-battle simulation:
            # the opening read 2x, the first paused step read 1x); 1x is the safer
            # polling speed, so adopt it instead of stopping. 4x stays refused
            # because the poll loop cannot cover every 4x game second.
            speed = final.get('battle_speed')
            if speed not in EXECUTION_SPEEDS:
                raise RuntimeError('axis_runner_battle_speed_unsupported:' + str(speed))
            self._record_speed(speed)
        self.readback_failure = _readback_mismatch(expected, final)
        if self.readback_failure is not None:
            words = readback_words(self.readback_failure)
            player_log.text('打轴器：暂停菜单读回与预期不一致'
                + ('（' + words + '）' if words else '') + '，已停止。')
            raise RuntimeError('axis_runner_opening_readback_mismatch:'
                + ','.join(self.readback_failure['fields']))
        return final, actions

    def _apply_opening(self, state):
        target_auto = self.request['auto']
        target_sets = {int(unit): value for unit, value in self.request['set_by_unit'].items()}
        return self._apply_state(state, target_auto=target_auto, target_sets=target_sets,
            target_speed=self.request['battle_speed'])

    def resume_battle(self, opening, *, timeout=15):
        expected = {key: (list(opening[key]) if key == 'sets' else opening[key])
                    for key in ('unit_ids', 'sets', 'auto', 'battle_speed')}
        if self.tasker.resource.override_pipeline({
                'AXOpeningResume': dict(custom_recognition_param=dict(mode='opening_resume', **expected)),
                'AXResumeConfirmed': dict(custom_recognition_param=dict(mode='battle_read',
                    unit_ids=opening['unit_ids'], sets=list(opening['sets']), auto=opening['auto']))}) is False:
            raise RuntimeError('axis_runner_switch_pipeline_rejected')
        self.run('AXOpeningResume', click=True)
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            self.checkpoint()
            try:
                # A cut-in right after resuming can hide the SET badge for a
                # frame; the read itself sends no input, so a miss is provisional
                # (the retry below is the designed recovery) instead of blocking
                # the whole business scope (2026-11-29 02:30 live stop).
                return _detail(self.run('AXResumeConfirmed', tolerate_failure=True))
            except RuntimeError:
                time.sleep(.25)
        raise RuntimeError('axis_runner_resume_unverified')

    # ---- battle-time axis execution ------------------------------------
    def _reset_read_failures(self):
        self.read_failures = 0
        self.read_failure_ticks = []

    def _tick(self):
        started = time.monotonic()
        self.tick_count += 1
        try:
            receipt = self.run('AXBattleTick', record=False, tolerate_failure=True)
            detail = _detail(receipt)
            task_id = receipt.get('task_id') if isinstance(receipt, dict) else None
            self.last_tick_task = task_id if type(task_id) is int else None
        except AxisBattleFinished:
            self.tick_times.append((time.monotonic() - started) * 1000)
            self.tick_clocks.append(None)
            self.last_tick_task = None
            raise
        except RuntimeError:
            # A recognition miss on the battle HUD is a transient unreadable frame
            # (pause-menu dim, UB cut-in, page transition, frozen emulator). It must
            # not block the borrowed context: `_poll_tick` counts a few unresolvable
            # frames and stops with a clear reason instead (2026-11-29 13:58 stop
            # "Callback scope blocked" after one miss).
            self.last_tick_task = None
            detail = dict(page='unknown', result=False, remaining_seconds=None,
                auto=None, paused=False, damage=None, same_frame=True, source='maa')
        self.tick_times.append((time.monotonic() - started) * 1000)
        self.current_remaining = detail.get('remaining_seconds')
        self.tick_clocks.append(self.current_remaining)
        return detail

    def _poll_tick(self):
        """One usable battle read; unreadable frames stay transient for a while."""
        tick = self._tick()
        if (tick.get('page') == 'battle' and tick.get('result') is not True
                and tick.get('remaining_seconds') is not None
                and tick.get('auto') is not None):
            self._reset_read_failures()
            return tick
        if tick.get('result') is True or tick.get('page') == TICK_PAGE_ENDING:
            # The result page and the WIN!/LOSE! animation both mean the battle
            # has ended. Stop counting HUD failures and let the caller read the
            # result page (axis execution records it as an early end; 01暂停
            # falls back to staying on the result page without reading damage).
            raise AxisBattleFinished(tick)
        self.read_failures += 1
        reason, missing = _hud_tick_problem(tick)
        attempt = dict(tick_count=self.tick_count, task_id=self.last_tick_task,
            page=tick.get('page'), remaining_seconds=tick.get('remaining_seconds'),
            auto=tick.get('auto'), result=tick.get('result'), missing=missing)
        self.read_failure_ticks = [*self.read_failure_ticks[-7:], attempt]
        if self.read_failures <= MAX_READ_FAILURES:
            return None
        detail = dict(tick=tick, failures=self.read_failures,
            failure_limit=MAX_READ_FAILURES, reason=reason, missing=missing,
            attempts=list(self.read_failure_ticks))
        self.save_frame('tick-unreadable', detail)
        player_log.text('打轴器：连续 ' + str(self.read_failures) + ' 次'
            + _hud_problem_words(reason) + '，已停止。')
        try:
            frame = self.tasker.controller.cached_image
        except Exception:
            frame = None
        pending = self.current_pending if isinstance(self.current_pending, dict) else {}
        pending_index = pending.get('index')
        try:
            player_log.axis_hud_failure(code=reason, missing=missing,
                consecutive_failures=self.read_failures, failure_limit=MAX_READ_FAILURES,
                tick_count=self.tick_count, task_id=self.last_tick_task,
                step=(pending_index + 1 if type(pending_index) is int else None),
                step_total=self.axis_total if self.axis_total else None,
                target_seconds=pending.get('target'), tick=tick,
                attempts=self.read_failure_ticks, frame=frame)
        except Exception:
            # Display/feedback evidence must never change the fail-closed path.
            pass
        raise RuntimeError(reason)

    def _param(self, node, params):
        if self.tasker.resource.override_pipeline(
                {node: dict(custom_recognition_param=params)}) is False:
            raise RuntimeError('axis_runner_switch_pipeline_rejected')

    def _monitor_row(self, row, display):
        """Wait for the row event: a 跳秒 pause or the recorded UB release.

        A 跳秒 row has no UB to confirm: the runner waits until the battle clock
        reaches the recorded second, then pauses after the row's own delay in
        milliseconds. A character row waits for the recorded release instead.

        The HUD is polled continuously. Characters release UBs repeatedly; the
        axis only records the releases its state changes hang on, so a release
        seen before the recorded second is an unrelated event and is ignored.
        The row's own release is the gauge drop whose two surrounding readings
        bracket the recorded second (the drop happened during that second).
        """
        target = row['remaining_seconds']
        unit_id = row['unit_id']
        progress_at = time.monotonic()
        if unit_id == DELAY_UNIT_ID:
            while True:
                self.checkpoint()
                tick = self._poll_tick()
                if tick is None:
                    time.sleep(MONITOR_SLEEP)
                    continue
                remaining = tick['remaining_seconds']
                around = self.last_clock
                self.last_clock = remaining
                progress_at = self._countdown_progress(progress_at, around, remaining,
                    target, unit_id, row.get('source_remaining_seconds'))
                if remaining > target:
                    time.sleep(MONITOR_SLEEP)
                    continue
                if remaining < target:
                    player_log.text('打轴器：' + self._step_words(row)
                        + ' 已越过目标秒（读到剩余 ' + str(remaining) + ' 秒）。')
                    self.save_frame('missed-second', dict(target=target, tick=tick,
                        **self._source_fields(row)))
                    raise RuntimeError(f'axis_runner_miss:passed_second:{target}:{remaining}')
                # No UB gauge exists for a 跳秒 row; pause after the row's own
                # delay so the recorded second has already played out.
                delay = row['delay_ms'] / 1000
                if delay <= 1:
                    time.sleep(delay)
                    return tick
                deadline = time.monotonic() + delay
                while (left := deadline - time.monotonic()) > 0:
                    time.sleep(min(left, .2))
                    self.checkpoint()
                # A long wait can outlast combat. Verify the HUD before using
                # the cached menu position; _poll_tick handles the result page.
                while (fresh := self._poll_tick()) is None:
                    self.checkpoint()
                    time.sleep(MONITOR_SLEEP)
                return fresh
        slot = display.index(unit_id)
        early = None
        washed_wait = 0
        floor = row.get('late_floor', max(0, target - LATE_RELEASE_SECONDS))
        next_target = row.get('next_target')
        # An earlier same-second row can have seen this slot drop on the very HUD
        # frame it saw its own drop on; that row moved the baseline, so this row's
        # first tick cannot show the drop again. Consume the recorded frame.
        pending = self._claim_pending_drop(slot, target)
        while True:
            self.checkpoint()
            tick = self._poll_tick()
            if tick is None:
                time.sleep(MONITOR_SLEEP)
                continue
            remaining = tick['remaining_seconds']
            around = self.last_clock
            self.last_clock = remaining
            progress_at = self._countdown_progress(progress_at, around, remaining,
                target, unit_id, row.get('source_remaining_seconds'))
            gauge = None
            previous = None
            dropped = False
            drops = []
            fractions = tick['ub_fractions']
            if tick.get('gauges_trusted') is False:
                # A washed frame is not a gauge reading: the overlay repaints the
                # bars (their colour loses its saturation) instead of emptying
                # them, so neither the reading nor the baseline may come from it.
                # Leaving the baseline alone is also what recovers a reset that
                # happened behind the overlay: the first trusted frame afterwards
                # shows the lower boundary and the leftward-move rule confirms it.
                self._note_untrusted(row, tick, slot)
            else:
                gauge = fractions[slot]
                previous = self.last_gauge[slot]
                previous_frame = self.last_frame_gauges
                self.last_frame_gauges = fractions
                self._trace(remaining, slot, gauge, previous, around)
                if gauge is not None:
                    self.last_gauge[slot] = gauge
                dropped = _gauge_released(gauge, previous)
                if previous_frame is not None:
                    drops = [index for index in range(len(fractions))
                        if _gauge_released(fractions[index], previous_frame[index])]
                    self._record_frame_drops(tick, drops, slot, previous_frame,
                        around, remaining)
                if dropped:
                    first = remaining if around is None else min(remaining, around)
                    last = remaining if around is None else max(remaining, around)
                    if first <= target <= last:
                        # A splash flash can shorten one reading; only a later
                        # TRUSTED frame that stays low confirms the reset. A washed
                        # or unreadable confirmation frame is proof of nothing.
                        verdict, confirmed = self._confirm_release(slot, previous)
                        if verdict == 'recovered':
                            self._trace(confirmed['remaining_seconds'], slot,
                                confirmed['ub_fractions'][slot], previous, remaining)
                            self.last_gauge[slot] = confirmed['ub_fractions'][slot]
                            continue
                        if verdict == 'released':
                            self._note_release(tick, row, gauge, previous, len(drops))
                            return tick
                        # No trusted frame came back inside the bounded sample: keep
                        # the drop as this row's candidate and keep polling. Only a
                        # trusted frame may confirm it; otherwise the row stops as
                        # unconfirmed when its window closes.
                        pending = dict(slot=slot, first=first, last=last,
                            remaining=remaining, around=around, gauge=gauge,
                            previous=previous, drops=len(drops))
                        continue
                    if first == last == target + EARLY_RELEASE_SECONDS:
                        # The TP reset can be read one display second before the
                        # recorded cut-in second. Keep this confirmed release as a
                        # pending fallback; the recorded second still gets the first
                        # chance (a flash recovers and is ignored like the in-window
                        # path), and the pending release is accepted the moment that
                        # second arrives without one of its own.
                        verdict, confirmed = self._confirm_release(slot, previous)
                        if verdict == 'recovered':
                            self._trace(confirmed['remaining_seconds'], slot,
                                confirmed['ub_fractions'][slot], previous, remaining)
                            self.last_gauge[slot] = confirmed['ub_fractions'][slot]
                            continue
                        if verdict == 'released':
                            early = tick
                        continue
                    if last < target and floor <= first:
                        # The release played out inside the post-target grace window
                        # (TP accrual drift); confirm it the same way and apply the
                        # row's state late instead of stopping the run.
                        verdict, confirmed = self._confirm_release(slot, previous)
                        if verdict == 'recovered':
                            self._trace(confirmed['remaining_seconds'], slot,
                                confirmed['ub_fractions'][slot], previous, remaining)
                            self.last_gauge[slot] = confirmed['ub_fractions'][slot]
                            continue
                        if verdict == 'released':
                            return self._accept_late_release(tick, row, target,
                                bracket=dict(first=first, last=last, gauge=gauge,
                                    previous=previous))
                        continue
                    # An unrelated release before the recorded second; keep waiting.
            if (pending is not None and tick.get('gauges_trusted') is not False
                    and remaining <= target):
                current = fractions[slot] if slot < len(fractions) else None
                if current is not None:
                    if current < pending['previous'] - GAUGE_RELEASE_CONFIRM:
                        self._note_release(tick, row, current, pending['previous'],
                            pending.get('drops', 1))
                        self.last_gauge[slot] = current
                        return tick
                    # The bar recovered: the recorded drop was a flash, not this
                    # row's release.
                    pending = None
            if early is not None and remaining == target and row.get('early_hold'):
                # The recorded second itself showed no release of its own, so the
                # confirmed release one second earlier is this row's. When the
                # row must pause (or a later row shares this second), accept it as
                # soon as the countdown reaches the recorded second: waiting for
                # the second to pass would pause after a same-second row's own
                # release (2026-11-29 02:10: row 6 at 45 s confirmed early, the
                # wait ran to 44 s, and row 7 at 45 s found its window gone). A
                # row that neither pauses nor chains keeps the full recorded
                # second for a possible release of its own.
                return self._accept_early_release(early, row, target)
            if remaining < target:
                if early is not None:
                    return self._accept_early_release(early, row, target)
                give_up = (remaining < floor or (next_target is not None
                    and next_target < target and remaining <= next_target))
                if give_up:
                    if tick.get('gauges_trusted') is False and washed_wait < UNTRUSTED_SETTLE_TICKS:
                        # The overlay may still be hiding the reset; wait for it to
                        # clear before declaring the row unconfirmed.
                        washed_wait += 1
                    else:
                        return self._accept_unconfirmed(tick, row, target)
            if tick.get('gauges_trusted') is False:
                washed_wait = min(washed_wait, UNTRUSTED_SETTLE_TICKS)
            else:
                washed_wait = 0
            time.sleep(MONITOR_SLEEP)

    def _confirm_release(self, slot, previous):
        """Classify one gauge drop with a trusted follow-up frame.

        A splash flash can shorten a single reading, so the drop is only accepted
        when a later trusted frame still reads the boundary low. ``recovered``
        means the bar came back up (a flash), ``unknown`` means no trusted readable
        frame arrived inside the bounded sample window. An unreadable or washed
        confirmation frame is never proof of a release.
        """
        for _ in range(RELEASE_CONFIRM_READS):
            tick = self._poll_tick()
            if tick is None:
                continue
            if tick.get('gauges_trusted') is False:
                continue
            fractions = tick.get('ub_fractions') or []
            after = fractions[slot] if slot < len(fractions) else None
            if after is None:
                continue
            if after < previous - GAUGE_RELEASE_CONFIRM:
                return 'released', tick
            return 'recovered', tick
        return 'unknown', None

    def _record_frame_drops(self, tick, drops, own_slot, previous_frame, around, remaining):
        """Keep same-frame drops of other slots for their own later row to consume.

        A same-second chain's second row starts after the first row paused/applied
        its state; by then the gauge baseline has already moved, so its first tick
        can no longer show its own drop. The frame record (bounded to that frame's
        bracket) is what lets the later row accept its own release.
        """
        if not drops:
            return
        first = remaining if around is None else min(remaining, around)
        last = remaining if around is None else max(remaining, around)
        fractions = tick['ub_fractions']
        for index in drops:
            if index == own_slot or index >= len(fractions):
                continue
            gauge = fractions[index]
            if gauge is None:
                continue
            self.last_gauge[index] = gauge
            self.pending_drops[index] = dict(slot=index, first=first, last=last,
                remaining=remaining, around=around, gauge=gauge,
                previous=previous_frame[index], drops=len(drops))

    def _claim_pending_drop(self, slot, target):
        """Take a recorded same-frame drop of this slot whose bracket owns target."""
        pending = self.pending_drops.get(slot)
        if pending is None or not pending['first'] <= target <= pending['last']:
            return None
        del self.pending_drops[slot]
        return pending

    def _note_untrusted(self, row, tick, slot):
        """Record a frame whose HUD is washed out instead of a gauge reading.

        A cut-in bloom, a pause overlay or a TP-grant sparkle desaturates the bars
        without emptying them, so the frame cannot tell "the gauge was reset" from
        "the pixels were repainted". The frame is dropped as evidence (its column
        counts and reading are kept for the run report) and the row's baseline is
        left untouched.
        """
        self.hud_artifacts += 1
        if len(self.artifact_evidence) >= UNTRUSTED_EVIDENCE_LIMIT:
            return
        fractions = tick.get('ub_fractions') or []
        gauge = fractions[slot] if slot < len(fractions) else None
        previous = self.last_gauge[slot] if slot < len(self.last_gauge) else None
        self.artifact_evidence.append(dict(index=row.get('index'),
            remaining_seconds=tick.get('remaining_seconds'), slot=slot,
            unknown=tick.get('ub_unknown'),
            gauge=None if gauge is None else round(gauge, 3),
            previous=None if previous is None else round(previous, 3)))

    def _note_release(self, tick, row, gauge=None, previous=None, drops=1):
        """Record the frame evidence of every accepted release (diagnostics only)."""
        if gauge is None or previous is None:
            try:
                index = self.axis_display.index(row['unit_id'])
                gauge = tick['ub_fractions'][index]
                previous = self.last_gauge[index]
            except (ValueError, IndexError, KeyError):
                pass
        entry = dict(index=row.get('index'), unit_id=row['unit_id'],
            target=row.get('remaining_seconds'), observed=tick.get('remaining_seconds'),
            gauge=None if gauge is None else round(gauge, 3),
            previous=None if previous is None else round(previous, 3),
            drops=drops)
        entry.update(self._source_fields(row))
        self.release_evidence.append(entry)

    def _accept_early_release(self, tick, row, target):
        """Keep a release confirmed in the second before the recorded second.

        The recorded second arrived without a release of its own, so the early
        confirmed reset is the row's release; it is reported as evidence rather
        than silently treated as an on-target confirmation. It is accepted at the
        recorded second (not after it passes) so the pause/apply still happens in
        the same countdown second for same-second rows.
        """
        entry = dict(index=row.get('index'), unit_id=row['unit_id'],
            remaining_seconds=target, observed_seconds=tick['remaining_seconds'])
        entry.update(self._source_fields(row))
        self.early_releases.append(entry)
        self._note_release(tick, row)
        player_log.text('打轴器：' + self._step_words(row) + ' 在记录秒前 1 秒确认到发动。')
        return tick

    def _accept_late_release(self, tick, row, target, *, bracket=None):
        """Keep a release confirmed inside the post-target grace window.

        The guild-battle simulation's TP gain varies a little between runs, so a
        recorded UB can fire one display second late. The row's state is
        applied after this confirmation just like for an on-target release; the
        evidence records the actual second.
        """
        observed = tick['remaining_seconds']
        entry = dict(index=row.get('index'), unit_id=row['unit_id'],
            remaining_seconds=target, observed_seconds=observed)
        entry.update(self._source_fields(row))
        if bracket:
            entry['bracket'] = dict(
                first=bracket.get('first'), last=bracket.get('last'),
                gauge=None if bracket.get('gauge') is None else round(bracket['gauge'], 3),
                previous=None if bracket.get('previous') is None else round(bracket['previous'], 3))
        self.late_releases.append(entry)
        self._note_release(tick, row,
            None if not bracket else bracket.get('gauge'),
            None if not bracket else bracket.get('previous'))
        player_log.text('打轴器：' + self._step_words(row) + ' 比记录秒晚 '
            + str(max(0, target - observed)) + ' 秒确认到发动。')
        return tick

    def _accept_unconfirmed(self, tick, row, target):
        """Stop the axis when the recorded release was never observed.

        A missed UB means every later SET/AUTO second belongs to a different
        battle state, so continuing would make the whole tail wrong (player
        requirement 2026-11-29). The miss is saved as evidence, the battle is left
        paused for the user by the caller's failure path, and no input is added
        (the program never taps UB cards).
        """
        observed = tick['remaining_seconds']
        entry = dict(index=row.get('index'),
            unit_id=row['unit_id'], remaining_seconds=target,
            observed_seconds=observed)
        entry.update(self._source_fields(row))
        self.unconfirmed_steps.append(entry)
        player_log.text('打轴器：' + self._step_words(row)
            + ' 未在记录秒确认到发动；继续执行会让后面的轴全错，正在暂停战斗等待手动处理。')
        self.save_frame('ub-release-unconfirmed', dict(target=target,
            unit_id=row['unit_id'], remaining=observed, tick=tick,
            **self._source_fields(row)))
        raise RuntimeError('axis_runner_miss:ub_release:'
            + str(target) + ':' + str(row['unit_id']))

    def _countdown_progress(self, progress_at, previous, remaining, target, unit_id,
            source=None):
        """Refresh the countdown progress stamp; stop when the HUD clock is stuck.

        A live battle keeps the countdown moving, and cut-in animations freeze it
        for seconds, so a row is only abandoned when no new second has been read
        for BATTLE_STALL_SECONDS. A slow but advancing countdown is never cut
        short by a wall-clock budget; the Owner grant bounds the whole task.
        """
        now = time.monotonic()
        if previous is None or remaining != previous:
            return now
        stalled = now - progress_at
        if stalled <= BATTLE_STALL_SECONDS:
            return progress_at
        detail = dict(target=target, unit_id=unit_id,
            remaining=remaining, stall_seconds=round(stalled, 1))
        if self.return_mode and type(source) is int:
            detail['source_remaining_seconds'] = source
        self.save_frame('battle-stalled', detail)
        player_log.text('打轴器：战斗读秒连续 ' + str(BATTLE_STALL_SECONDS)
            + ' 秒没有变化，疑似卡住或掉线。')
        raise RuntimeError('axis_runner_axis_stalled:' + str(target) + ':'
            + str(remaining) + ':' + str(round(stalled, 1)))

    def _steps(self):
        display = slots_of(self.request)
        order = units_of(self.request)
        auto = self.request['auto']
        sets = {int(unit): bool(value) for unit, value in self.request['set_by_unit'].items()}
        # Return time shorter than 90 shifts every target by 90 - T; rows whose
        # actual target is zero or below are skipped for this run (always a tail
        # of the saved order). T=90 (ordinary or explicit 130 return mode) keeps
        # the saved rows and targets exactly.
        _, executable, _ = battle_plan(self.request)
        actual = {entry['index']: entry['remaining_seconds'] for entry in executable}
        rows = []
        for index, row in enumerate(self.request['axis']):
            auto = auto if row['auto'] is None else row['auto']
            for unit, value in row['set_by_unit'].items():
                sets[int(unit)] = bool(value)
            if index not in actual:
                continue
            unit_id = row['unit_id']
            step = dict(index=index, remaining_seconds=actual[index],
                unit_id=unit_id,
                slot=None if unit_id == DELAY_UNIT_ID else display.index(unit_id),
                auto=auto, sets={uid: sets[uid] for uid in order},
                delay_ms=row['delay_ms'])
            if self.return_mode:
                step['source_remaining_seconds'] = row['remaining_seconds']
            rows.append(step)
        return rows

    def _axis_evidence(self, executed, total, *, early=False):
        times = self.tick_times
        slowest = sorted(range(len(times)), key=lambda index: times[index], reverse=True)[:5]
        _, _, skipped = battle_plan(self.request)
        return dict(executed=list(executed), total=total, early_end=early, ticks=len(times),
            battle_seconds=self.battle_seconds, offset=self.offset,
            return_mode=self.return_mode,
            source_total=len(self.request['axis']), skipped_steps=len(skipped),
            skipped=list(skipped),
            max_tick_ms=round(max(times), 1) if times else None,
            mean_tick_ms=round(sum(times) / len(times), 1) if times else None,
            slowest_ticks=[dict(tick_ms=round(times[index], 1),
                remaining_seconds=self.tick_clocks[index]) for index in slowest],
            remaining_seconds=self.current_remaining, set_actions=list(self.set_actions),
            speed_reads=list(self.speed_reads), early_releases=list(self.early_releases),
            late_releases=list(self.late_releases),
            unconfirmed_steps=list(self.unconfirmed_steps),
            state_skips=list(self.state_skips),
            clock_reads=dict(hits=getattr(self.characters, 'clock_hits', 0),
                misses=getattr(self.characters, 'clock_misses', 0),
                fresh=getattr(self.characters, 'clock_fresh_reads', 0)),
            monitor_trace=list(self.monitor_trace),
            release_evidence=list(self.release_evidence),
            hud_artifacts=self.hud_artifacts,
            artifact_evidence=list(self.artifact_evidence),
            dim_releases=list(self.dim_releases))

    def _trace(self, remaining, slot, gauge, previous, around=None):
        """Small per-row HUD trace for the run evidence; never affects decisions."""
        if len(self.monitor_trace) >= 6 * 90 * 4:
            return
        self.monitor_trace.append(dict(row=self.current_pending.get('index') if self.current_pending else None,
            remaining_seconds=remaining, previous_second=around, slot=slot,
            gauge=None if gauge is None else round(gauge, 3),
            previous=None if previous is None else round(previous, 3)))

    def _state_changed(self, row):
        return (row['auto'] is not self.current_auto
            or any(self.current_sets.get(uid) is not value
                for uid, value in row['sets'].items()))

    def _leave_pause(self):
        """Click 返回 in the paused menu without reading its SET state."""
        nodes = {'AXLeavePause': dict(recognition='And', all_of=['AXPage_paused'],
            action='Click',
            target=list(self.calibration['pages']['paused']['controls']['resume']),
            next=[], timeout=5000, pre_delay=0, post_delay=300, on_error=[])}
        if self.tasker.resource.override_pipeline(nodes) is False:
            raise RuntimeError('axis_runner_switch_pipeline_rejected')
        self.run('AXLeavePause', click=True, tolerate_failure=True)

    def _settle_battle(self, *, timeout=15):
        """Resume the battle and wait for the frozen cut-in to finish.

        A cut-in frozen by the pause keeps the releasing card dimmed and hides its
        SET badge; the runner has to let the battle advance one countdown second
        before it can pause and read the state again.
        """
        try:
            self._leave_pause()
        except RuntimeError:
            return
        end = time.monotonic() + timeout
        last = None
        while time.monotonic() < end:
            self.checkpoint()
            try:
                tick = self._poll_tick()
            except AxisBattleFinished:
                raise
            except RuntimeError:
                self._reset_read_failures()
                time.sleep(.1)
                continue
            if tick is None:
                time.sleep(.1)
                continue
            if last is not None and tick['remaining_seconds'] != last:
                return
            last = tick['remaining_seconds']
            time.sleep(.1)

    def _countdown_moving(self, *, timeout=8):
        """Wait until the battle countdown advances (no cut-in frozen on screen).

        Pausing during a UB/skill cut-in freezes the releasing card dimmed, so the
        paused menu cannot show its SET badge (2026-11-29 05:25 stop). Waiting for
        the next countdown second avoids that; a long animation falls back to the
        pause + resume retry below.
        """
        end = time.monotonic() + timeout
        first = None
        while time.monotonic() < end:
            self.checkpoint()
            try:
                tick = self._poll_tick()
            except AxisBattleFinished:
                raise
            except RuntimeError:
                self._reset_read_failures()
                time.sleep(.1)
                continue
            if tick is None:
                time.sleep(.05)
                continue
            remaining = tick['remaining_seconds']
            if first is None:
                first = remaining
            elif remaining != first:
                return True
            time.sleep(.12)
        return False

    def _open_pause(self):
        """Pause the battle; only a proven no-input click is retried.

        The first attempt pauses immediately after the release (the axis state
        must reach the game inside the recorded countdown second); only a failed
        read pays the wait below, where the extra second does not matter any more.
        A click whose outcome is unknown is never re-sent: the page is read once
        and the run stops when the pause cannot be confirmed.
        """
        for attempt in range(PAUSE_MAX_ATTEMPTS):
            if attempt:
                self._countdown_moving()
            try:
                self._click_transition('AXOpenMenu', tolerate_failure=True)
            except native.NativeInputNotSent:
                # Proven before the click: the guarded recognition missed, so no
                # input started and the same attempt may be repeated.
                self._poll_tick()
                continue
            except RuntimeError as exc:
                if not _input_outcome_unknown(exc):
                    raise
                # The click may or may not have started. Read the page instead of
                # pressing 菜单 again: an open menu is usable; anything else stops.
                page = self.choose(['AXPage_paused', 'AXPage_battle'], timeout=4000)
                if page != 'AXPage_paused':
                    raise RuntimeError('axis_runner_pause_unverified') from None
                self._pending_transition = None
                try:
                    return self._read_opening()
                except RuntimeError:
                    raise RuntimeError('axis_runner_pause_unverified') from None
            try:
                self.wait(['AXPage_paused'], seconds=PAUSE_SECONDS)
            except RuntimeError:
                # The click was sent and the paused menu never appeared: the
                # outcome is unconfirmed, so pressing 菜单 a second time could
                # double-send input. Fail closed instead.
                raise RuntimeError('axis_runner_pause_unverified') from None
            self._pending_transition = None
            try:
                return self._read_opening()
            except RuntimeError:
                # A UB/skill cut-in can freeze a paused card dimmed, hiding its
                # SET badge (2026-11-29 05:14 live stop). Let the animation finish
                # in a short resumed interval, then pause and read again.
                player_log.text('打轴器：暂停菜单有一张卡片仍在演出，短暂恢复战斗后重试。')
                self._settle_battle()
                continue
        raise RuntimeError('axis_runner_pause_unverified')

    def _apply_step_state(self, row):
        """Apply the row's absolute AUTO/SET state with one paused readback."""
        detected = self.current_remaining
        started = time.monotonic()
        paused = self._open_pause()
        paused_at = time.monotonic()
        state, actions = self._apply_state(paused, target_auto=row['auto'],
            target_sets=dict(row['sets']), target_speed=None)
        self.set_actions.extend(actions)
        # The paused readback is the authority for the slot order: map each SET
        # flag through the order the menu showed, not the saved axis order.
        display = list(state['unit_ids'])
        self.current_auto = state['auto']
        self.current_sets = {uid: flag for uid, flag in zip(display, state['sets'])}
        self.last_applied = dict(actions=list(actions), auto=state['auto'],
            flags=list(state['sets']))
        applied_at = time.monotonic()
        resumed = self._resume_from_pause(state)
        self._clock_diag(row, detected, paused.get('remaining_seconds'), resumed,
            started, paused_at, applied_at)
        return resumed

    def _clock_diag(self, row, detected, paused, resumed, started, paused_at, applied_at):
        """Record the game clock through one state apply.

        The step's state must reach the game in the recorded countdown second;
        every second the clock advances between the release and the actual pause
        shifts every later row and eventually makes the recorded releases miss.
        """
        entry = dict(index=row.get('index'), target=row.get('remaining_seconds'),
            detected=detected, paused=paused,
            resumed=(resumed or {}).get('remaining_seconds'),
            menu_ms=round((paused_at - started) * 1000),
            apply_ms=round((applied_at - paused_at) * 1000),
            resume_ms=round((time.monotonic() - applied_at) * 1000))
        entry.update(self._source_fields(row))
        try:
            with (self.directory / 'clock-diagnostics.jsonl').open('a',
                    encoding='utf-8', newline='') as fh:
                fh.write(json.dumps(entry, ensure_ascii=False) + '\n')
        except OSError:
            pass
        if paused is not None and detected is not None and paused < detected:
            if self.return_mode and type(row.get('source_remaining_seconds')) is int:
                recorded = ('（记录 本次 ' + self._clock_words(row['remaining_seconds'])
                    + '，原 ' + self._clock_words(row['source_remaining_seconds']) + '）')
            else:
                recorded = '（记录 ' + str(row.get('remaining_seconds')) + ' 秒）'
            player_log.text('打轴器：' + self._step_label(row) + ' 暂停时计时已到 '
                + str(paused) + ' 秒' + recorded + '，后面的步骤按实际计时继续核对。')

    def _early_hold(self, rows, position):
        """Whether a release confirmed one second early must be accepted at once.

        Waiting out the recorded second costs that second. A row that then pauses
        to apply a state change, or that is followed within one second by another
        row, would push the pause and/or the next row's own release window past
        the recorded second (2026-11-29 02:10: the wait started a pause at 44 s
        and the next 45 s row could never confirm). Rows with nothing to apply and
        no near follower keep the full recorded second.
        """
        row = rows[position]
        if self._state_changed(row):
            return True
        target = row['remaining_seconds']
        return any(later['remaining_seconds'] in (target, target - 1)
            for later in rows[position + 1:])

    def run_axis(self, resumed):
        """Confirm every recorded UB release, then apply that row's state."""
        # The display order is measured from the battle HUD (the paused readback
        # already had to agree with it before the axis started), never assumed from
        # the saved axis slot order: a party whose slots are arranged differently
        # still maps every UB row to the right gauge instead of failing after the
        # battle has begun.
        display = list(resumed['unit_ids'])
        self.axis_display = display
        self.current_auto = resumed['auto']
        self.current_sets = {uid: flag for uid, flag in zip(display, resumed['sets'])}
        self.last_gauge = [None] * len(display)
        self.pending_drops = {}
        self.early_releases = []
        self.late_releases = []
        self.unconfirmed_steps = []
        self.state_skips = []
        self.release_evidence = []
        self.artifact_evidence = []
        self.hud_artifacts = 0
        self.dim_releases = []
        self.last_frame_gauges = None
        if self.characters is not None:
            self.characters.tick_gauges = None
        rows = self._steps()
        self.axis_total = len(rows)
        executed = []
        if self.return_mode:
            player_log.text('打轴器：开始按轴执行，共 ' + str(len(rows)) + ' 步'
                + '（返时刀本次战斗 ' + str(self.battle_seconds) + ' 秒，整体前移 '
                + str(self.offset) + ' 秒；原轴 ' + str(len(self.request['axis']))
                + ' 步，本场跳过 ' + str(len(self.request['axis']) - len(rows)) + ' 步）。')
        else:
            player_log.text('打轴器：开始按轴执行，共 ' + str(len(rows)) + ' 步。')
        try:
            for position, row in enumerate(rows):
                row['early_hold'] = self._early_hold(rows, position)
                row['late_floor'] = max(0, row['remaining_seconds'] - LATE_RELEASE_SECONDS)
                row['next_target'] = (rows[position + 1]['remaining_seconds']
                    if position + 1 < len(rows) else None)
                self.current_pending = dict(index=row['index'],
                    target=row['remaining_seconds'],
                    **self._source_fields(row))
                player_log.text('打轴器：' + self._step_label(row) + self._step_words(row)
                    + '（当前 ' + self._live_clock_words() + '）；'
                    + self._state_words(row['auto'],
                        [row['sets'][uid] for uid in display]) + '。')
                self._monitor_row(row, display)
                player_log.text('打轴器：' + self._step_label(row) + self._done_words(row) + '。')
                if self._state_changed(row):
                    try:
                        self._apply_step_state(row)
                    except AxisBattleFinished:
                        raise
                    except RuntimeError as exc:
                        # Wrong AUTO/SET state makes every later step belong to a
                        # different battle state; stop and leave the battle paused
                        # for the user instead of continuing a wrong axis (player
                        # requirement 2026-11-29: "错了就是全错").
                        reason = str(exc) or type(exc).__name__
                        self.state_skips.append(dict(index=row['index'],
                            remaining_seconds=row['remaining_seconds'], error=reason,
                            **self._source_fields(row)))
                        player_log.text('打轴器：' + self._step_label(row)
                            + ' SET／AUTO 调整未能完成（' + reason
                            + '）；继续执行会让后面的轴全错，正在暂停战斗等待手动处理。')
                        self.last_applied = None
                        # Keep the confirmed paused state: _open_pause only raises
                        # after it either proved the menu open or could not confirm
                        # it. The run's failure handler (pause_for_user) re-reads
                        # the page and never repeats an unconfirmed menu click, so
                        # resuming here would add a 返回 click and force a second
                        # pause (and could leave the battle running unpaused).
                        raise RuntimeError('axis_runner_state_apply_failed:'
                            + str(row.get('index')) + ':' + reason) from exc
                    if self.last_applied is not None:
                        applied = self.last_applied
                        player_log.text('打轴器：' + self._step_label(row) + '已应用：'
                            + (self._action_words(applied['actions']) or '读回状态')
                            + '；读回 ' + self._state_words(applied['auto'], applied['flags'])
                            + '。')
                        self.last_applied = None
                executed_entry = dict(index=row['index'],
                    remaining_seconds=row['remaining_seconds'], unit_id=row['unit_id'],
                    auto=self.current_auto,
                    set_by_unit={str(uid): value for uid, value in self.current_sets.items()})
                executed_entry.update(self._source_fields(row))
                executed.append(executed_entry)
                self.axis_rows = executed
                self.current_pending = None
        except AxisBattleFinished as exc:
            if exc.step is None:
                exc.step = dict(getattr(self, 'current_pending', None) or {})
            self.axis_evidence = self._axis_evidence(executed, len(rows), early=True)
            raise
        except BaseException:
            # Keep partial tick/step evidence for the stop report.
            self.axis_evidence = self._axis_evidence(executed, len(rows))
            raise
        self.axis_evidence = self._axis_evidence(executed, len(rows))
        return self.axis_evidence

    def _resume_from_pause(self, state, *, timeout=15):
        expected = {key: (list(state[key]) if key == 'sets' else state[key])
                    for key in ('unit_ids', 'sets', 'auto', 'battle_speed')}
        self._param('AXOpeningResume', dict(mode='opening_resume', **expected))
        # A recognition miss before the click is safe to retry (no input started).
        for attempt in range(3):
            self.checkpoint()
            try:
                self.run('AXOpeningResume', click=True)
                break
            except native.NativeInputNotSent:
                if attempt == 2:
                    raise
                time.sleep(.2)
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            self.checkpoint()
            try:
                tick = self._poll_tick()
            except AxisBattleFinished:
                raise
            except RuntimeError:
                time.sleep(.2)
                continue
            if tick is None:
                time.sleep(.05)
                continue
            if tick.get('result') is True:
                raise AxisBattleFinished(tick)
            if tick.get('remaining_seconds') is not None:
                # The paused readback already verified AUTO/SET/speed; the first
                # readable battle tick proves the menu is gone. Waiting for the
                # AUTO marker here costs extra countdown seconds (2026-11-29
                # 09:29 live: ~1.6 s of game clock per step drained the axis).
                return tick
            time.sleep(.1)
        self.save_frame('resume-unverified')
        raise RuntimeError('axis_runner_resume_unverified')

    def pause_at_01(self):
        """Wait for the battle clock to reach 01, pause first, then read damage.

        This is the 结束设置 01暂停 ending: after the axis the runner keeps the
        battle running until the last readable countdown second, immediately
        clicks 菜单 and confirms the paused menu, and only after AXPage_paused is
        confirmed reads the top-left 伤害合计 counter from the in-memory copy of
        the exact 01 frame that ``read_tick`` identified (read-only AXPauseDamage,
        bounded retries; never the later paused/new frame). ``None`` means the
        battle ended before 01 (the caller then falls back to reading the result
        page and staying there). The countdown progress rule is the axis one: a
        clock that never changes is a stall.
        """
        progress_at = time.monotonic()
        while True:
            self.checkpoint()
            try:
                tick = self._poll_tick()
            except AxisBattleFinished:
                return None
            if tick is None:
                time.sleep(MONITOR_SLEEP)
                continue
            remaining = tick['remaining_seconds']
            around = self.last_clock
            self.last_clock = remaining
            progress_at = self._countdown_progress(progress_at, around, remaining,
                PAUSE_AT_SECONDS, DELAY_UNIT_ID)
            if remaining > PAUSE_AT_SECONDS:
                time.sleep(MONITOR_SLEEP)
                continue
            if remaining < PAUSE_AT_SECONDS:
                # The 01 second passed between two reads; the result page is next.
                return None
            # Reaching 01 must not wait for any damage OCR: pause immediately,
            # then read the counter from the frozen paused frame.
            return self._pause_after_01(remaining)

    def _read_paused_damage(self):
        """Read 伤害合计 from the saved 01 frame after the pause is confirmed, read-only."""
        for _ in range(PAUSE_DAMAGE_ATTEMPTS):
            try:
                receipt = self.run('AXPauseDamage', tolerate_failure=True)
                detail = _detail(receipt)
            except Exception:
                continue
            damage = detail.get('damage') if type(detail) is dict else None
            if (type(damage) is int and damage >= 0
                    and DAMAGE.fullmatch(str(damage)) is not None):
                return damage
        return None

    def _pause_after_01(self, remaining):
        """Click 菜单 on the 01-second frame and confirm the paused menu.

        The click is sent once: a guard that hit and clicked but did not show the
        paused menu stops the run instead of pressing 菜单 again, and a click with
        an unknown outcome is never re-sent either (only a proven no-input miss is
        retried). The page is still read after an unknown outcome so an opened menu
        is accepted rather than needlessly stopping the run. 伤害合计 is read only
        after the paused page is confirmed, from the saved 01 frame through the
        read-only AXPauseDamage node; a failed read never undoes the pause.
        """
        for attempt in range(3):
            self.checkpoint()
            try:
                self._click_transition('AXOpenMenu', tolerate_failure=True)
            except native.NativeInputNotSent:
                if attempt == 2:
                    raise RuntimeError('axis_runner_pause_unverified') from None
                continue
            except RuntimeError as exc:
                if not _input_outcome_unknown(exc):
                    raise
            break
        try:
            hit = self.wait(['AXPage_paused'], seconds=PAUSE_SECONDS)
        except RuntimeError:
            hit = None
        if hit != 'AXPage_paused':
            raise RuntimeError('axis_runner_pause_unverified')
        self._pending_transition = None
        damage = self._read_paused_damage()
        player_log.text('打轴器：已按结束设置“01暂停”暂停战斗（倒计时 '
            + str(remaining) + ' 秒，伤害合计 '
            + (str(damage) if type(damage) is int else '读不到') + '）。')
        return dict(remaining_seconds=remaining, damage=damage, paused=True)

    def _confirm_result_reward(self):
        """One attempt per battle, shared by the normal and late overlay paths."""
        self.checkpoint()
        if self.start_scene != START_SCENE_CLAN_FORMAL or self._result_reward_attempted:
            raise RuntimeError('axis_runner_result_reward_unverified')
        self._result_reward_attempted = True
        # Keep this fence even on a missing receipt. Cleanup must never replay
        # a reward click or send 下一步 while its outcome is unknown.
        self._pending_transition = 'AXResultRewardConfirm'
        player_log.text('打轴器：检测到“获得挑战报酬”弹窗，正在确认并核对后续页面。')
        self.run('AXResultRewardConfirm', click=True)

    def _await_clear_result(self, *, seconds=10):
        try:
            self.wait(['AXPage_result_clear'], seconds=seconds)
        except RuntimeError as exc:
            if not str(exc).startswith('axis_runner_page_timeout:'):
                raise
            raise RuntimeError('axis_runner_result_reward_unverified') from exc
        self.checkpoint()
        self._pending_transition = None

    def wait_result(self, *, seconds=RESULT_SECONDS, next_step=True):
        """Poll the battle tick until the calibrated result page is up.

        ``next_step`` selects the log line only: the 结算页 / 01暂停 endings read
        the page and stop there, while the full flow goes on to 下一步.
        """
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            self.checkpoint()
            try:
                tick = self._tick()
            except RuntimeError:
                tick = None
            self.checkpoint()
            if tick is not None and tick.get('result') is True:
                if self.start_scene == START_SCENE_CLAN_FORMAL:
                    page = self.wait(['AXPage_result_reward', 'AXPage_result_clear'],
                        seconds=min(10, max(0, deadline - time.monotonic())))
                    if page == 'AXPage_result_reward':
                        self._confirm_result_reward()
                        self._await_clear_result(seconds=min(10, max(0, deadline - time.monotonic())))
                page = _detail(self.run('AXResultRead'))
                if next_step:
                    player_log.text('打轴器：已读取战斗结果页，正在确认返回页面。')
                else:
                    player_log.text('打轴器：已读取战斗结果页，按结束设置停在结果页，不点击“下一步”。')
                return page
            time.sleep(.2)
        self.save_frame('result-unverified', dict(ticks=self.tick_count))
        player_log.text('打轴器：未能确认战斗结果页。')
        raise RuntimeError('axis_runner_result_unverified')

    def return_to_list(self, *, seconds=RETURN_SECONDS, clan=False):
        """Press 下一步 on the result page and confirm the page it returned to.

        The training-ground run returns to the training-ground list; team-battle
        training mode returns to its boss-selection dialog; the guild-battle
        run must return to its lobby or boss page.
        """
        self.checkpoint()
        if self._pending_transition in ('AXResultNext', 'AXResultRewardConfirm'):
            raise RuntimeError('axis_runner_return_unverified')
        try:
            self._click_transition('AXResultNext')
        except native.NativeInputNotSent:
            raise RuntimeError('axis_runner_return_unverified') from None
        if clan:
            targets = ['AXPage_clan_lobby', 'AXPage_boss_detail']
        else:
            targets = ['AXPage_training_list', 'AXPage_training_mode', 'AXPage_boss_detail']
        formal = clan and self.start_scene == START_SCENE_CLAN_FORMAL
        pages = [*targets, 'AXPage_result_clear']
        if formal:
            pages.insert(0, 'AXPage_result_reward')
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            self.checkpoint()
            hit = self.choose(pages, timeout=4000)
            self.checkpoint()
            if time.monotonic() >= deadline:
                break
            if formal and hit == 'AXPage_result_reward' and not self._result_reward_attempted:
                self._confirm_result_reward()
                continue
            if (formal and hit == 'AXPage_result_clear'
                    and self._pending_transition == 'AXResultRewardConfirm'):
                # Only a positively identified, unobstructed result after a
                # late reward can call for a second 下一步. A direct return to
                # the lobby or a missed frame never calls for another input.
                try:
                    self._click_transition('AXResultNext')
                except native.NativeInputNotSent:
                    raise RuntimeError('axis_runner_return_unverified') from None
                continue
            # Both scenes share the same detail controls. Only the guild page
            # has the mode label. A miss keeps the pending transition intact.
            if hit in targets and (not clan or hit != 'AXPage_boss_detail' or self.clan_start()):
                self.checkpoint()
                self._pending_transition = None
                player_log.text('打轴器：已确认“下一步”返回'
                    + {'AXPage_training_list': '训练场列表',
                       'AXPage_boss_detail': '魔物详情页',
                       'AXPage_clan_lobby': '会战页面',
                       'AXPage_training_mode': '训练模式弹窗'}[hit] + '。')
                return hit
            time.sleep(.2)
        player_log.text('打轴器：未能确认“下一步”后的返回页面。')
        raise RuntimeError('axis_runner_return_unverified')

    def cleanup(self, *, next_step=True, battle_ended=False):
        """Best-effort return to the training-ground list; never retries a failed input.

        ``next_step=False`` is used by the 结算页 / 01暂停 endings: a result page
        reached on the early-end failure path is left as-is instead of pressing
        下一步, because that ending deliberately stops there.
        """
        evidence = dict(attempted=True, page=None)
        try:
            formal = self.start_scene == START_SCENE_CLAN_FORMAL
            result_pages = (['AXPage_result_reward', 'AXPage_result_clear'] if formal
                            else ['AXPage_result'])
            for _ in range(4):
                self.checkpoint()
                hit = self.choose(['AXPage_boss_detail', 'AXPage_training_list', 'AXPage_formation',
                    'AXPage_battle', 'AXPage_paused', 'AXPage_abandon', 'AXPage_character_detail',
                    *result_pages, 'AXPage_extension'], timeout=4000)
                self.checkpoint()
                if hit == 'AXPage_result_clear':
                    hit = 'AXPage_result'
                evidence['page'] = hit
                # An early end already proved the battle was over. A stale HUD
                # or menu must never trigger a new pause or an abandon sequence.
                if self._pending_transition or (battle_ended and hit != 'AXPage_result'):
                    return evidence
                if hit in ('AXPage_boss_detail', 'AXPage_training_list'):
                    return evidence
                if hit == 'AXPage_extension':
                    # The extension-time dialog blocked the start; answer it and
                    # let the next loop step handle the formation page.
                    try:
                        self.run('AXExtensionSkip', click=True)
                    except native.NativeInputNotSent:
                        break
                    self.wait(['AXPage_formation'], seconds=RETURN_SECONDS)
                    continue
                if hit == 'AXPage_character_detail':
                    self.run('AXDetailConfirm', click=True)
                    continue
                if hit == 'AXPage_result_reward':
                    # Cleanup is entered after a failure. Only the normal
                    # result/return flow may initiate a reward confirmation.
                    return evidence
                if hit == 'AXPage_result':
                    if not next_step:
                        # The 结算页 / 01暂停 ending stops on the result page.
                        evidence['page'] = hit
                        return evidence
                    # The battle already ended; 下一步 leaves the result page.
                    if self.start_scene in (START_SCENE_CLAN_SIMULATION, START_SCENE_CLAN_FORMAL):
                        evidence['page'] = self.return_to_list(clan=True)
                        return evidence
                    try:
                        self._click_transition('AXResultNext')
                    except native.NativeInputNotSent:
                        break
                    evidence['page'] = self.wait(['AXPage_training_list', 'AXPage_boss_detail'],
                        seconds=RETURN_SECONDS)
                    self._pending_transition = None
                    return evidence
                if hit == 'AXPage_formation':
                    self.run('AXCancel', click=True)
                    self.wait(['AXPage_boss_detail'], seconds=8)
                    continue
                if hit == 'AXPage_battle':
                    self.run('AXOpenMenu', click=True)
                    self.wait(['AXPage_paused'], seconds=8)
                    continue
                if hit == 'AXPage_paused':
                    self.run('AXAbandon', click=True)
                    self.wait(['AXPage_abandon'], seconds=8)
                    continue
                if hit == 'AXPage_abandon':
                    # Abandoning can route through the result page before the list.
                    self.run('AXAbandonConfirm', click=True)
                    self.wait(['AXPage_training_list', 'AXPage_result'], seconds=RETURN_SECONDS)
                    continue
                break
        except Exception as exc:
            evidence['error'] = str(exc) or type(exc).__name__
        return evidence

    def pause_for_user(self):
        """Leave a live battle paused for the user; never abandons the battle."""
        evidence = dict(attempted=True, paused=False, page=None)
        try:
            for _ in range(3):
                hit = self.choose(['AXPage_battle', 'AXPage_paused', 'AXPage_result',
                    'AXPage_training_list', 'AXPage_boss_detail'], timeout=3000)
                evidence['page'] = hit
                if hit == 'AXPage_paused':
                    evidence['paused'] = True
                    return evidence
                if self._pending_transition:
                    return evidence
                if hit == 'AXPage_battle':
                    try:
                        self.run('AXOpenMenu', click=True, tolerate_failure=True)
                    except native.NativeInputNotSent:
                        continue
                    except RuntimeError as exc:
                        if not _input_outcome_unknown(exc):
                            raise
                        # The click may have started; read the page instead of
                        # re-sending it. The readback decides the popup.
                        page = self.choose(['AXPage_paused', 'AXPage_battle'], timeout=3000)
                        evidence['page'] = page
                        evidence['paused'] = page == 'AXPage_paused'
                        return evidence
                    try:
                        evidence['paused'] = (self.wait(['AXPage_paused'],
                            seconds=PAUSE_SECONDS) == 'AXPage_paused')
                    except RuntimeError:
                        evidence['paused'] = False
                    return evidence
                return evidence
        except BaseException as exc:
            evidence['error'] = str(exc) or type(exc).__name__
        return evidence

    def run_startup(self):
        """Run the opening flow and then the saved axis; never raises after cleanup."""
        result = dict(outcome='stopped', supported_chain_complete=False, battle_start='not_sent',
            inputs=[], axis_steps=len(self.request['axis']), team=None, opening=None, actions=[],
            resumed=None, pause_seconds=None, cleanup=None, stars_verified=False,
            axis=None, result_page=None, returned_to_list=False, pause=None,
            paused_for_user=False, start_page=None, start_scene=self.start_scene,
            start_variant=None, return_page=None, end_mode=self.end_mode,
            battle_seconds=self.battle_seconds, offset=self.offset,
            return_mode=self.return_mode,
            source_total=len(self.request['axis']), skipped_steps=0)
        clan = False
        try:
            seconds = self.battle_seconds
            if (type(seconds) is not int
                    or not MIN_BATTLE_SECONDS <= seconds <= MAX_BATTLE_SECONDS
                    or (self.return_mode and self.start_scene not in RETURN_TIME_SCENES)
                    or (not self.return_mode and seconds != 90)):
                raise RuntimeError('axis_runner_battle_seconds_invalid:' + str(seconds))
            if self.return_mode and self.start_page != START_PAGE_FORMATION:
                raise RuntimeError('axis_runner_battle_seconds_start_page_invalid:'
                    + str(self.start_page))
            speed = self.request['battle_speed']
            if speed not in EXECUTION_SPEEDS:
                raise RuntimeError('axis_runner_speed_unsupported:' + str(speed))
            for step in self.request['axis']:
                if step['remaining_seconds'] > MAX_EXECUTABLE_SECONDS:
                    raise RuntimeError('axis_runner_step_seconds_unsupported:'
                        + str(step['remaining_seconds']))
            plan_offset, executable, skipped = battle_plan(self.request)
            result['offset'] = plan_offset
            result['skipped_steps'] = len(skipped)
            if self.return_mode:
                player_log.text('打轴器：返时刀本次战斗 ' + str(seconds)
                    + ' 秒（原 90 秒 → 整体前移 ' + str(plan_offset) + ' 秒）；原轴 '
                    + str(len(self.request['axis'])) + ' 步，本场可执行 '
                    + str(len(executable)) + ' 步，跳过 ' + str(len(skipped))
                    + ' 步（跳过的步骤不触发、不改轴）。')
            # Zero executable steps is refused for return mode only (including
            # explicit 130): an ordinary unfilled 90-second run keeps the old
            # behaviour, where an empty axis simply runs its startup and ends.
            if self.return_mode and not executable:
                raise RuntimeError('axis_runner_no_executable_steps:' + str(seconds))
            self.configure()
            try:
                page = self.wait(self._start_pages(), seconds=5)
            except RuntimeError as exc:
                # A page this runner has no calibrated label for (for example the
                # guild-battle simulation detail) makes the read-only start scan
                # outlast the 5 s probe, so the borrowed Context reports a deadline
                # instead of the page classification. Nothing here can send input,
                # so surface the actionable start-page refusal instead.
                if str(exc) == 'Context deadline exceeded after synchronous return; outcome unknown':
                    raise RuntimeError('axis_runner_start_page_invalid:AXUnknown') from exc
                raise
            result['start_page'] = page
            if self.start_page == START_PAGE_FORMATION:
                if page != 'AXPage_formation':
                    player_log.text('打轴器：当前页面不是队伍编组页，本次未发出任何输入。')
                    raise RuntimeError('axis_runner_start_page_invalid:' + page)
                clan, variant = self._formation_start_scene()
                result['start_variant'] = variant
                player_log.text('打轴器：' + self._formation_start_words())
                player_log.text('打轴器：已进入队伍编组页，正在核对编队。')
                if self.start_scene == START_SCENE_CLAN_FORMAL:
                    player_log.text(self._formal_start_warning())
            else:
                if page != 'AXPage_boss_detail':
                    player_log.text('打轴器：当前页面不是魔物详情页，本次未发出任何输入。')
                    raise RuntimeError('axis_runner_start_page_invalid:' + page)
                # The guild-battle simulation detail page and the training-ground
                # detail page share title and 挑战 button; only the guild one shows
                # 行会模式. Formal clan-battle pages reach the same formation page;
                # the explicit formal scene still runs its read-only formation
                # check before any party input.
                clan, variant = self._boss_detail_start_scene()
                result['start_variant'] = variant
                player_log.text('打轴器：' + self._boss_detail_start_words(clan))
                player_log.text('打轴器：正在点击“挑战”，进入队伍编组页。')
                self.run('AXChallenge', click=True)
                try:
                    self.wait(['AXPage_formation'], seconds=10)
                except RuntimeError:
                    # The guild battle can ask whether to spend extension time first;
                    # answer 不使用延长时间 so the axis keeps its standard 90 seconds.
                    if self.choose(['AXPage_extension'], timeout=2000) != 'AXPage_extension':
                        raise
                    player_log.text('打轴器：检测到“确认使用延长时间”，本次选择不使用延长，按标准 90 秒战斗执行。')
                    self.run('AXExtensionSkip', click=True)
                    self.wait(['AXPage_formation'], seconds=40)
                player_log.text('打轴器：已进入队伍编组页，正在核对编队。')
                if clan:
                    if self.start_scene == START_SCENE_CLAN_FORMAL:
                        player_log.text(self._formal_start_warning())
                        # Same read-only formal-formation proof as the formation-page
                        # entry: verify the visible label before editing the party.
                        self._require_formal_formation()
                    else:
                        self.require_clan_simulation()
                        player_log.text('打轴器：已确认是公会战模拟战编队。')
                else:
                    self._require_training_formation()
            result['team'] = self.form_team()
            manual = not self._can_send_start()
            result['player_start_required'] = manual
            if manual:
                self.battle_start = 'awaiting_player'
                player_log.text('打轴器：五人编队已就绪。编队页无法区分训练和正式战，'
                    '请确认是训练后在 90 秒内手动点“战斗开始”。')
            else:
                if self.return_mode and self.start_scene == START_SCENE_CLAN_SIMULATION:
                    player_log.text(SIMULATION_RETURN_NOTICE.format(
                        seconds=self.battle_seconds, offset=self.offset,
                        wait=AUTO_START_TIMEOUT))
                player_log.text('打轴器：五人编队已就绪，正在点击开始按钮。')
                try:
                    self.run('AXStartBattle', click=True)
                except native.NativeInputNotSent:
                    if self.start_scene != START_SCENE_CLAN_FORMAL:
                        raise
                    player_log.text(FORMAL_START_UNVERIFIED)
                    raise RuntimeError('axis_runner_formal_start_unverified') from None
            self._await_battle(clan=clan, manual=manual)
            remaining = self.read_clock()
            result['pause_seconds'] = remaining
            opening_low = (self.battle_seconds - 5 if self.return_mode
                else OPENING_MIN_SECONDS + 1)
            opening_high = (self.battle_seconds if self.return_mode
                else OPENING_MAX_SECONDS)
            if not opening_low <= remaining <= opening_high:
                player_log.text('打轴器：错过了开局暂停窗口（剩余 '
                    + str(remaining) + ' 秒），已停止且不补点。')
                raise RuntimeError('axis_runner_opening_window_missed:' + str(remaining))
            result['battle_start'] = self.battle_start
            player_log.text('打轴器：已开战（剩余 ' + str(remaining)
                + ' 秒），正在暂停并设置开局。')
            self._click_transition('AXOpenMenu')
            self.wait(['AXPage_paused'], seconds=10)
            self._pending_transition = None
            opening = self._read_opening()
            result['opening_before'] = opening
            player_log.text('打轴器：开局暂停读到 '
                + self._state_words(opening['auto'], opening['sets']) + '，正在设置。')
            final, actions = self._apply_opening(opening)
            result.update(opening=final, actions=actions)
            player_log.text('打轴器：开局设置完成'
                + ('：' + self._action_words(actions) if actions else '（与保存一致，无需调整）')
                + '；读回 ' + self._state_words(final['auto'], final['sets']) + '。')
            result['resumed'] = self.resume_battle(final)
            player_log.text('打轴器：开局设置已生效，开始按轴执行。')
            result['axis'] = self.run_axis(result['resumed'])
            mode = self.end_mode
            if mode == END_MODE_PAUSE_01:
                # 01暂停: keep the battle running, stop it on the 01-second frame
                # and read the damage counter; when the battle ends first, the
                # result page is read and the run stays there (下一步 is not sent).
                player_log.text('打轴器：轴已执行完，等待倒计时到 01 秒后暂停。')
                pause = self.pause_at_01()
                if pause is None:
                    player_log.text('打轴器：战斗在倒计时到 01 秒前结束，正在读取结果页。')
                    result['result_page'] = self.wait_result(next_step=False)
                else:
                    result['pause'] = pause
            else:
                if mode == END_MODE_RESULT:
                    player_log.text(
                        '打轴器：轴已执行完，等待战斗结果页（按结束设置“结算页”停在结果页）。')
                else:
                    player_log.text('打轴器：轴已执行完，等待战斗结束。')
                result['result_page'] = self.wait_result(next_step=(mode == END_MODE_FULL))
                if mode == END_MODE_FULL:
                    result['return_page'] = self.return_to_list(clan=clan)
                    result['returned_to_list'] = result['return_page'] == 'AXPage_training_list'
            result['outcome'] = 'complete'
            result['supported_chain_complete'] = True
        except AxisBattleFinished as exc:
            pending = exc.step or {}
            result['axis'] = self.axis_evidence
            evidence = result['axis'] or {}
            reason = ('axis_runner_battle_finished_early:step=' + str(pending.get('index'))
                + ':remaining=' + str(self.current_remaining))
            result['early_end'] = dict(reason=reason, step=pending.get('index'),
                executed=len(evidence.get('executed') or []),
                total=evidence.get('total'))
            player_log.text('打轴器：战斗在轴走完前结束，正在读取结果页。')
            mode = self.end_mode
            try:
                result['result_page'] = self.wait_result(seconds=BATTLE_END_SECONDS,
                    next_step=(mode == END_MODE_FULL))
                if mode == END_MODE_FULL:
                    result['return_page'] = self.return_to_list(clan=clan)
                    result['returned_to_list'] = (
                        result['return_page'] == 'AXPage_training_list')
            except Exception as inner:
                result['error'] = reason
                result['exit_error'] = str(inner) or type(inner).__name__
                if self.battle_start == 'sent' or self.inputs:
                    result['cleanup'] = self.cleanup(next_step=(mode == END_MODE_FULL),
                        battle_ended=True)
                if result['cleanup'] is None:
                    result['result_page'] = None
            else:
                # The battle ended on its own (timer / boss defeated): the runner
                # still read the result, so the task finished without manual
                # handling. Report it as complete with an early-end warning
                # instead of pausing for the user (the user's unattended-run
                # requirement).
                result['outcome'] = 'complete'
                result['supported_chain_complete'] = False
                result_words = result_page_text(result.get('result_page'))
                if mode == END_MODE_FULL:
                    result['cleanup'] = dict(attempted=True,
                        page=result['return_page'], battle_ended=True)
                    player_log.text('打轴器：战斗在轴走完前结束（'
                        + str(len(evidence.get('executed') or [])) + '/'
                        + str(evidence.get('total')) + ' 步），已读取结果页并返回；'
                        + result_words + '；本次无需人工处理。')
                else:
                    # 结算页 / 01暂停: the end setting stops on the result page, so
                    # 下一步 is never clicked. The ending page is recorded as the
                    # cleanup evidence so the early end still counts as a clean
                    # finish without changing _axis_early_end_clean.
                    result['return_page'] = None
                    result['returned_to_list'] = False
                    result['cleanup'] = dict(attempted=True, page='AXPage_result',
                        battle_ended=True)
                    player_log.text('打轴器：战斗在轴走完前结束（'
                        + str(len(evidence.get('executed') or [])) + '/'
                        + str(evidence.get('total')) + ' 步），已读取结果页并停留在结果页；'
                        + result_words + '；本次无需人工处理。')
        except Exception as exc:
            result['error'] = str(exc) or type(exc).__name__
            result['axis'] = self.axis_evidence
            result['readback'] = self.readback_failure
            self.save_frame('stopped', dict(error=result['error'], ticks=self.tick_count,
                character_error=getattr(self.characters, 'last_error', None),
                readback=self.readback_failure))
            if (self.battle_start in ('sent', 'player_observed')
                    or (self.inputs and self.battle_start != 'awaiting_player')):
                # Leave a live battle paused for the user instead of abandoning it,
                # and raise a visible notice for the GUI popup.
                result['pause'] = self.pause_for_user()
                result['paused_for_user'] = bool(result['pause'].get('paused'))
                if result['paused_for_user']:
                    player_log.notice('打轴器已暂停战斗：'
                        + _stop_notice(result['error'], self.readback_failure))
            if not result['paused_for_user']:
                player_log.text('打轴器：' + _stop_notice(result['error'], self.readback_failure))
        result['inputs'] = list(self.inputs)
        result['battle_start'] = self.battle_start
        if self.characters is not None and result['outcome'] != 'complete':
            result['character_error'] = self.characters.last_error
        return result
