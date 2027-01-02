"""Maa same-frame scene runtime adapted from the pinned upstream classifier.

Upstream: wbero/limingjie-assistant, LabyrinthEntryClassifier / EntryRecognitionSession.
Adapted source code: CC BY-NC-SA 4.0. Template imagery keeps its separate rights.
NCC scores are evidence scores, not probabilities. A scene never proves identity,
route reachability, a fresh run or a completed run by itself.
"""
from dataclasses import dataclass
from pathlib import Path
import json,math,re,time,unicodedata
from maa.custom_recognition import CustomRecognition
from .. import native, ocr_texts, player_log
from ..frame_recognition import frame_pixel_sha256, same_frame_context
from .batch import BatchStopped
from .ocr_evidence import remember as _remember_evidence, remember_many as _remember_evidence_many
from .readback import single_task_node
from .timing import Timings
from .session import reconnect_pipeline
from .area import area_pipeline

NODE='LabySceneObserved'
NAME='LabyrinthScene'
# Full-page OCR can exceed 10s; the caller's shorter business deadline still wins.
OBSERVATION_TIMEOUT_SECONDS=20
# A wait may re-read one frame after its native dispatch was stopped and proved
# idle. The retry repeats only the observation, never an input, and shares the
# same business deadline.
SCENE_READ_STALL_RETRIES=1
REWARD_CONNECTION_TIMEOUT_SECONDS=60
ITEM_REWARD_TRANSITION_TIMEOUT_SECONDS=12
_NATIVE_WAIT_DEADLINES = {
    'Native task exceeded 90 seconds or inspection deadline': '原生任务运行超时',
    'Inspection deadline exceeded before task input': '原生任务尚未派发',
    'Context deadline exceeded after synchronous return; outcome unknown': '同步原生任务超时',
}
# Pinned upstream LabyrinthEntryActionPlanner.characterAcquisitionTimeoutMillis
# (30_000): the owned acquisition driver may have to skip several entrance
# animations before the actual joined page exists. The 12s joined-read budget
# only fits once that page is on screen; charging the whole animation phase to it
# stopped a slow field run (role_reward, animation setting unavailable) exactly
# as the last skip was confirmed.
ASSETS=Path(__file__).resolve().parents[3]/'assets/resource/image/labyrinth'
_OCR={
 'AREA':(r'^[1-5]$',[430,42,30,32]),
 'WIN':(ocr_texts.text('common.win'),[450,0,400,190]),
 'LOSE':(ocr_texts.text('common.lose'),[450,0,400,190]),
 'DEFEAT':(ocr_texts.text('labyrinth.battle_defeat_title'),[450,0,400,190]),
 'NO_REWARD_TITLE':(ocr_texts.text('common.confirm'),[520,165,240,70]),
 'NO_REWARD_BODY':(ocr_texts.text('labyrinth.no_reward.body'),[510,320,270,80]),
 'NEXT':(ocr_texts.text('labyrinth.next_step'),[350,600,890,110]),
 'RETRY':(ocr_texts.text('labyrinth.retry'),[936,623,288,74]),
 'REVIVE_NEXT':(ocr_texts.text('labyrinth.next_step'),[936,623,288,74]),
 'DAMAGE_REPORT':(ocr_texts.text('labyrinth.damage_report'),[1020,25,230,60]),
 'FREE_ROLE_TITLE':(ocr_texts.text('labyrinth.roster_title'),[470,25,360,60]),
 'FREE_ROLE_PROMPT':(ocr_texts.text('labyrinth.free_role.prompt'),[410,85,490,50]),
 'CHEST_ANIMATION':(ocr_texts.text('labyrinth.chest.animation_title'),[430,25,420,120]),
 'END':(ocr_texts.text('labyrinth.battle_end'),[620,600,290,115]),
 'MOVE_TITLE':(ocr_texts.text('labyrinth.move_confirm_title'),[490,170,320,55]),
 # The native detector may split the destination into adjacent boxes or join
 # its second line “确定吗？”. Parse the whole sentence after reading this ROI.
 'MOVE_DESCRIPTION':(r'.+',[430,375,450,62]),
 'MOVE_CANCEL':(ocr_texts.text('common.cancel'),[375,460,245,70]),
 'MOVE_CONFIRM':(ocr_texts.text('common.confirm'),[670,460,250,70]),
 'CONFIRM':(ocr_texts.text('common.confirm'),[340,380,700,280]),
 'CANCEL':(ocr_texts.text('common.cancel'),[240,420,400,200]),
 'BOSS':(ocr_texts.text('labyrinth.challenge.boss'),[0,0,750,170]),
 'NORMAL':(ocr_texts.text('labyrinth.challenge.normal'),[0,0,750,170]),
 'EXTREME':(ocr_texts.text('labyrinth.challenge.extreme'),[0,0,750,170]),
 'SCORE_DETAIL':(ocr_texts.text('labyrinth.score_detail'),[145,290,220,55]),
 'CLEAR':(ocr_texts.text('labyrinth.clear_title'),[230,100,820,490]),
 'TEAM_TITLE':(ocr_texts.text('labyrinth.team_title'),[450,20,380,75]),
 'MEMBERS_WORD':(ocr_texts.text('labyrinth.team_members_exact'),[60,495,225,50]),
 'START_WORD':(ocr_texts.text('labyrinth.battle_start'),[1035,565,205,90]),
 # Start at the text, past the blue diamond which OCR can read as '?'.
 'BOSS_MEMBER':(ocr_texts.text('labyrinth.team.boss_member'),[81,495,204,50]),
 'BOSS_TAB1':(ocr_texts.pattern('labyrinth.team.boss_tab',{'tab':1}),[65,100,130,43]),
 'BOSS_TAB2':(ocr_texts.pattern('labyrinth.team.boss_tab',{'tab':2}),[223,100,130,43]),
 'BOSS_TAB3':(ocr_texts.pattern('labyrinth.team.boss_tab',{'tab':3}),[381,100,130,43]),
 'REST':(ocr_texts.text('labyrinth.rest.marker'),[280,0,720,230]),
 'REST_BUTTON':(ocr_texts.text('labyrinth.rest.button'),[370,500,530,190]),
 'TRANSITION':(ocr_texts.text('labyrinth.area_transition'),[290,400,700,250]),
 'CHEST_TITLE':(ocr_texts.text('labyrinth.chest.title'),[350,0,590,120]),
 'DATE':(ocr_texts.text('schedule.day_change_title'),[470,130,350,100]),
 'DISCONNECT':(reconnect_pipeline()['LabyDisconnectCode6002']['expected'],[320,150,650,240]),
 'JOINED':(ocr_texts.text('labyrinth.joined_title'),[400,40,480,180]),
 'JOINED_CLOSE':(ocr_texts.text('common.close'),[380,490,530,190]),
 'ITEM_TITLE':(ocr_texts.text('labyrinth.item_reward.title'),[380,0,540,220]),
 'ITEM_CLOSE':(ocr_texts.text('common.close'),[350,490,590,220]),
 # Reuse the shop anchor ROI for its native text target; chrome is not clickable.
 'SHOP_CLOSE':(ocr_texts.text('common.close'),[947,600,287,77]),
}
_OCR_EVIDENCE={
 'WIN':('common.win',None),
 'LOSE':('common.lose',None),
 'DEFEAT':('labyrinth.battle_defeat_title',None),
 'NO_REWARD_TITLE':('common.confirm',None),
 'NO_REWARD_BODY':('labyrinth.no_reward.body',None),
 'NEXT':('labyrinth.next_step',None),
 'RETRY':('labyrinth.retry',None),
 'REVIVE_NEXT':('labyrinth.next_step',None),
 'DAMAGE_REPORT':('labyrinth.damage_report',None),
 'FREE_ROLE_TITLE':('labyrinth.roster_title',None),
 'FREE_ROLE_PROMPT':('labyrinth.free_role.prompt',None),
 'CHEST_ANIMATION':('labyrinth.chest.animation_title',None),
 'END':('labyrinth.battle_end',None),
 'MOVE_TITLE':('labyrinth.move_confirm_title',None),
 'MOVE_CANCEL':('common.cancel',None),
 'MOVE_CONFIRM':('common.confirm',None),
 'CONFIRM':('common.confirm',None),
 'CANCEL':('common.cancel',None),
 'BOSS':('labyrinth.challenge.boss',None),
 'NORMAL':('labyrinth.challenge.normal',None),
 'EXTREME':('labyrinth.challenge.extreme',None),
 'SCORE_DETAIL':('labyrinth.score_detail',None),
 'CLEAR':('labyrinth.clear_title',None),
 'TEAM_TITLE':('labyrinth.team_title',None),
 'MEMBERS_WORD':('labyrinth.team_members_exact',None),
 'START_WORD':('labyrinth.battle_start',None),
 'BOSS_MEMBER':('labyrinth.team.boss_member',None),
 'BOSS_TAB1':('labyrinth.team.boss_tab',{'tab':1}),
 'BOSS_TAB2':('labyrinth.team.boss_tab',{'tab':2}),
 'BOSS_TAB3':('labyrinth.team.boss_tab',{'tab':3}),
 'REST':('labyrinth.rest.marker',None),
 'REST_BUTTON':('labyrinth.rest.button',None),
 'TRANSITION':('labyrinth.area_transition',None),
 'CHEST_TITLE':('labyrinth.chest.title',None),
 'DATE':('schedule.day_change_title',None),
 'DISCONNECT':('disconnect.error_code_6002',None),
 'JOINED':('labyrinth.joined_title',None),
 'JOINED_CLOSE':('common.close',None),
 'ITEM_TITLE':('labyrinth.item_reward.title',None),
 'ITEM_CLOSE':('common.close',None),
 'SHOP_CLOSE':('common.close',None),
}
_OWNER_NODE_KEYS={
 'LabyNormalChallengeButton':'common.challenge',
 'LabyCompactChallengeMap':'labyrinth.compact_map',
}
_BATTLE_WORDS=('WIN','LOSE','DEFEAT')
BATTLE_MENU=(ocr_texts.text('labyrinth.menu'), (1138,12,134,44))
BATTLE_TIMER=(r'^[0-9]{1,2}[:：][0-5][0-9]$', (1040,13,90,40))
_BOSS_STRIP=[81,502,74,30]
_BOSS_STRIP_SCORE=.90
# Long names can move the left ornament. The wider search is reserved for
# an already advanced link entrance and needs its own same-frame name check.
_LINK_PLATE_ROI = [705, 532, 240, 95]
_LINK_NAME_ROI = [810, 532, 465, 95]
_LINK_PLATE_SCORE = .93
# Large, centered total between RESULT and the three small reward counters.
# The first read must find a single text box; the second reads the whole line.
_TOTAL_ROIS = ((487, 130, 307, 70), (502, 128, 276, 77))
_TOTAL_PATTERN = r'^[1-9][0-9]{0,2}[,，]?[0-9]{3}$'
_TOTAL_THRESHOLD = .90
# Each term is a required same-frame anchor. Alternative tuples are disjunctions.
_RULES={
 'shop_confirmation':(('SHOP_TITLE','SHOP_PURCHASE_CONFIRMATION_TITLE'),),
 'shop_complete':(('SHOP_TITLE','SHOP_PURCHASE_COMPLETE_TITLE'),),
 'shop_exit_confirmation':(('SHOP_TITLE','SHOP_EXIT_CONFIRMATION_TITLE'),),
 'shop':(('SHOP_TITLE','SHOP_INSTRUCTION','SHOP_CLOSE'),),
 'boss_summary':(('WIN','BATTLE_RESULT_BOSS_SUMMARY_NEXT_BUTTON'),),
 'battle_victory':(('WIN','NEXT'),('WIN','BATTLE_RESULT_NEXT_BUTTON'),('BATTLE_RESULT_REWARD_BANNER','BATTLE_RESULT_NEXT_BUTTON')),
 'battle_defeat':(('LOSE','END'),('LOSE',),('DEFEAT',),('BATTLE_DEFEAT_TITLE',)),
 'final_clear':(('RUN_RESULT_LOGO','RUN_CLEAR_BADGE','RUN_RESULT_CLOSE_BUTTON'),('CLEAR',)),
 'score_result':(('RUN_RESULT_LOGO','RUN_RESULT_CLOSE_BUTTON'),('RUN_RESULT_LOGO','NEXT')),
 'chest':(('RUN_CLEAR_CHEST_RESULT_TITLE','RUN_CLEAR_CHEST_CONFIRM_BUTTON'),('CHEST_TITLE','CONFIRM')),
 'item_reward':(('ITEM_REWARD_TITLE','ITEM_REWARD_INSTRUCTION','ITEM_REWARD_CLOSE'),('RELIC_EFFECT_RESULT_TITLE','RELIC_EFFECT_RESULT_CLOSE'),('ITEM_TITLE','ITEM_CLOSE'),('NO_REWARD_TITLE','NO_REWARD_BODY','CONFIRM')),
 'joined':(('JOINED_HEADER_STANDARD','JOINED_CLOSE_STANDARD'),('JOINED','JOINED_CLOSE')),
 'link_reward':(('LINK_CHOICE_TITLE','LINK_CHOICE_INSTRUCTION','LINK_CHOICE_REMAINING'),),
 'relic_reward':(('LINK_CHOICE_TITLE','RELIC_CHOICE_INSTRUCTION','LINK_CHOICE_REMAINING'),),
 'role_reward':(('ROLE_REWARD_TITLE','ROLE_REWARD_INSTRUCTION'),),
 'free_role_reward':(('FREE_ROLE_TITLE','FREE_ROLE_PROMPT'),('SELECTION_HEADER_STANDARD','INVITE_DISABLED_STANDARD'),('SELECTION_HEADER_STANDARD','INVITE_ENABLED_STANDARD')),
 # Five upstream final templates are optional and absent in this pinned asset pack.
 # Their named routes remain available when calibrated anchors are supplied.
 'clear_congratulations':(('RUN_CLEAR_CONGRATULATIONS_TITLE',),),
 'clear_character_summary':(('RUN_CLEAR_CHARACTER_SUMMARY_TITLE','NEXT'),),
 'clear_reward_animation':(('RUN_CLEAR_REWARD_ANIMATION_TITLE',),),
 'clear_chest_animation':(('RUN_CLEAR_CHEST_ANIMATION_TITLE',),('CHEST_ANIMATION',)),
 'event':(('EVENT_CHOICE_TITLE','EVENT_CHOICE_INSTRUCTION'),('EVENT_SINGLE_CHOICE_TRIGGER_TITLE','EVENT_SINGLE_CHOICE_SELECT_BUTTON')),
 'event_animation':(('EVENT_ANIMATION_TITLE','EVENT_ANIMATION_SKIP'),),
 'character_animation':(('CHARACTER_ENTRANCE_PLATE',),),
 'team':(('BATTLE_TEAM_HEADER','BATTLE_TEAM_CURRENT_MEMBERS_SUMMARY','BATTLE_TEAM_START_BUTTON','BATTLE_TEAM_CANCEL_BUTTON','BATTLE_TEAM_FILTER_BAR'),('TEAM_TITLE','MEMBERS_WORD','START_WORD'),('TEAM_TITLE','BOSS_MEMBER','BOSS_TAB1','BOSS_TAB2','BOSS_TAB3')),
 'battle':(('BATTLE_IN_PROGRESS_MENU_BUTTON',),),
 'move_confirmation':(('MOVE_TITLE','MOVE_DESCRIPTION','MOVE_CANCEL','MOVE_CONFIRM'),),
 'normal_challenge':(('BATTLE_CHALLENGE_BUTTON','NORMAL'),('BATTLE_CHALLENGE_BUTTON','BATTLE_CHALLENGE_SUFFIX_NORMAL')),
 'ex_challenge':(('BATTLE_CHALLENGE_BUTTON','EXTREME'),('BATTLE_CHALLENGE_BUTTON','BATTLE_CHALLENGE_SUFFIX_EXTREME')),
 'boss_challenge':(('BATTLE_CHALLENGE_BUTTON','BOSS'),),
 'rest':(('REST','REST_BUTTON'),),
 'area_transition':(('TRANSITION',),),
 'map':(('NODE_HEADER_STANDARD','NODE_CHARACTERS_STANDARD','NODE_RETREAT_STANDARD'),
        ('NODE_HEADER_STANDARD','NODE_CHARACTERS_STANDARD','NODE_RETURN_STANDARD'),
        ('NODE_HEADER_STANDARD','NODE_RELICS_STANDARD','NODE_RETREAT_STANDARD'),
        ('NODE_HEADER_STANDARD','NODE_RELICS_STANDARD','NODE_RETURN_STANDARD')),
 'home':(('DAWN_TICKET_LABEL_STANDARD','DAWN_ACTIVE_STANDARD'),('DAWN_TICKET_LABEL_STANDARD','DAWN_START_STANDARD')),
}
CHALLENGE_PAGES = frozenset(('normal_challenge', 'ex_challenge', 'boss_challenge'))

_ACTIONS={
 'inventory_roles_open':(frozenset(('map',)),'NODE_CHARACTERS_STANDARD'),
 'advance_character_animation':(frozenset(('character_animation','event_animation','unknown')),'EVENT_ANIMATION_SKIP'),
 'advance_final_unknown':(frozenset(('unknown',)),'advance'),
 'retry_battle':(frozenset(('battle_defeat',)),'RETRY'),
 'retry_owned_boss':(frozenset(('battle_defeat',)),'RETRY'),
 'advance_revived_battle':(frozenset(('battle_defeat',)),'REVIVE_NEXT'),
 'advance_final_animation':(frozenset(('clear_congratulations','clear_reward_animation','clear_chest_animation')),'advance'),
 'challenge':(CHALLENGE_PAGES,'BATTLE_CHALLENGE_BUTTON'),
 'start_battle':(frozenset(('team',)),'START_WORD'),
 'confirm_move':(frozenset(('move_confirmation',)),'MOVE_CONFIRM'),
 'close_reward':(frozenset(('item_reward','joined','shop_complete','chest')),'close'),
 'leave_shop':(frozenset(('shop',)),'SHOP_CLOSE'),
 'confirm_shop_exit':(frozenset(('shop_exit_confirmation',)),'SHOP_EXIT_CONFIRM_BUTTON'),
 'settlement_next':(frozenset(('battle_victory','boss_summary','final_clear','score_result','chest','clear_character_summary')),'next'),
 'back_to_map':(frozenset(('normal_challenge','ex_challenge','boss_challenge')),'BATTLE_CHALLENGE_VIEW_MAP_BUTTON'),
 'next_area':(frozenset(('area_transition',)),'TRANSITION'),
 'rest':(frozenset(('rest',)),'REST_BUTTON'),
 'skip_event_animation':(frozenset(('event_animation',)),'EVENT_ANIMATION_SKIP'),
}

@dataclass(frozen=True)
class Scene:
    kind:str
    native:dict
    payload:dict

def _box(v):
    return type(v) is list and len(v)==4 and all(type(n) is int for n in v) and v[0]>=0 and v[1]>=0 and v[2]>0 and v[3]>0 and v[0]+v[2]<=1280 and v[1]+v[3]<=720

def _score(v):
    if type(v) not in (int,float):return False
    try:return math.isfinite(v) and 0<=v<=1
    except (OverflowError,ValueError):return False

def _anchors():
    value=json.loads((ASSETS/'scene-anchors.json').read_text(encoding='utf-8'))
    if type(value) is not dict or not value:raise BatchStopped('scene_resources_unavailable')
    return value

_UPDATE_WORDS = {
    'Title': (ocr_texts.text('labyrinth.data_download.title'), [555, 168, 170, 55]),
    'Body': (ocr_texts.text('labyrinth.data_update.body'), [535, 295, 210, 55]),
    'Return': (ocr_texts.text('disconnect.return_title'), [540, 455, 200, 72]),
}
_UPDATE_WORDS_EVIDENCE = {
    'Title': 'labyrinth.data_download.title',
    'Body': 'labyrinth.data_update.body',
    'Return': 'disconnect.return_title',
}


def _data_update_kind(context, image):
    # Skip OCR outside the blue title bar / white dialog layout.
    if getattr(image, 'shape', None) != (720, 1280, 3):
        return None
    bar = image[178:212:4, 355:490:4]
    if (bar[:, :, 0] > bar[:, :, 2].astype('int16') + 45).mean() < .85:
        return None
    white = image[238:287:4, 450:830:4].mean()
    if white < 105:
        return None
    matches = 0
    for key, (pattern, roi) in _UPDATE_WORDS.items():
        word = _primitive(context.run_recognition('LabyDataUpdate' + key, image), key)
        if (word and word['score'] >= .8 and _inside(word['box'], roi)
                and re.fullmatch(pattern, word.get('text') or '')):
            matches += 1
    if matches == len(_UPDATE_WORDS) and white >= 235:
        return 'game_data_update_required'
    # Incomplete or dimmed evidence must not expose the map behind the dialog.
    return 'unknown' if matches >= 2 else None


def scene_pipeline():
    _remember_scene_evidence()
    from .event_observation import event_pipeline
    nodes=event_pipeline()
    for key, (pattern, roi) in _UPDATE_WORDS.items():
        nodes['LabyDataUpdate' + key] = dict(recognition='OCR', expected=pattern, roi=roi,
            threshold=.8, action='DoNothing', next=[], pre_delay=0, post_delay=0)
    for key,spec in _anchors().items():
        for i,roi in enumerate(spec['rois']):
            nodes[f'LabySceneTemplate_{key}_{i}']=dict(recognition='TemplateMatch',template=spec['template'],roi=roi,method=5,threshold=spec['threshold'],count=1,action='DoNothing',next=[],pre_delay=0,post_delay=0)
    for key,(pattern,roi) in _OCR.items():
        nodes['LabySceneWord_'+key]=dict(recognition='OCR',expected=pattern,roi=roi,threshold=.8,action='DoNothing',next=[],pre_delay=0,post_delay=0)
    nodes['LabyLinkEntrancePlate'] = dict(nodes['LabySceneTemplate_CHARACTER_ENTRANCE_PLATE_0'],
        roi=_LINK_PLATE_ROI.copy(), threshold=_LINK_PLATE_SCORE)
    nodes['LabyLinkEntranceName'] = dict(nodes['LabySceneWord_MOVE_DESCRIPTION'],
        roi=_LINK_NAME_ROI.copy(), expected=r'.+', threshold=.90)
    nodes['LabySceneBattleWords']=dict(nodes['LabySceneWord_WIN'],
        expected=[_OCR[key][0] for key in _BATTLE_WORDS])
    for name, (pattern, roi) in (('Timer', BATTLE_TIMER), ('Menu', BATTLE_MENU)):
        nodes['LabySceneBattle'+name]=dict(nodes['LabySceneWord_WIN'], expected=pattern, roi=list(roi))
    nodes['LabySceneBattleLabels']=dict(nodes['LabySceneWord_CLEAR'],
        expected=[_OCR[key][0] for key in sorted(_BATTLE_LABELS)], roi=[230,0,820,650])
    nodes['LabySceneBossMemberStrip']=dict(nodes['LabySceneWord_BOSS_MEMBER'],
        expected=ocr_texts.text('labyrinth.team.boss_strip'),roi=_BOSS_STRIP.copy(),only_rec=True,threshold=_BOSS_STRIP_SCORE)
    nodes['LabySceneWord_AREA']['only_rec']=area_pipeline()['LabyAreaCurrent']['only_rec']
    for index, roi in enumerate(_TOTAL_ROIS):
        nodes[f'LabySceneTotal{index}'] = dict(nodes['LabySceneWord_AREA'], roi=list(roi),
            expected=_TOTAL_PATTERN, only_rec=bool(index), threshold=_TOTAL_THRESHOLD)
    nodes[NODE]=dict(recognition='Custom',custom_recognition=NAME,roi=[0,0,1280,720],action='DoNothing',next=[],timeout=OBSERVATION_TIMEOUT_SECONDS*1000,rate_limit=250,pre_delay=0,post_delay=0)
    return nodes

def _primitive(detail,key):
    if detail is None or detail.hit is not True:return None
    raw=detail.raw_detail
    if type(raw) is str:
        try:raw=json.loads(raw)
        except (TypeError,ValueError):return None
    words=raw.get('filtered') if type(raw) is dict else None
    if type(words) is not list or len(words)!=1 or type(words[0]) is not dict:return None
    word=words[0];box=word.get('box');score=word.get('score')
    if not _box(box) or not _score(score):return None
    return dict(anchor=key,box=list(box),score=score,text=word.get('text'),native=raw,reco_id=detail.reco_id)

def compact_challenge(context, image):
    """12.6.1 moved the map control beside Skip. Never target the old rectangle."""
    if getattr(image, 'shape', None) != (720, 1280, 3):
        return None
    # Only probe a lit blue challenge button. A dimmed dialog can retain all labels.
    patch = image[590:623, 1040:1075]
    if ((patch[:, :, 0] > 205) & (patch[:, :, 2] < 165)).mean() < .5:
        return None
    footer = context.run_recognition('LabyCompactChallengeFooter', image)
    if footer is None or footer.hit is not True:
        return None
    button = _primitive(context.run_recognition('LabyCompactChallengeText', image), 'BATTLE_CHALLENGE_BUTTON')
    icon = _primitive(context.run_recognition('LabyCompactChallengeMap', image), 'BATTLE_CHALLENGE_VIEW_MAP_BUTTON')
    if not button or not icon:
        return None
    return {v['anchor']: dict(v, compact=True) for v in (button, icon)}


def challenge_visible(context, image):
    button = context.run_recognition('LabySceneTemplate_BATTLE_CHALLENGE_BUTTON_0', image)
    return (button is not None and button.hit is True) or compact_challenge(context, image) is not None


_MOVE_KIND_NORMAL=ocr_texts.text('labyrinth.move.kind.normal')
_MOVE_KIND_EXTREME=ocr_texts.text('labyrinth.move.kind.extreme')
_MOVE_KIND_HARD=ocr_texts.text('labyrinth.move.kind.hard')
_MOVE_KIND_EX=ocr_texts.text('labyrinth.move.kind.ex')
_MOVE_KIND_BOSS=ocr_texts.text('labyrinth.move.kind.boss')
_MOVE_KIND_BOSS_ALT=ocr_texts.text('labyrinth.move.kind.boss_alt')
_MOVE_KIND_BOSS_ALT2=ocr_texts.text('labyrinth.move.kind.boss_alt2')
_MOVE_KIND_EVENT=ocr_texts.text('labyrinth.move.kind.event')
_MOVE_KIND_SHOP=ocr_texts.text('labyrinth.move.kind.shop')
_MOVE_KIND_LINK=ocr_texts.text('labyrinth.move.kind.link')
_MOVE_KIND_LINK_ALT=ocr_texts.text('labyrinth.move.kind.link_alt')
_MOVE_KIND_RELIC=ocr_texts.text('labyrinth.move.kind.relic')
_MOVE_KIND_RELIC_ALT=ocr_texts.text('labyrinth.move.kind.relic_alt')
_MOVE_BATTLE_WORDS=(_MOVE_KIND_NORMAL,_MOVE_KIND_EXTREME,_MOVE_KIND_HARD,_MOVE_KIND_EX,
                    _MOVE_KIND_BOSS,_MOVE_KIND_BOSS_ALT,_MOVE_KIND_BOSS_ALT2)
_MOVE_KINDS={_MOVE_KIND_NORMAL:2,_MOVE_KIND_EXTREME:3,_MOVE_KIND_HARD:3,_MOVE_KIND_EX:3,
             _MOVE_KIND_BOSS:8,_MOVE_KIND_BOSS_ALT:8,_MOVE_KIND_BOSS_ALT2:8,
             _MOVE_KIND_EVENT:5,_MOVE_KIND_SHOP:7,_MOVE_KIND_LINK:4,_MOVE_KIND_LINK_ALT:4,
             _MOVE_KIND_RELIC:6,_MOVE_KIND_RELIC_ALT:6}
_MOVE_SUMMARY=ocr_texts.text('labyrinth.move.summary')
_MOVE_BATTLE_CELL=ocr_texts.text('labyrinth.move.battle_cell')
_MOVE_CELL_SUFFIX=ocr_texts.text('labyrinth.move.cell_suffix')

def _move_type(text):
    if not isinstance(text,str):
        return None
    clean=''.join(unicodedata.normalize('NFKC',text).split()).upper()
    line=re.fullmatch(_MOVE_SUMMARY,clean)
    if not line:
        return None
    destination=line[1]
    battle='('+'|'.join(re.escape(word) for word in _MOVE_BATTLE_WORDS)+')'
    cell=re.escape(_MOVE_BATTLE_CELL)
    match=(re.fullmatch(cell+r'\('+battle+r'\)',destination)
           or re.fullmatch(cell+battle,destination)
           or re.fullmatch(battle+cell,destination))
    if match:
        return _MOVE_KINDS[match[1]]
    return _MOVE_KINDS.get(destination.removesuffix(_MOVE_CELL_SUFFIX)) if destination.endswith(_MOVE_CELL_SUFFIX) else None

def _inside(box,roi):
    if not _box(box):
        return False
    x,y,w,h=box
    a,b,c,d=roi
    return a<=x and b<=y and x+w<=a+c and y+h<=b+d


def _settled_score(context, image, anchors, stopped=None):
    """Optional analytics only. Never use a score to recognize a page or confirm a clear."""
    try:
        if not all(anchors.get(key, {}).get('score', 0) >= .70 for key in
                   ('RUN_RESULT_LOGO', 'RUN_CLEAR_BADGE', 'RUN_RESULT_CLOSE_BUTTON')):
            return None
        values = []
        reads = set()
        for index, roi in enumerate(_TOTAL_ROIS):
            if stopped is not None and stopped():
                return None
            name = f'LabySceneTotal{index}'
            word = _primitive(context.run_recognition(name, image), name)
            if (not word or word['score'] < _TOTAL_THRESHOLD or not _inside(word['box'], roi)
                    or word['native'].get('all') != word['native']['filtered']
                    or word['native'].get('best') != word['native']['filtered'][0]
                    or type(word['reco_id']) is not int or word['reco_id'] <= 0 or word['reco_id'] in reads
                    or type(word['text']) is not str or not re.fullmatch(_TOTAL_PATTERN, word['text'])):
                return None
            x, y, w, h = word['box']
            if not index and (w < 100 or h < 35 or abs(x+w/2-640) > 22 or abs(y+h/2-165) > 12):
                return None
            reads.add(word['reco_id'])
            values.append(int(word['text'].replace(',', '').replace('，', '')))
        if values[0] == values[1] and values[0] % 10 == 0:
            return values[0]
    except Exception:
        # A failed optional read must not suppress or repeat the settlement action.
        return None
    return None

def _link_entrance(context, image):
    """Recognize one displaced ornament plus the complete Overload variant."""
    plate = _primitive(context.run_recognition('LabyLinkEntrancePlate', image), 'LINK_ENTRANCE_PLATE')
    if (not plate or type(plate['reco_id']) is not int or plate['reco_id'] <= 0
            or plate['score'] < _LINK_PLATE_SCORE or not _inside(plate['box'], _LINK_PLATE_ROI)
            or plate['box'][2:] != [110, 75]):
        return None
    detail = context.run_recognition('LabyLinkEntranceName', image)
    if (not detail or detail.hit is not True or type(detail.reco_id) is not int
            or detail.reco_id <= 0 or detail.reco_id == plate['reco_id']):
        return None
    raw = detail.raw_detail
    words = raw.get('filtered') if type(raw) is dict else None
    if (type(words) is not list or len(words) not in (1, 2) or raw.get('all') != words
            or raw.get('best') not in words
            or any(type(w) is not dict or not _inside(w.get('box'), _LINK_NAME_ROI)
                   or not _score(w.get('score')) or w['score'] < .90
                   or type(w.get('text')) is not str for w in words)):
        return None
    words = sorted(words, key=lambda w: w['box'][0])
    parts = [unicodedata.normalize('NFKC', w['text']).strip() for w in words]
    # Maa also reads the first glyph as 拉 or drops it. Require the entire
    # variant including both brackets even for these exact OCR spellings.
    if re.fullmatch(ocr_texts.text('labyrinth.link_entrance.name'), ''.join(parts)) is None:
        return None
    x, y, width, height = plate['box']
    left, top, w, h = words[0]['box']
    if not -4 <= left-(x+width) <= 64 or abs(top+h/2-(y+height/2)) > 22:
        return None
    if len(words) == 2:
        right, top2, _, h2 = words[1]['box']
        if (re.fullmatch(ocr_texts.text('labyrinth.link_entrance.variant_suffix'), parts[1]) is None
                or abs(top2+h2/2-(top+h/2)) > 10
                or not -4 <= right-(left+w) <= max(h, h2)+4):
            return None
    return dict(character_id='1212', plate_box=plate['box'], name_boxes=[w['box'] for w in words],
                plate_reco_id=plate['reco_id'], name_reco_id=detail.reco_id,
                score=min(plate['score'], *(w['score'] for w in words)))


def _move_description(detail):
    if detail is None or detail.hit is not True:
        return None
    raw=detail.raw_detail
    if isinstance(raw,str):
        try:raw=json.loads(raw)
        except ValueError:return None
    words=raw.get('filtered') if isinstance(raw,dict) else None
    if not isinstance(words,list) or not 1<=len(words)<=12:
        return None
    roi=_OCR['MOVE_DESCRIPTION'][1]
    if any(not isinstance(w,dict) or not _inside(w.get('box'),roi)
           or not isinstance(w.get('text'),str) or not _score(w.get('score'))
           or w['score']<.8 for w in words):
        return None
    lines=[]
    for word in sorted(words,key=lambda w:w['box'][1]+w['box'][3]/2):
        center=word['box'][1]+word['box'][3]/2
        if not lines or center-lines[-1][0]>10:
            lines.append((center,[]))
        lines[-1][1].append(word)
    text=''.join(w['text'] for _,line in lines for w in sorted(line,key=lambda w:w['box'][0]))
    if _move_type(text) is None:
        return None
    x=min(w['box'][0] for w in words);y=min(w['box'][1] for w in words)
    right=max(w['box'][0]+w['box'][2] for w in words);bottom=max(w['box'][1]+w['box'][3] for w in words)
    return dict(anchor='MOVE_DESCRIPTION',text=text,box=[x,y,right-x,bottom-y],
                score=min(w['score'] for w in words),native=raw,reco_id=detail.reco_id)

def _exact_label(anchors,key):
    word=anchors.get(key,{})
    text=word.get('text')
    return (type(text) is str and re.fullmatch(_OCR[key][0],text) is not None
            and _inside(word.get('box'),_OCR[key][1])
            and _score(word.get('score')) and word['score']>=.8)

def _complete_ocr_miss(probe):
    raw=getattr(probe,'raw_detail',None)
    return (getattr(probe,'hit',None) is False and
        type(getattr(probe,'reco_id',None)) is int and probe.reco_id>0 and
        type(raw) is dict and type(raw.get('all')) is list and raw.get('filtered')==[]
        and 'best' in raw and raw['best'] is None
        and all(type(word) is dict and type(word.get('text')) is str
            and _box(word.get('box')) and _score(word.get('score')) for word in raw['all']))

def _boss_member_strip(context,image,primary,anchors,read):
    # The detector sometimes clips the first glyph. A single-line read needs
    # independent evidence for all four labels and the selected tab on THIS frame.
    if ('MEMBERS_WORD' in anchors or not _exact_label(anchors,'TEAM_TITLE')
            or not _complete_ocr_miss(primary)):
        return None
    from .character_recognition import boss_team_index
    tab=boss_team_index(image)
    if tab is None:return None
    for candidate in primary.raw_detail['all']:
        text=unicodedata.normalize('NFKC',candidate['text'])
        if (ocr_texts.text('labyrinth.team.members_word') in text or not _inside(candidate['box'],_OCR['BOSS_MEMBER'][1])
                or any(n!=str(tab) for n in re.findall(r'\d+',text))):
            return None
    for i in range(1,4):
        key=f'BOSS_TAB{i}'
        if not read(key) or not _exact_label(anchors,key):return None
    word=_primitive(context.run_recognition('LabySceneBossMemberStrip',image),'BOSS_MEMBER')
    if (word and type(word['reco_id']) is int and word['reco_id']>0
            and word['box']==_BOSS_STRIP and word['score']>=_BOSS_STRIP_SCORE
            and type(word.get('text')) is str
            and re.fullmatch(ocr_texts.pattern('labyrinth.team.boss_tab',{'tab':tab}),word['text']) is not None):
        return word
    return None

def _move_buttons_lit(image):
    # Sample the faces beside the two text labels. A dimmed or disabled
    # overlay can leave OCR perfectly readable while it cannot accept input.
    left=image[481:510:3,391:454:3,:3].astype('int16')
    right=image[481:510:3,675:741:3,:3].astype('int16')
    b,g,r=right[:,:,0],right[:,:,1],right[:,:,2]
    return (float((left.min(axis=2)>=175).mean())>=.6
            and float(((b>=145)&(b-r>=35)&(g-r>=12)).mean())>=.6)

_MODAL_PRIORITY=(
    'final_clear','battle_defeat','shop_confirmation','shop_complete','shop_exit_confirmation',
    'move_confirmation','joined','item_reward','chest','free_role_reward','clear_character_summary',
    'clear_congratulations','clear_reward_animation','clear_chest_animation','boss_summary',
)
_THROUGH_JOINED=_MODAL_PRIORITY[:_MODAL_PRIORITY.index('joined')+1]
_SHOP_MODALS=frozenset(('shop_confirmation','shop_complete','shop_exit_confirmation'))


def classify_scene(anchors):
    scores={k:v['score'] for k,v in anchors.items()}
    if scores.get('DATE',0)>=.8:return 'date_changed',.8
    if scores.get('DISCONNECT',0)>=.8:return 'disconnected',.8
    if scores.get('DATA_CONNECTION',0)>=.8:return 'connecting',scores['DATA_CONNECTION']
    # A partially read modal still covers the map. Keeping its identity stops
    # map inputs while the unread target or button is observed again.
    if _exact_label(anchors,'MOVE_TITLE'):
        return 'move_confirmation',scores['MOVE_TITLE']
    ranked=[]
    for kind,alternatives in _RULES.items():
        score=max(min(scores.get(key,0) for key in terms) for terms in alternatives)
        if score>=.70:ranked.append((score,kind))
    # Dedicated modal / terminal evidence overrides its visible background.
    for kind in _MODAL_PRIORITY:
        match=next((r for r in ranked if r[1]==kind),None)
        if match:return kind,match[0]
    ranked.sort(reverse=True)
    # The pinned upstream treats the unique RESULT logo as decisive at 0.92.
    # Keep the explicit final-clear combination above: this logo alone is a
    # result page, never independent proof that the run cleared.
    logo=scores.get('RUN_RESULT_LOGO',0)
    if logo>=.92 and (not ranked or ranked[0][1] in ('map','score_result')):return 'score_result',logo
    if not ranked:return 'unknown',0
    if len(ranked)>1 and ranked[0][0]-ranked[1][0]<.03:
        # The upstream uses the pink link statue only as a discriminator.
        if {ranked[0][1],ranked[1][1]}=={'link_reward','relic_reward'} and scores.get('LINK_CHOICE_CARD_SIGNATURE',0)>=.70:return 'link_reward',next(r[0] for r in ranked if r[1]=='link_reward')
        return 'unknown',ranked[0][0]
    return ranked[0][1],ranked[0][0]

def _controls(kind,anchors):
    if kind=='connecting':return {}
    controls=dict(anchors)
    for logical,keys in {
      'close':(('CONFIRM',) if kind in ('shop_complete','chest') or 'NO_REWARD_BODY' in anchors else ())+('ITEM_CLOSE','ITEM_REWARD_CLOSE','RELIC_EFFECT_RESULT_CLOSE','JOINED_CLOSE','JOINED_CLOSE_STANDARD','RUN_CLEAR_CHEST_CONFIRM_BUTTON'),
      'next':(('RUN_RESULT_CLOSE_BUTTON',) if kind=='final_clear' else ('RUN_CLEAR_CHEST_CONFIRM_BUTTON','CONFIRM') if kind=='chest' else ())+('NEXT','BATTLE_RESULT_BOSS_SUMMARY_NEXT_BUTTON','BATTLE_RESULT_NEXT_BUTTON','RUN_CLEAR_NEXT_BUTTON','RUN_RESULT_CLOSE_BUTTON','RUN_CLEAR_CHEST_CONFIRM_BUTTON'),
    }.items():
        keys=[k for k in keys if k in anchors]
        if keys:controls[logical]=anchors[keys[0]]
    if kind in ('clear_congratulations','clear_reward_animation','clear_chest_animation'):
        keys={'clear_congratulations':('RUN_CLEAR_CONGRATULATIONS_TITLE',),
            'clear_reward_animation':('RUN_CLEAR_REWARD_ANIMATION_TITLE',),
            'clear_chest_animation':('RUN_CLEAR_CHEST_ANIMATION_TITLE','CHEST_ANIMATION')}[kind]
        found=next((anchors[k] for k in keys if k in anchors),None)
        if found is not None:controls['advance']=found
    return controls

def _probe_scope(kinds):
    if kinds is None:return None
    kinds={kinds} if isinstance(kinds,str) else set(kinds)
    return sorted((kinds & set(_RULES)) | {'battle','team','map','move_confirmation','home'})

# MaaFramework samples the Click point inside the action target with a truncated
# normal (Actuator::rand_point: rect centre, sigma = width/3 and height/3, samples
# outside the rect rejected). A template cropped together with page background
# therefore keeps a dead margin: a sample landing there taps beside the control, the
# page never changes, and a settlement readback can only time out. Inset the target
# to the template's drawn area so every sample still lands on the control.
_CLICK_INSET={}
_CLICK_INSET_PAD=3
_CLICK_INSET_LIMIT=.25

def _background_border(image):
    """Background rows/cols at each template edge, or None when the art is unusable."""
    if image is None or image.ndim!=3 or image.shape[2]<3:return None
    height,width=image.shape[:2]
    if height<2 or width<2:return None
    background=image[:,:,:3].astype('int16').min(axis=2)>245
    if image.shape[2]==4:background=background|(image[:,:,3]<8)
    rows=background.all(axis=1);columns=background.all(axis=0)
    top=0
    while top<height and rows[top]:top+=1
    bottom=0
    while bottom<height-top and rows[height-1-bottom]:bottom+=1
    left=0
    while left<width and columns[left]:left+=1
    right=0
    while right<width-left and columns[width-1-right]:right+=1
    return width,height,top,bottom,left,right

def _click_target_offset(template):
    """target_offset that keeps the sampled Click point on the control art."""
    if template in _CLICK_INSET:return _CLICK_INSET[template]
    offset=None
    try:
        import cv2,numpy as np
        raw=(ASSETS.parent/template).read_bytes()
        border=_background_border(cv2.imdecode(np.frombuffer(raw,np.uint8),cv2.IMREAD_UNCHANGED))
    except Exception:border=None
    if border is not None:
        width,height,top,bottom,left,right=border
        # A template that is all background draws no control at all.
        art_width=width-left-right;art_height=height-top-bottom
        if art_width>=3 and art_height>=3:
            # A mostly background template must not collapse the control to one point.
            limit_x=int(width*_CLICK_INSET_LIMIT);limit_y=int(height*_CLICK_INSET_LIMIT)
            left=min(left+_CLICK_INSET_PAD,limit_x);right=min(right+_CLICK_INSET_PAD,limit_x)
            top=min(top+_CLICK_INSET_PAD,limit_y);bottom=min(bottom+_CLICK_INSET_PAD,limit_y)
            if width-left-right>=3 and height-top-bottom>=3:
                offset=[left,top,-(left+right),-(top+bottom)]
    _CLICK_INSET[template]=offset
    return offset

def _revive_layout(image,anchors):
    # Pinned upstream two-button layout: lit report, blue title/next, no pale End.
    if (not any(anchors.get(key,{}).get('score',0)>=.8 for key in ('DEFEAT','BATTLE_DEFEAT_TITLE'))
            or any(anchors.get(key,{}).get('score',0)<.8 for key in ('DAMAGE_REPORT','REVIVE_NEXT'))
            or 'RETRY' in anchors):return False
    def coverage(x,y,w,h,blue=False):
        pixels=image[y:y+h:4,x:x+w:4,:3].astype('int16')
        b,g,r=pixels[:,:,0],pixels[:,:,1],pixels[:,:,2]
        matches=(b>=150)&(b-r>=35)&(b-g>=10) if blue else (r>=205)&(g>=205)&(b>=205)
        return float(matches.mean())
    return (coverage(493,26,300,87,True)>=.18 and coverage(986,643,174,37,True)>=.60
        and coverage(1066,36,147,31)>=.48 and coverage(673,643,174,37)<.60)


def _victory_reward_transition(kind, anchors):
    # The Next button can disappear before the victory loot panel fades.
    return kind == 'unknown' and 'WIN' in anchors and 'BATTLE_RESULT_REWARD_BANNER' in anchors


# Only passive title searches can reuse an exact miss. Never reuse a match,
# input guard, transaction readback, day/session check or navigation control.
_PASSIVE_LABELS = frozenset(('CHEST_TITLE', 'CHEST_ANIMATION', 'FREE_ROLE_TITLE',
                            'ITEM_TITLE', 'NO_REWARD_TITLE', 'JOINED', 'REST'))
_BATTLE_LABELS = _PASSIVE_LABELS | {'CLEAR', 'TRANSITION'}


def _remember_scene_evidence():
    for symbol,(key,params) in _OCR_EVIDENCE.items():
        _remember_evidence('LabySceneWord_'+symbol,key,params)
    for symbol,key in _UPDATE_WORDS_EVIDENCE.items():
        _remember_evidence('LabyDataUpdate'+symbol,key)
    _remember_evidence_many('LabySceneBattleWords',[
        ('common.win',None),('common.lose',None),('labyrinth.battle_defeat_title',None)])
    _remember_evidence('LabySceneBattleMenu','labyrinth.menu')
    _remember_evidence_many('LabySceneBattleLabels',[
        _OCR_EVIDENCE[symbol] for symbol in sorted(_BATTLE_LABELS) if symbol in _OCR_EVIDENCE])
    _remember_evidence('LabySceneBossMemberStrip','labyrinth.team.boss_strip')


class SceneRecognition(CustomRecognition):
    def __init__(self,stopped=None):
        super().__init__();self.stopped=stopped;self.specs=_anchors()
        from .event_observation import EventRecognition
        self.event=EventRecognition(stopped)
        self._label_misses = {}

    def analyze(self,context,argv):
        previous_misses, self._label_misses = self._label_misses, {}
        if self.stopped is not None and self.stopped():return self.AnalyzeResult(None,dict(kind='unknown',reason='stopped'))
        if tuple(argv.image.shape[:2])!=(720,1280):return self.AnalyzeResult(None,dict(kind='unknown',reason='frame_size_unknown'))
        context = same_frame_context(context, argv.image)
        guard=json.loads(argv.custom_recognition_param or '{}') if type(argv.custom_recognition_param) is str else (argv.custom_recognition_param or {})
        if type(guard) is not dict:guard={}
        scope=_probe_scope(guard.get('probe_kinds'))
        full_probe=scope is not None and set(scope)==set(_RULES)
        observation_keys = {'probe_kinds', 'expect_joined', 'expect_idle_home', 'expect_shop_modal', 'expect_item_reward', 'expect_battle'}
        passive_observation = guard.keys() <= observation_keys
        update_kind = _data_update_kind(context, argv.image)
        if update_kind is not None:
            # A forced update invalidates the current operation. Never click through it.
            box = [0, 0, 1, 1] if guard.keys() <= observation_keys | {'expect_link_entrance'} else None
            payload = dict(anchors={}, controls={}, source='maa', same_frame=True,
                           frame_pixel_sha256=frame_pixel_sha256(argv.image))
            return self.AnalyzeResult(box, dict(kind=update_kind, payload=payload))
        reuse_labels = (full_probe and passive_observation and argv.image.shape == (720, 1280, 3)
                        and getattr(argv.image, 'dtype', None) == 'uint8')
        anchors={};scanned=set();battle_words_absent=False
        def read_anchor(key, on_miss=None):
            if key in scanned:return anchors.get(key)
            scanned.add(key)
            if key in self.specs:
                spec=self.specs[key]
                matches=[_primitive(context.run_recognition(f'LabySceneTemplate_{key}_{i}',argv.image),key) for i in range(len(spec['rois']))]
                matches=[v for v in matches if v is not None]
                if matches:anchors[key]=max(matches,key=lambda v:v['score'])
                elif key == 'BATTLE_CHALLENGE_BUTTON':
                    compact = compact_challenge(context, argv.image)
                    if compact:
                        anchors.update(compact)
                        scanned.update(compact)
            if key in _OCR and not (battle_words_absent and key in _BATTLE_WORDS):
                pixels = None
                if reuse_labels and key in _PASSIVE_LABELS:
                    x,y,w,h = _OCR[key][1]
                    pixels = argv.image[y:y+h, x:x+w].tobytes()
                    if pixels == previous_misses.get(key):
                        # A skipped read cannot seed a later skip, even on a frozen screen.
                        return anchors.get(key)
                evidence=context.run_recognition('LabySceneWord_'+key,argv.image)
                if pixels is not None and _complete_ocr_miss(evidence):
                    self._label_misses[key] = pixels
                word=_move_description(evidence) if key=='MOVE_DESCRIPTION' else _primitive(evidence,key)
                if word is None and on_miss is not None:
                    word=on_miss(evidence)
                if word is not None:anchors[key]=word
            return anchors.get(key)
        # The tab lookup must not close over its own callback. A reference
        # cycle would keep the frame and native buffer alive until cyclic GC.
        def boss_member(evidence):
            return _boss_member_strip(context,argv.image,evidence,anchors,read_anchor)
        def read(key):
            if key=='BOSS_MEMBER' and not guard.get('kind'):
                return read_anchor(key, boss_member)
            return read_anchor(key)
        def scan_pages(pages):
            for page in pages:
                for terms in _RULES[page]:
                    for key in terms:
                        found=read(key)
                        if found is None or found['score']<.70:break
        connection=_primitive(context.run_recognition('HomeDataConnection',argv.image),'DATA_CONNECTION')
        scanned.add('DATA_CONNECTION')
        move_modal=False
        if connection is None or connection['score']<.8:
            read('MOVE_TITLE')
            move_modal=_exact_label(anchors,'MOVE_TITLE')
        idle_home=None
        if (guard.get('expect_idle_home') is True and full_probe
                and not move_modal and (connection is None or connection['score']<.8)):
            read('DATE');read('DISCONNECT')
            if 'DATE' not in anchors and 'DISCONNECT' not in anchors:
                from .home_readback import settlement_home
                idle_home=settlement_home(context,argv.image,read)
        if idle_home is None and not move_modal and (connection is None or connection['score']<.8) and (scope is None or
                'battle_defeat' in scope and ('battle_victory' in scope or 'boss_summary' in scope)):
            probe=context.run_recognition('LabySceneBattleWords',argv.image)
            # Only a complete native miss excludes all three words on this frame.
            battle_words_absent=_complete_ocr_miss(probe)
        joined_proven=False
        observed_modal=None
        if connection is not None and connection['score']>=.8:
            anchors['DATA_CONNECTION']=connection
            read('DATE');read('DISCONNECT')
        elif move_modal:
            for key in ('DATE','DISCONNECT','MOVE_DESCRIPTION','MOVE_CANCEL','MOVE_CONFIRM'):
                read(key)
        elif scope is None:
            for key in self.specs:read(key)
            for key in _OCR:
                if key not in ('REVIVE_NEXT','DAMAGE_REPORT'):read(key)
        else:
            read('DATE');read('DISCONNECT')
            if (full_probe and guard.get('expect_battle') is True and passive_observation
                    and battle_words_absent and not anchors):
                # On a live HUD, a single negative title search can replace nine
                # individual crops. Only the original crops may establish a page.
                timer=_primitive(context.run_recognition('LabySceneBattleTimer',argv.image),'TIMER')
                if (timer and re.fullmatch(BATTLE_TIMER[0],timer['text'] or '')
                        and (read('BATTLE_IN_PROGRESS_MENU_BUTTON')
                             or _primitive(context.run_recognition('LabySceneBattleMenu',argv.image),'MENU'))
                        and _complete_ocr_miss(context.run_recognition('LabySceneBattleLabels',argv.image))):
                    scanned.update(_BATTLE_LABELS)
            if guard.get('expect_joined') is True and full_probe:
                # A joined modal outranks every unscanned page once its higher
                # priority competitors are excluded on this frame.
                scan_pages(_THROUGH_JOINED)
                joined_proven=classify_scene(anchors)[0]=='joined'
            modal=guard.get('expect_shop_modal')
            if type(modal) is not str or modal not in _SHOP_MODALS:
                modal='item_reward' if guard.get('expect_item_reward') is True else None
            if full_probe and modal and not guard.get('kind') and idle_home is None:
                # These observations route to a separate quote/receipt reader.
                # Only a proven winner can skip lower-priority background pages.
                scan_pages(_MODAL_PRIORITY[:_MODAL_PRIORITY.index(modal)+1])
                if classify_scene(anchors)[0]==modal:observed_modal=modal
            if not joined_proven and not observed_modal and idle_home is None:
                scan_pages(scope)
                if 'link_reward' in scope or 'relic_reward' in scope:read('LINK_CHOICE_CARD_SIGNATURE')
        if type(guard.get('control_anchor')) is str:read(guard['control_anchor'])
        kind,score=classify_scene(anchors)
        if scope is not None and kind=='map':read('AREA')
        event=None
        if kind in ('unknown','event') and (scope is None or 'event' in scope):
            passive = (kind == 'unknown' and scope is not None and passive_observation)
            result = self.event.analyze(context, argv, passive_probe=passive)
            if result.box is not None:
                event=result.detail;kind='event';score=event['score']
        # An owned Boss result can lack WIN text; retain its original next-button evidence.
        if full_probe and kind=='unknown':
            for key in ('NEXT','BATTLE_RESULT_BOSS_SUMMARY_NEXT_BUTTON','BATTLE_RESULT_NEXT_BUTTON'):read(key)
        # Read optional registered controls on the identified page before availability checks.
        for kinds,key in _ACTIONS.values():
            if kind in kinds and (key in self.specs or key in _OCR):read(key)
        if kind=='battle_defeat' and 'RETRY' in anchors:read('END')
        link_entrance = None
        if (guard.get('expect_link_entrance') is True and full_probe
                and kind == 'unknown' and not anchors and idle_home is None):
            link_entrance = _link_entrance(context, argv.image)
            if link_entrance:
                # The normal page scan can stop at a missing title. Reject even
                # a lone confirmation or close control over this entrance.
                for key in ('CONFIRM', 'CANCEL', 'JOINED_CLOSE', 'JOINED_CLOSE_STANDARD',
                            'ITEM_CLOSE', 'ITEM_REWARD_CLOSE', 'RELIC_EFFECT_RESULT_CLOSE'):
                    read(key)
                if anchors:
                    link_entrance = None
                else:
                    kind, score = 'character_animation', link_entrance['score']
        recognition_scope='full_scene' if scope is None else 'owned_transition'
        if joined_proven:recognition_scope='joined_modal'
        elif observed_modal:recognition_scope='item_reward_modal' if observed_modal=='item_reward' else 'shop_modal'
        payload=dict(anchors=anchors,controls=_controls(kind,anchors),score=score,
            frame_pixel_sha256=frame_pixel_sha256(argv.image),same_frame=True,
            source='maa',complete_map=False,clear_verified=False,
            probe_kinds=scope if scope is not None else sorted(_RULES),scanned_anchor_keys=sorted(scanned),
            global_scene_complete=not (joined_proven or observed_modal) and idle_home is None and (scope is None or full_probe),
            recognition_scope=recognition_scope,
            score_method='Maa TemplateMatch method 5 NCC / OCR; not probability')
        if idle_home is not None:
            payload.update(recognition_scope='settlement_idle_home',settlement_home=idle_home)
        elif guard.get('expect_idle_home') is True and kind in ('home','unknown'):
            payload['check_home_foreground']=True
        if event is not None:payload['event']=event
        if link_entrance is not None:payload['link_entrance']=link_entrance
        if kind == 'final_clear' and passive_observation:
            total = _settled_score(context, argv.image, anchors, self.stopped)
            if total is not None:
                payload['settled_score'] = total
        if kind=='battle_defeat':
            read('DAMAGE_REPORT');read('REVIVE_NEXT')
            payload['battle_failure_layout']='two_button' if _revive_layout(argv.image,anchors) else None
            payload['ordinary_retry_verified']=(
                any(anchors.get(key,{}).get('score',0)>=.8 for key in ('DEFEAT','BATTLE_DEFEAT_TITLE'))
                and _exact_label(anchors,'RETRY') and _exact_label(anchors,'END')
                and 'REVIVE_NEXT' not in anchors)
        if guard.get('battle_failure_layout') is not None and payload.get('battle_failure_layout')!=guard['battle_failure_layout']:
            return self.AnalyzeResult(None,dict(kind=kind,payload=payload))
        if guard.get('ordinary_retry_verified') and payload.get('ordinary_retry_verified') is not True:
            return self.AnalyzeResult(None,dict(kind=kind,payload=payload))
        if kind=='team' and all(k in anchors for k in ('BOSS_MEMBER','BOSS_TAB1','BOSS_TAB2','BOSS_TAB3')):
            payload['team_mode']='boss';payload['member_label']=anchors['BOSS_MEMBER']['text'].lstrip('·◆◇');payload['member_label_raw']=anchors['BOSS_MEMBER']['text']
        if 'AREA' in anchors and re.fullmatch('[1-5]',anchors['AREA'].get('text','')):payload['area']=int(anchors['AREA']['text'])
        if kind=='move_confirmation':
            text=anchors.get('MOVE_DESCRIPTION',{}).get('text')
            node_type=_move_type(text)
            verified=(move_modal and node_type is not None
                      and _exact_label(anchors,'MOVE_CANCEL') and _exact_label(anchors,'MOVE_CONFIRM')
                      and _move_buttons_lit(argv.image))
            payload.update(node_type_text=text,move_target_verified=verified,node_type=node_type if verified else None)
        detail=dict(kind=kind,payload=payload)
        if guard.get('control_logical') is not None:
            actual=payload['controls'].get(guard['control_logical'])
            if type(actual) is not dict:return self.AnalyzeResult(None,detail)
            if 'compact' in guard and guard['compact'] != actual.get('compact', False):
                return self.AnalyzeResult(None,detail)
        if (guard.get('character_advance') and guard.get('expect_link_entrance')
                and link_entrance is None):
            return self.AnalyzeResult(None,detail)
        if guard.get('character_advance') and _victory_reward_transition(kind, anchors):
            return self.AnalyzeResult(None,detail)
        if guard.get('final_settlement') and any(k in anchors for k in
                ('BATTLE_IN_PROGRESS_MENU_BUTTON','BATTLE_RESULT_BOSS_SUMMARY_NEXT_BUTTON','BATTLE_RESULT_NEXT_BUTTON')):
            return self.AnalyzeResult(None,detail)
        if guard.get('node_type') is not None and payload.get('node_type')!=guard['node_type']:return self.AnalyzeResult(None,detail)
        if guard.get('move_target_verified') and payload.get('move_target_verified') is not True:return self.AnalyzeResult(None,detail)
        if guard.get('kind') and kind!=guard['kind']:return self.AnalyzeResult(None,detail)
        return self.AnalyzeResult([0,0,1280,720],detail)

def install_scene(resource,*,stopped=None):
    # Maa fixed callback names are registered once per Owner Resource.
    _remember_scene_evidence()
    previous=getattr(resource,'_labyrinth_scene_observer',None)
    if isinstance(previous,SceneRecognition):
        if stopped is not None:previous.stopped=stopped;previous.event.stopped=stopped
        return previous
    observer=SceneRecognition(stopped)
    if not resource.override_pipeline(scene_pipeline()) or not resource.register_custom_recognition(NAME,observer):raise BatchStopped('scene_install_failed')
    resource._labyrinth_scene_observer=observer
    return observer

def _checkpoint(tasker,stopped):
    if (stopped is not None and stopped()) or getattr(tasker,'stopping',False):raise BatchStopped('stopped')

def scene_readback(receipt):
    node=single_task_node(receipt,NODE)
    if node is None:raise BatchStopped('scene_unknown')
    raw=node.get('recognition')
    from .autoplay import _detail
    raw=_detail(raw)
    if type(raw) is not dict or type(raw.get('kind')) is not str or type(raw.get('payload')) is not dict:raise BatchStopped('scene_unknown')
    kind=raw['kind'];payload=raw['payload']
    if kind == 'game_data_update_required':
        player_log.text('黎明界检测到游戏数据更新，已停止操作。请手动返回标题下载数据，再核对本局进度。')
        raise BatchStopped(kind)
    if kind not in _RULES and kind not in ('unknown','connecting','date_changed','disconnected'):raise BatchStopped('scene_unknown')
    return Scene(kind,receipt,payload)

def observe_scene(tasker,*,stopped=None,timings=None,timeout=OBSERVATION_TIMEOUT_SECONDS,probe_kinds=None,expect_joined=False,expect_idle_home=False,expect_shop_modal=None,expect_item_reward=False,expect_link_entrance=False,expect_battle=False):
    _checkpoint(tasker,stopped)
    if type(timeout) not in (int,float) or not math.isfinite(timeout) or not 0<timeout<=90:raise ValueError('scene_timeout_invalid')
    timings=timings or Timings()
    previous=None;scope=_probe_scope(probe_kinds);resource=runtime_resource(tasker) if scope is not None else None
    try:
        if scope is not None:
            previous=dict(resource.get_node_data(NODE))
            recognition=previous['recognition']
            params=dict(probe_kinds=scope)
            if expect_battle:params['expect_battle']=True
            if expect_joined:params['expect_joined']=True
            if expect_idle_home:params['expect_idle_home']=True
            if expect_shop_modal:params['expect_shop_modal']=expect_shop_modal
            if expect_item_reward:params['expect_item_reward']=True
            if expect_link_entrance is True:params['expect_link_entrance']=True
            scoped=dict(previous,recognition=dict(recognition,param=dict(recognition['param'],custom_recognition_param=params)))
            if not resource.override_pipeline({NODE:scoped}):raise BatchStopped('scene_probe_install_failed')
        with timings.measure('page_wait'):
            receipt=native.run_bounded(tasker,NODE,seconds=timeout)
        _checkpoint(tasker,stopped);return scene_readback(receipt)
    finally:
        if previous is not None and not resource.override_pipeline({NODE:previous}):raise BatchStopped('scene_probe_restore_failed')

def _resolved_owner_node(tasker, name, *, alias=None):
    """Copy an owner node with any keyed OCR expectation resolved for this context.

    get_node_data reads the base owner Resource, which still carries the
    placeholder expected plus ocrKey under context-only overrides. The copied
    node is installed on the same owner Resource by perform_scene_action, so a
    keyed OCR leaf must be expanded first or the click could never match.
    """
    node=dict(tasker.resource.get_node_data(name))
    if isinstance(node.get('recognition'), dict):
        # Live Maa Resources return the normalized advanced schema: expected lives
        # inside recognition.param as a list and ocrKey is discarded. Owner
        # Resources loaded through native.load_resource already carry the
        # resolved expectation; pass this shape through unchanged.
        param=node['recognition'].get('param')
        expected=param.get('expected') if isinstance(param,dict) else None
        values=expected if isinstance(expected,list) else [expected]
        if any(value==ocr_texts.PLACEHOLDER_EXPECTED for value in values):
            raise ocr_texts.OcrTextError('ocr_placeholder_without_key: source=owner:'+name)
        key=_OWNER_NODE_KEYS.get(name)
        if key:_remember_evidence(alias or name,key)
        return node
    key=node.get('ocrKey')
    for _,fields in ocr_texts.expand_pipeline_nodes({name:node},source='owner:'+name).items():
        node.update(fields)
    node.pop('ocrKey',None);node.pop('ocrParams',None)
    if key:_remember_evidence(alias or name,key)
    return node

def perform_scene_action(tasker,scene,action,*,stopped=None,timings=None,target=None):
    _checkpoint(tasker,stopped)
    if type(scene) is not Scene or action not in _ACTIONS or scene.kind not in _ACTIONS[action][0]:raise native.NativeInputNotSent(dict(input_execution='not_sent',pre_input_validation_failed=True,reason='scene_action_unknown'))
    if action in ('advance_character_animation','advance_final_unknown'):
        # Owned animation drivers retain the actual UNKNOWN classifier result.
        # Pinned CENTER(960,780) / BOTTOM_RIGHT(1640,990), without inventing an anchor.
        final=action=='advance_final_unknown'
        if final and target not in ([640,520,1,1],[1093,660,1,1]):
            raise native.NativeInputNotSent(dict(input_execution='not_sent',pre_input_validation_failed=True,reason='scene_action_target_unknown'))
        # The animation may finish before input; recheck the current frame.
        params = dict(kind=scene.kind, probe_kinds=sorted(_RULES))
        if final:
            params['final_settlement'] = True
        else:
            params['character_advance'] = True
            if 'link_entrance' in scene.payload:
                # An ordinary entrance on the fresh frame may be a different character.
                params['expect_link_entrance'] = True
        nodes={'LabySceneActionOnce':dict(recognition='Custom',custom_recognition=NAME,
            custom_recognition_param=params,roi=[0,0,1280,720],action='Click',
            # Once the animation is gone, return to the caller's page reader immediately.
            target=target if final else [640,520,1,1],max_hit=1,next=[],timeout=0,pre_delay=0,post_delay=0)}
        if not tasker.resource.override_pipeline(nodes):raise native.NativeInputNotSent(dict(input_execution='not_sent',pre_input_validation_failed=True,reason='scene_action_install_failed'))
        with (timings or Timings()).measure('page_wait'):receipt=native.run(tasker,'LabySceneActionOnce',reset_hits=('LabySceneActionOnce',))
        _checkpoint(tasker,stopped)
        found=next((n for n in receipt.get('nodes',[]) if n.get('name')=='LabySceneActionOnce' and n.get('completed') is True),None)
        if receipt.get('native_ok') is not True or found is None or found.get('action',{}).get('success') is not True:raise BatchStopped('scene_input_unknown')
        return receipt
    if action=='advance_revived_battle' and scene.payload.get('battle_failure_layout')!='two_button':
        raise native.NativeInputNotSent(dict(input_execution='not_sent',pre_input_validation_failed=True,reason='battle_failure_layout_unknown'))
    if action=='retry_owned_boss' and scene.payload.get('ordinary_retry_verified') is not True:
        raise native.NativeInputNotSent(dict(input_execution='not_sent',pre_input_validation_failed=True,reason='battle_failure_layout_unknown'))
    if action=='confirm_move' and (scene.payload.get('move_target_verified') is not True
            or scene.payload.get('same_frame') is not True or type(scene.payload.get('node_type')) is not int
            or scene.payload['node_type'] not in _MOVE_KINDS.values()):
        raise native.NativeInputNotSent(dict(input_execution='not_sent',pre_input_validation_failed=True,reason='move_target_unknown'))
    control=scene.payload.get('controls',{}).get(_ACTIONS[action][1])
    if type(control) is not dict or not _box(control.get('box')) or not _score(control.get('score')):raise native.NativeInputNotSent(dict(input_execution='not_sent',pre_input_validation_failed=True,reason='scene_action_control_unknown'))
    key=control['anchor'];nodes={};guard_kind=scene.kind;click_offset=None
    # A Boss result can remain globally UNKNOWN while its dedicated/legacy
    # next-button template is reliable. Autoplay creates this transient typed
    # scene only after an owned Boss start; keep the fresh action guard on the
    # actual UNKNOWN classifier result and the current control anchor.
    if (scene.kind=='boss_summary'
            and scene.payload.get('same_frame') is True and scene.payload.get('source')=='maa'
            and classify_scene(scene.payload.get('anchors',{}))[0]=='unknown'):
        guard_kind='unknown'
    if action=='challenge':
        # Reuse the existing native text control; the template includes chrome
        # outside the clickable button and must not supply its random target.
        nodes['LabySceneActionControl']=_resolved_owner_node(tasker,'LabyNormalChallengeButton',
            alias='LabySceneActionControl')
    elif action=='back_to_map' and control.get('compact'):
        nodes['LabySceneActionControl']=_resolved_owner_node(tasker,'LabyCompactChallengeMap',
            alias='LabySceneActionControl')
        # The OCR crop covers the caption on the rim. Click inside the round icon above it.
        click_offset=[15,-25,-30,-12]
    elif scene.kind=='chest' and key in ('RUN_CLEAR_CHEST_CONFIRM_BUTTON','CONFIRM'):
        # The template extends beyond the hitbox. Click the fresh text inside the bottom button.
        nodes['LabySceneActionControl']=dict(recognition='OCR',expected=_OCR['CONFIRM'][0],roi=[505,606,268,66],threshold=.8,action='DoNothing',next=[])
        _remember_evidence('LabySceneActionControl','common.confirm')
    elif key=='RUN_RESULT_CLOSE_BUTTON':
        # The result template includes a non-clickable border; reuse the
        # existing native close text target for CLEAR and score-result pages.
        pattern,roi=_OCR['ITEM_CLOSE']
        nodes['LabySceneActionControl']=dict(recognition='OCR',expected=pattern,roi=roi,threshold=.8,action='DoNothing',next=[])
        _remember_evidence('LabySceneActionControl','common.close')
    elif key in _OCR:
        # OCR detection boxes tightly enclose the glyphs; they are not a
        # usable detector ROI. Reuse the calibrated ROI; the native And node
        # clicks its current OCR match after the page and anchor are checked.
        pattern,roi=_OCR[key];nodes['LabySceneActionControl']=dict(recognition='OCR',expected=pattern,roi=roi,threshold=.8,action='DoNothing',next=[])
        if key in _OCR_EVIDENCE:
            evidence_key,evidence_params=_OCR_EVIDENCE[key]
            _remember_evidence('LabySceneActionControl',evidence_key,evidence_params)
    else:
        spec=_anchors().get(key)
        if spec is None:raise native.NativeInputNotSent(dict(input_execution='not_sent',pre_input_validation_failed=True,reason='scene_action_control_unknown'))
        nodes['LabySceneActionControl']=dict(recognition='Or',
            any_of=[f'LabySceneTemplate_{key}_{i}' for i in range(len(spec['rois']))],
            action='DoNothing',next=[])
        click_offset=_click_target_offset(spec['template'])
    guard=dict(kind=guard_kind,control_logical=_ACTIONS[action][1],control_anchor=key)
    if action in ('challenge','back_to_map'):guard['compact']=control.get('compact', False)
    if action=='advance_revived_battle':guard['battle_failure_layout']='two_button'
    if action=='retry_owned_boss':guard['ordinary_retry_verified']=True
    if scene.payload.get('probe_kinds') is not None:guard['probe_kinds']=scene.payload['probe_kinds']
    if action=='confirm_move':guard.update(node_type=scene.payload['node_type'],move_target_verified=True)
    nodes['LabySceneActionGuard']=dict(recognition='Custom',custom_recognition=NAME,custom_recognition_param=guard,roi=[0,0,1280,720],action='DoNothing',next=[])
    target=([640,360,1,1] if action=='advance_character_animation' else [640,360,1,1] if action=='advance_final_animation'
            and scene.kind!='clear_reward_animation' else [640,645,1,1] if action=='advance_final_animation' else True)
    nodes['LabySceneActionOnce']=dict(recognition='And',all_of=['LabySceneActionControl','LabySceneActionGuard'],action='Click',target=target,
        max_hit=1,next=[],timeout=3000,pre_delay=0,post_delay=0)
    # The current recognition supplies the target. Clear any inset left by an earlier override.
    if action in ('challenge','back_to_map') and click_offset is None:click_offset=[0,0,0,0]
    if target is True and click_offset is not None:nodes['LabySceneActionOnce']['target_offset']=click_offset
    if not tasker.resource.override_pipeline(nodes):raise native.NativeInputNotSent(dict(input_execution='not_sent',pre_input_validation_failed=True,reason='scene_action_install_failed'))
    timings=timings or Timings()
    input_proof = {'require_input': True} if action == 'retry_owned_boss' else {}
    with timings.measure('page_wait'):
        receipt=native.run(tasker,'LabySceneActionOnce',reset_hits=('LabySceneActionOnce',),**input_proof)
    _checkpoint(tasker,stopped)
    found=next((n for n in receipt.get('nodes',[]) if n.get('name')=='LabySceneActionOnce' and n.get('completed') is True),None)
    if receipt.get('native_ok') is not True or found is None or found.get('action',{}).get('success') is not True:raise BatchStopped('scene_input_unknown')
    return receipt

def runtime_resource(tasker):
    # Direct Maa getters create new wrapper objects; bind retains the Owner.
    resource=getattr(tasker,'_resource_holder',None) or getattr(tasker,'_labyrinth_scene_resource',None)
    if resource is None:
        resource=tasker.resource;tasker._labyrinth_scene_resource=resource
    return resource

def read_item_reward_through_connection(tasker, timings, batch, read, *, source, reason):
    try:
        return read()
    except BatchStopped as error:
        if error.args != (reason,):
            raise
    # The selection is already journaled. Observe the pending result without resending it.
    batch.checkpoint()
    scene = MaaSceneRuntime(tasker, timings=timings)
    current = scene.observe(probe_kinds=('item_reward',))
    batch.checkpoint()
    if current.kind == 'connecting':
        scene.wait_for(batch, {'item_reward'}, source=source,
                       timeout=REWARD_CONNECTION_TIMEOUT_SECONDS, reason=reason)
    elif source == 'relic_reward' and current.kind in ('unknown', 'map'):
        # The map can be visible before the result modal has finished opening.
        scene.wait_for(batch, {'item_reward'}, source={source, 'map'},
                       timeout=ITEM_REWARD_TRANSITION_TIMEOUT_SECONDS, reason=reason)
    elif current.kind != 'item_reward':
        raise BatchStopped(current.kind if current.kind in ('date_changed', 'disconnected') else reason)
    return read()


class MaaSceneRuntime:
    def __init__(self,tasker,stamp=None,*,timings=None,stopped=None):
        self.tasker=tasker;self.stamp=stamp;self.timings=timings or Timings();self.stopped=stopped
        self.observer=install_scene(runtime_resource(tasker),stopped=stopped)
    def observe(self,*,timeout=OBSERVATION_TIMEOUT_SECONDS,probe_kinds=None,expect_joined=False,expect_idle_home=False,expect_shop_modal=None,expect_item_reward=False,expect_link_entrance=False,expect_battle=False):
        scope=probe_kinds if probe_kinds is not None else getattr(self,'_scene_probe_kinds',None)
        return observe_scene(self.tasker,stopped=self.stopped,timings=self.timings,timeout=timeout,
                             probe_kinds=scope,expect_joined=expect_joined,expect_idle_home=expect_idle_home,
                             expect_shop_modal=expect_shop_modal,expect_item_reward=expect_item_reward,
                             expect_link_entrance=expect_link_entrance,expect_battle=expect_battle)
    def perform(self,scene,action,*,target=None):return perform_scene_action(self.tasker,scene,action,stopped=self.stopped,timings=self.timings,target=target)
    def wait_for(self,batch,allowed,*,source=None,accept=None,timeout=30,reason='scene_readback_unknown',
                 acquisition_fields=None,final_fields=None,confirm_team_entry=False):
        """Business wait with independent owned acquisition and final-settlement drivers."""
        from .autoplay import _poll_pause, _native_ok, _owned_boss_summary_scene
        sources={source} if isinstance(source,str) else set(source or ())
        player_log.begin_scene_wait()
        previous_kind = None
        saw_team = False
        started=native.active_now()
        checked_at = started
        parent_deadline=native.RUN_DEADLINE.get()
        deadline=min(parent_deadline,started+timeout)
        read_deadline = deadline
        last_observed = None
        observations = 0
        stalls = 0
        role_connection=('role_reward' in sources or 'free_role_reward' in sources) and acquisition_fields is not None
        animation_off=bool(getattr(batch,'animation_setting_off',False))
        late_link = (source == 'character_animation' and reason == 'link_result_unknown'
                     and final_fields is None and type(acquisition_fields) is dict
                     and acquisition_fields.get('source') == 'maa'
                     and all(type(acquisition_fields.get(k)) is int and acquisition_fields[k] > 0
                             for k in ('enter_id', 'block_id')))
        connection_deadline=min(parent_deadline,started+max(timeout,REWARD_CONNECTION_TIMEOUT_SECONDS)) if role_connection else deadline
        joined_read_deadline=None
        token=native.RUN_DEADLINE.set(deadline);acquisition_clicks=0;last_acquisition=-float('inf')
        def advance_owned(operation,fields,send):
            try:
                batch.transaction(operation,fields,send)
                return True
            except BatchStopped as error:
                cause=error.__cause__
                receipt=cause.receipt if isinstance(cause,native.NativeInputNotSent) else {}
                proof=receipt.get('native_evidence',{})
                # A fresh page can replace the owned animation before its guard runs.
                # Only affirmative no-input evidence permits another pure observation.
                if (error.args==('native_input_not_sent',)
                        and isinstance(cause,native.NativeInputNotSent)
                        and receipt.get('input_execution')=='not_sent'
                        and receipt.get('pre_input_validation_failed') is not True
                        and proof.get('entry')=='LabySceneActionOnce'
                        and proof.get('recognition_failed') is True
                        and proof.get('action_started') is False):return False
                raise
        previous_probe=getattr(self,'_scene_probe_kinds',None)
        probe_kinds=set(allowed)|sources
        if final_fields is not None:probe_kinds.update(('boss_summary','battle_victory'))
        if acquisition_fields is not None:probe_kinds.add('character_animation')
        self._scene_probe_kinds=_probe_scope(probe_kinds)
        # A late entrance after a link reward requires its own fresh nameplate.
        # A client already confirmed as '不播放' shows no entrance
        # animation; unknown frames are page transitions then, so never spend
        # a blind tap on them. An explicit character_animation frame still
        # drives the skip in case the setting was changed mid-run.
        animation_kinds=(('character_animation',) if source=='character_animation'
            else ('character_animation',) if animation_off
            else ('unknown','event_animation','character_animation'))

        def log_failure(stage, failed_at, error=None, *, retrying=False):
            last = '无'
            if last_observed is not None:
                task_id = last_observed.native['task_id']
                last = f'{last_observed.kind}（task={task_id}）'
                anchors = sorted(last_observed.payload.get('anchors', {}))
                if anchors:
                    last += '，命中标记=' + '/'.join(anchors[:8])
            if late_link and not retrying:
                last += f'，已确认推进 {acquisition_clicks} 次角色动画。如仍停在加入画面，请附上遮挡账号信息后的截图'
            transcript = native.stall_transcript(error)
            pending = getattr(error, 'native_task', None)
            native_detail = f'，{transcript}' if transcript else ''
            elapsed = min(failed_at, read_deadline) - started
            player_log.wait_failure(stage='page_readback', reason=reason, wait_note=stage,
                                    expected_pages='/'.join(sorted(allowed)),
                                    source_page='/'.join(sorted(sources)) or None,
                                    wait_ms=max(0, round(elapsed * 1000)),
                                    budget_ms=max(0, round((read_deadline - started) * 1000)),
                                    observations=observations,
                                    last_page=last_observed.kind if last_observed is not None else None,
                                    last_task=last_observed.native.get('task_id') if last_observed is not None else None,
                                    timeout_node=pending[0] if pending else None,
                                    timeout_task=pending[1] if pending else None,
                                    native_idle=error.native_stop.get('idle') is True if pending else None)
            player_log.text(f'黎明界页面读回失败（{reason}）：阶段={stage}，'
                            f'起始页={"/".join(sorted(sources)) or "无"}，等待页={"/".join(sorted(allowed))}，'
                            f'等待={elapsed:.1f}/{read_deadline - started:.1f} 秒，'
                            f'已完成观察={observations}，上次观察={last}{native_detail}'
                            + ('，原生任务已空闲，尝试重新取图，取图恢复待确认' if retrying else ''))

        try:
            while True:
                batch.checkpoint()
                read_deadline=joined_read_deadline if joined_read_deadline is not None else deadline
                checked_at = native.active_now()
                remaining=read_deadline-checked_at
                if remaining<=0:raise BatchStopped(reason)
                native.RUN_DEADLINE.set(read_deadline)
                try:
                    # One frame keeps the product's single-page budget so that a
                    # hung dispatch cannot spend the whole business wait; the
                    # caller's shorter timeout and the parent deadline still win.
                    budget = min(OBSERVATION_TIMEOUT_SECONDS, timeout, remaining)
                    if late_link and acquisition_clicks:
                        after = self.observe(timeout=budget, probe_kinds=sorted(_RULES), expect_link_entrance=True)
                    else:
                        after = self.observe(timeout=budget)
                except RuntimeError as error:
                    if str(error) not in _NATIVE_WAIT_DEADLINES:raise
                    batch.checkpoint()
                    if (stalls>=SCENE_READ_STALL_RETRIES
                            or not native.retry_after_stall(error,self.tasker)
                            or native.active_now()>=read_deadline):
                        raise
                    stalls+=1
                    log_failure('单帧取图超时',native.active_now(),error,retrying=True)
                    continue
                batch.checkpoint()
                native.RUN_DEADLINE.set(deadline)
                accept_deadline=read_deadline if after.kind=='joined' else deadline
                joined_read_deadline=None
                checked_at = native.active_now()
                if checked_at >= accept_deadline:
                    read_deadline = accept_deadline
                    raise BatchStopped(reason)
                _native_ok(after.native)
                last_observed = after
                observations += 1
                if after.kind in ('date_changed','disconnected'):raise BatchStopped(after.kind)
                if confirm_team_entry:
                    repeated = after.kind == previous_kind
                    previous_kind = after.kind
                    # A transient team reading can be followed by the original challenge page.
                    if after.kind == 'team':
                        saw_team = True
                        if not repeated:
                            continue
                    elif after.kind in sources and after.kind in allowed and not (saw_team and repeated):
                        _poll_pause(self.tasker,batch,'LabySceneTransitionPollSpacing',reason)
                        continue
                if after.kind=='connecting':
                    # A confirmed reward can spend its whole short transition window loading.
                    # Extend once from the original start; neither repeated frames nor pauses reset it.
                    if connection_deadline>deadline:
                        deadline=connection_deadline
                        native.RUN_DEADLINE.set(deadline)
                    _poll_pause(self.tasker,batch,'LabySceneTransitionPollSpacing',reason);continue
                # An owned summon may expose MAP before its actual JOINED popup.
                if acquisition_fields is not None and final_fields is None and after.kind=='map' and 'map' not in allowed:
                    _poll_pause(self.tasker,batch,'LabySceneTransitionPollSpacing',reason);continue
                # A recognized background with its business field still absent is
                # pending, not a changed area. Never copy the previous area into it.
                # An owned final phase keeps MAP as settlement background under this deadline.
                partial_map=after.kind=='map' and (final_fields is not None or type(after.payload.get('area')) is not int)
                if final_fields is not None and after.kind=='unknown':
                    recovered=_owned_boss_summary_scene(after,final_fields)
                    if recovered is not None:after=recovered
                    elif 'BATTLE_IN_PROGRESS_MENU_BUTTON' not in after.payload.get('anchors',{}):
                        phase=final_fields['settlement_phase'];key=(final_fields['enter_id'],phase)
                        previous=getattr(self,'_final_settlement_progress',(None,0,-float('inf')))
                        count,last=previous[1:] if previous[0]==key else (0,-float('inf'))
                        if count>=40:raise BatchStopped('final_settlement_click_limit')
                        if native.active_now()-last>=1.5:
                            right=(count%4 in (1,3) if phase=='before_score' else count>=3)
                            target=[1093,660,1,1] if right else [640,520,1,1]
                            def advance_final(oid):
                                batch.checkpoint();sent=self.perform(after,'advance_final_unknown',target=target);_native_ok(sent,action=True)
                                return self.stamp(operation_id=oid,**final_fields,native=sent,input_native=sent,input_action_verified=True)
                            if advance_owned('advance_final_unknown',final_fields,advance_final):
                                self._final_settlement_progress=(key,count+1,native.active_now())
                        _poll_pause(self.tasker,batch,'LabySceneTransitionPollSpacing',reason);continue
                if (acquisition_fields is not None and final_fields is None and after.kind in animation_kinds
                        and not _victory_reward_transition(after.kind, after.payload.get('anchors', {}))):
                    if acquisition_clicks>=40:raise BatchStopped('character_acquisition_click_limit')
                    if native.active_now()-last_acquisition>=.65:
                        def advance(oid):
                            batch.checkpoint();sent=self.perform(after,'advance_character_animation');_native_ok(sent,action=True)
                            return self.stamp(operation_id=oid,**acquisition_fields,native=sent,input_native=sent,input_action_verified=True)
                        if advance_owned('advance_character_animation',acquisition_fields,advance):
                            acquisition_clicks+=1;last_acquisition=native.active_now()
                        elif role_connection and 'joined' in allowed:
                            # A replaced animation sent no input. Give the joined popup one
                            # fresh read; other pages and all inputs keep the original deadline.
                            joined_read_deadline=min(parent_deadline,native.active_now()+timeout)
                    _poll_pause(self.tasker,batch,'LabySceneTransitionPollSpacing',reason);continue

                if after.kind in allowed and not partial_map:
                    accepted=accept is None or accept(after)
                    batch.checkpoint()
                    checked_at = native.active_now()
                    if checked_at >= accept_deadline:
                        read_deadline = accept_deadline
                        raise BatchStopped(reason)
                    if accepted:
                        if acquisition_fields is not None:
                            after=Scene(after.kind,after.native,dict(after.payload,acquisition_driver_advanced=acquisition_clicks>0))
                        player_log.clear_wait_failure()
                        return after
                if after.kind not in allowed and after.kind not in sources|{'unknown'}:raise BatchStopped(reason)
                passive = (after.kind == 'unknown' and not confirm_team_entry
                           and acquisition_fields is None and final_fields is None)
                _poll_pause(self.tasker,batch,
                            'LabySceneObservationPollSpacing' if passive else 'LabySceneTransitionPollSpacing',reason)
        except BatchStopped as error:
            if error.args == (reason,):
                stage = '页面等待到期' if checked_at >= read_deadline else '页面未通过核对'
                log_failure(stage, checked_at)
            raise
        except RuntimeError as error:
            stage = _NATIVE_WAIT_DEADLINES.get(str(error))
            if stage is None:raise
            batch.checkpoint()
            log_failure(stage, native.active_now(), error)
            raise BatchStopped(reason) from error
        finally:
            native.RUN_DEADLINE.reset(token);self._scene_probe_kinds=previous_probe
    def close(self):self.tasker=None;self.observer=None
