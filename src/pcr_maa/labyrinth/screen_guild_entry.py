"""Read the guild, difficulty and ticket confirmation from the departure screens."""
import hashlib
import json
import re

import cv2
from maa.custom_recognition import CustomRecognition

from .. import native, ocr_texts
from ..frame_recognition import same_frame_context
from . import screen_opening_invite as invite
from .autoplay import _detail
from .batch import BatchStopped
from .game_session import _box, _root
from .scene import runtime_resource


SCENES = invite.SCENES | {'guild', 'difficulty', 'guild_confirmation', 'home'}
_NAMES = ('美食殿堂', '破晓之星', '咲恋救济院', '王宫骑士团', '拉比林斯',
          '慈乐之音', '恶魔伪王国军', '伊丽莎白牧场', '墨丘利财团', '暮光流星群')
# The CN OCR model reads the first glyph of the full 咲恋救济院 name as 联.
_GUILD_ALIAS = '联恋救济院'
_GUILD_IDS = {name: index for index, name in enumerate(_NAMES, 1)}
_GUILD_IDS[_GUILD_ALIAS] = _GUILD_IDS['咲恋救济院']
_CALLBACK = 'LabyrinthScreenGuild'
_NODE = 'LabyScreenGuildRead'
_WORDS = 'LabyScreenGuildWords'
_BADGE = 'LabyScreenGuildBadge'
_PAGES = {'guild', 'difficulty', 'guild_confirmation'}


def _words(raw):
    output = []
    for word in (raw or {}).get('filtered', []):
        box = word.get('box')
        score = word.get('score')
        if (_box(box) and isinstance(word.get('text'), str) and
                type(score) in (int, float) and .80 <= score <= 1):
            output.append((re.sub(r'\s+', '', word['text']), box))
    return output


def _in(box, roi):
    x, y, w, h = box
    left, top, right, bottom = roi
    return left <= x and top <= y and x + w <= right and y + h <= bottom


def _one(words, pattern, roi):
    hits = [box for text, box in words if re.fullmatch(pattern, text) and _in(box, roi)]
    return hits[0] if len(hits) == 1 else None


def _center(box):
    return (box[0] + box[2] // 2, box[1] + box[3] // 2)


def _radio_selected(image, x, y):
    patch = image[y-6:y+7, x-6:x+7, :3].astype('int16')
    return ((patch[:, :, 0] > 160) & (patch[:, :, 0] - patch[:, :, 2] > 45)).mean() > .80


def _badge(context, image):
    # The small white numeral has a dark outline and a colored patterned background.
    # Preserve the entire badge's digit area and let the OCR engine reject blank glyphs.
    glyph = cv2.inRange(image[39:65, 1107:1143], (187, 187, 187), (255, 255, 255))
    if cv2.countNonZero(glyph) < 12:
        return None
    scaled = cv2.resize(255 - glyph, None, fx=4, fy=4, interpolation=cv2.INTER_CUBIC)
    gray_bgr = cv2.cvtColor(scaled, cv2.COLOR_GRAY2BGR)
    raw = context.run_recognition(_BADGE, gray_bgr,
                                  {_BADGE: dict(roi=[0, 0, scaled.shape[1], scaled.shape[0]])})
    rows = _words(getattr(raw, 'raw_detail', None))
    if len(rows) == 1 and re.fullmatch('[1-5]', rows[0][0]):
        return int(rows[0][0])
    return None


def classify(words, image, badge=None):
    """Reject ambiguous controls, clipped cards, and the dimmed page behind a modal."""
    if _one(words, ocr_texts.text('labyrinth.departure_reward_title'), (475, 19, 820, 95)):
        return _departure_rewards(words)
    title = _one(words, ocr_texts.text('labyrinth.guild_confirm_title'), (400, 0, 890, 105))
    if title:
        button = _one(words, ocr_texts.text('labyrinth.depart'), (740, 540, 1170, 715))
        line = ''.join(text for text, box in words if _in(box, (250, 80, 1050, 192)))
        guilds = {guild_id for name, guild_id in _GUILD_IDS.items() if name in line}
        costs = re.findall(ocr_texts.text('labyrinth.guild.ticket_line'), line)
        if not button or len(guilds) != 1 or costs != ['1']:
            return None
        return {'scene':'guild_confirmation', 'quoted_guild_id':next(iter(guilds)),
                'ticket_price':1, 'controls':{'confirm_departure':button}}
    if _one(words, ocr_texts.text('labyrinth.guild_difficulty_change'), (460, 15, 825, 93)):
        cancel = _one(words, ocr_texts.text('common.cancel'), (335, 577, 648, 684))
        apply = _one(words, ocr_texts.text('labyrinth.guild.apply_difficulty'), (648, 577, 935, 684))
        controls = {}
        selected = []
        for text, box in words:
            match = re.fullmatch(ocr_texts.text('labyrinth.guild.difficulty_option'), text)
            if not match or not _in(box, (390, 93, 535, 560)):
                continue
            level = int(match[1])
            x, y = 378, _center(box)[1] + 39
            if not 111 <= y <= 565:
                continue
            if str(level) in controls:
                return None
            controls[str(level)] = [x-4, y-4, 8, 8]
            if _radio_selected(image, x, y):
                selected.append(level)
        if not controls or len(selected) > 1 or not cancel:
            return None
        return {'scene':'difficulty', 'levels':sorted(map(int, controls)),
                'selected_level':selected[0] if selected else None,
                'controls':dict(controls, cancel=cancel, apply=apply)}
    if not _one(words, ocr_texts.text('labyrinth.guild_prompt') + r'[。.]?', (350, 75, 956, 161)):
        return None
    if not _one(words, ocr_texts.text('labyrinth.withdraw.map_title'), (55, 0, 300, 85)):
        return None
    button = _one(words, ocr_texts.text('labyrinth.guild_difficulty_change'), (1035, 58, 1205, 115))
    if button:
        # The input area is the blue badge above the caption. The lower edge
        # of the text itself can receive an Android click without opening it.
        x = _center(button)[0]
        button = [x - 5, button[1] - 27, 10, 10]
    choices = [box for text, box in words
               if ocr_texts.fullmatches('labyrinth.select', text) and _in(box, (5, 517, 1268, 614))]
    labels = [(text, box) for text, box in words if _in(box, (6, 423, 1274, 509))
              and not re.fullmatch(ocr_texts.text('labyrinth.guild.nightmare_suffix'), text)]
    guilds = {}
    for control in choices:
        x = _center(control)[0]
        lines = sorted(((box[1], text) for text, box in labels if abs(x - _center(box)[0]) <= 30))
        guild_id = _GUILD_IDS.get(''.join(text for _, text in lines))
        if guild_id is None:
            continue
        guild = str(guild_id)
        if guild in guilds:
            return None
        guilds[guild] = control
    if not guilds:
        return None
    return {'scene':'guild', 'visible_guild_ids':sorted(map(int, guilds)), 'difficulty':badge,
            'controls':dict(guilds, open_difficulty=button)}


def _departure_mark_guild(name):
    if re.fullmatch(re.escape(_NAMES[3]) + ocr_texts.text('labyrinth.guild.nightmare_suffix'), name):
        name = _NAMES[3]
    return _GUILD_IDS.get(name)


def _departure_rewards(words):
    close = _one(words, ocr_texts.text('common.close'), (487, 584, 794, 678))
    if not close or not _one(words, ocr_texts.text('labyrinth.event_obtained_message'), (480, 78, 805, 161)):
        return None
    pattern = re.compile(ocr_texts.text('labyrinth.guild.departure_mark_line'))
    complete, fragments = [], []
    for text, box in words:
        if not _in(box, (420, 192, 907, 290)):
            continue
        if mark := pattern.fullmatch(text):
            complete.append(_departure_mark_guild(mark[1]))
        else:
            fragments.append((box[1], box[0], text))
    if len(complete) > 1:
        return None
    wrapped = None
    if len(fragments) == 2:
        (top, left, first), (bottom, next_left, second) = sorted(fragments)
        if 12 <= bottom - top <= 40 and abs(left - next_left) <= 24:
            if mark := pattern.fullmatch(first + second):
                wrapped = _departure_mark_guild(mark[1])
    guild = complete[0] if complete else wrapped
    if guild is None or (wrapped is not None and wrapped != guild):
        return None
    grants = {'mark':1}
    view = dict(scene='opening', opening_step='departure_reward', guild_id=guild,
                actual_guild_id=guild, departure_rewards=grants,
                controls={'opening_departure_reward_close':close})
    rows = [text for text, box in words if _in(box, (420, 315, 907, 418))]
    if not rows:
        return None if guild in (3, 5) else view
    item = re.fullmatch(r'(.+?)[×xX]1', rows[0]) if len(rows) == 1 else None
    if not item:
        return None
    from .screen_inventory_relics import _names
    oath_suffix = ocr_texts.text('labyrinth.guild.oath_suffix')
    name = _NAMES[2] + oath_suffix if item[1] == _GUILD_ALIAS + oath_suffix else item[1]
    relic = _names().get(name)
    if relic is None and guild not in (3, 5):
        # Some guilds have no second-row entry in the shipped relic catalog.
        # The printed selection mark identifies the guild independently.
        return view
    # CN labyrinth_enter_reward (type 26) maps each guild's departure row
    # to 40001..40010. The separate add_relic_id effect is not on this receipt.
    if relic != 40000 + guild:
        return None
    if guild == 3 and name != _NAMES[2] + oath_suffix:
        return None
    grants['oath' if guild == 3 else 'relic'] = 1
    view.update(departure_relic_name=name, added_relic_ids=[relic])
    return view


def _parameters(port):
    return port.progress.get('target_guild_id', port.progress.get('guild_id')), port.settings.difficulty


def choose(port, before, progress, decision):
    if before.get('scene') == 'opening':
        return invite.choose(port, before, progress, decision)
    guild, level = _parameters(port)
    if type(guild) is not int or not 1 <= guild <= len(_NAMES) or type(level) is not int or not 1 <= level <= 5:
        return None
    scene = before.get('scene')
    last = progress.get('last_action') or {}
    common = {'guild_id':guild, 'difficulty':level}
    if scene == 'guild':
        actual = before.get('difficulty')
        if actual is None and last.get('type') == 'keep_difficulty':
            # The selected radio was observed in the modal immediately before returning.
            actual = last.get('difficulty')
        if actual != level:
            return dict(common, type='open_difficulty') if before['controls'].get('open_difficulty') else None
        visible = before['visible_guild_ids']
        if guild in visible:
            return dict(common, type='select_guild')
        if guild < min(visible) or guild > max(visible):
            return dict(common, type='browse_guild', direction='previous' if guild < min(visible) else 'next')
    elif scene == 'difficulty':
        if before['selected_level'] == level:
            if last.get('type') == 'pick_difficulty' and last.get('difficulty') == level:
                return dict(common, type='apply_difficulty') if before['controls'].get('apply') else None
            return dict(common, type='keep_difficulty')
        if level in before['levels']:
            return dict(common, type='pick_difficulty')
        return dict(common, type='browse_difficulty', direction='previous' if level < min(before['levels']) else 'next')
    elif scene == 'guild_confirmation' and before.get('quoted_guild_id') == guild and before.get('ticket_price') == 1:
        if last.get('type') == 'select_guild' and last.get('guild_id') == guild and last.get('difficulty') == level:
            return dict(common, type='confirm_departure')
    return None


def _action_box(action, data):
    controls = data['controls']
    kind = action['type']
    page = data['scene']
    if page == 'opening' and kind == 'opening_departure_reward_close':
        if data.get('opening_step') == 'departure_reward' and invite.verified_departure(data, action['guild_id']):
            return controls.get(kind)
        return None
    if page == 'guild':
        if kind == 'select_guild':
            if data['difficulty'] is not None and data['difficulty'] != action['difficulty']:
                return None
            return controls.get(str(action['guild_id']))
        if kind == 'open_difficulty':
            return controls.get(kind)
        if kind == 'browse_guild':
            return [635, 336, 8, 8]
    if page == 'difficulty':
        if kind == 'pick_difficulty':
            return controls.get(str(action['difficulty']))
        if kind in ('apply_difficulty','keep_difficulty') and data['selected_level'] == action['difficulty']:
            return controls.get('apply' if kind == 'apply_difficulty' else 'cancel')
        if kind == 'browse_difficulty':
            return [630, 340, 6, 6]
    if (page == 'guild_confirmation' and kind == 'confirm_departure' and data['ticket_price'] == 1
            and data['quoted_guild_id'] == action['guild_id']):
        return controls.get(kind)
    return None


class GuildRecognition(CustomRecognition):
    def analyze(self, context, argv):
        image = argv.image
        if image is None or image.shape != (720,1280,3) or context.tasker.stopping:
            return None
        context = same_frame_context(context, image)
        result = context.run_recognition(_WORDS, image)
        words = _words(getattr(result, 'raw_detail', None))
        data = classify(words, image)
        if data is None:
            return None
        if data['scene'] == 'guild':
            data['difficulty'] = _badge(context, image)
        data['frame'] = hashlib.sha256(image.tobytes()).hexdigest()
        params = json.loads(argv.custom_recognition_param or 'null') or {}
        action = params.get('action')
        if action:
            prior = params.get('visible')
            if 'observed_relic_ids' in params and data.get('added_relic_ids') != params['observed_relic_ids']:
                return None
            if prior is not None and prior != data.get('visible_guild_ids', data.get('levels')):
                return None
            if action['type'] == 'select_guild' and params.get('observed_difficulty') is not None:
                if data.get('difficulty') != params['observed_difficulty']:
                    return None
            target = _action_box(action, data)
            return self.AnalyzeResult(target, data) if target else None
        return self.AnalyzeResult([1,1,2,2],data)


def _install(port):
    resource = runtime_resource(port.tasker)
    if not isinstance(getattr(resource,'_screen_guild_recognition',None),GuildRecognition):
        recog = GuildRecognition()
        ocr = dict(recognition='OCR', expected=r'.+', roi=[0,0,1280,720], threshold=.80,
                   action='DoNothing', next=[], pre_delay=0, post_delay=0)
        nodes = {_WORDS:ocr, _BADGE:dict(ocr, expected='^[1-5]$', roi=[1107,36,36,37], only_rec=True),
                 _NODE:dict(recognition='Custom', custom_recognition=_CALLBACK, action='DoNothing',
                            next=[], timeout=0, pre_delay=0, post_delay=0)}
        if not resource.override_pipeline(nodes) or not resource.register_custom_recognition(_CALLBACK,recog):
            raise BatchStopped('screen_guild_resource_unavailable')
        resource._screen_guild_recognition = recog
    return resource


def probe(port):
    if port.stop():
        raise BatchStopped('stopped')
    _install(port)
    receipt = native.run(port.tasker, _NODE)
    if not receipt.get('native_ok'):
        return None
    view = _detail(_root(receipt,_NODE).get('recognition'))
    if view and view.get('scene') in ('guild', 'difficulty'):
        view['guild_read_id'] = receipt['task_id']
    return view


def observe(port, scene):
    kind = scene.kind
    pending = port.progress.get('pending_action') or (port.progress.get('pending') or {}).get('action') or {}
    departure = invite._near_departure(port.progress)
    probed = kind in (_PAGES | {'unknown', 'home'}) or (departure and kind in ('map', 'item_reward'))
    if probed:
        found = probe(port)
        if found is not None:
            if found['scene'] != 'opening':
                return found
            if found['guild_id'] != invite._departure_guild(port.progress):
                return dict(scene='unknown')
            return found
    if kind in invite.SCENES and (port.progress.get('opening_active') or pending.get('type') in ('select_guild', 'confirm_departure')):
        found = invite.observe(port, scene)
        if found is not None:
            return found
    return None


def dispatch(port, action, before):
    if before['scene'] == 'opening' and action['type'] != 'opening_departure_reward_close':
        return invite.dispatch(port, action, before)
    if port.stop():
        raise BatchStopped('stopped')
    if _action_box(action, before) is None:
        raise BatchStopped('screen_guild_guard_mismatch')
    resource = _install(port)
    node = 'LabyScreenGuildInputOnce'
    kind = action['type']
    params = {'action':action, 'visible':before.get('visible_guild_ids',before.get('levels')),
              'observed_difficulty':before.get('difficulty')}
    if kind == 'opening_departure_reward_close':
        params['observed_relic_ids'] = before.get('added_relic_ids')
    spec = dict(recognition='Custom', custom_recognition=_CALLBACK, custom_recognition_param=params,
                next=[], timeout=0, pre_delay=0, post_delay=0, max_hit=1, action='Click',target=True)
    if kind in ('browse_guild', 'browse_difficulty'):
        # For previous cards/stages drag the list right/down respectively.
        previous = action['direction'] == 'previous'
        if kind == 'browse_guild':
            begin, end = (330, 345), (930, 345)
        else:
            begin, end = (615, 205), (615, 475)
        if not previous:
            begin, end = end, begin
        spec.pop('target')
        spec.update(action='Swipe', begin=list(begin), end=list(end), duration=450)
    if not resource.override_pipeline({node: spec}):
        raise BatchStopped('screen_guild_pipeline_unavailable')
    receipt = native.run(port.tasker,node,reset_hits=(node,))
    if _root(receipt,node).get('action',{}).get('success') is not True:
        raise BatchStopped('screen_guild_input_unknown')
    return receipt


def reconcile(action, before, after):
    kind = action['type']
    scene = after.get('scene')
    level = action.get('difficulty')
    if kind.startswith('opening_'):
        return invite.reconcile(action, before, after)
    if kind in ('select_guild', 'confirm_departure'):
        if kind == 'select_guild' and scene == 'guild_confirmation':
            return after.get('quoted_guild_id') == action['guild_id'] and after.get('ticket_price') == 1
        if scene != 'opening' or after.get('guild_id') != action['guild_id']:
            return False
        if after.get('opening_step') == 'joined':
            return action['guild_id'] == 5 and after.get('joined_ids') == [106801]
        if after.get('opening_step') == 'departure_reward':
            return invite.verified_departure(after, action['guild_id'])
        return after.get('opening_step') == 'select' and after.get('actual_guild_id') == action['guild_id']
    if kind == 'open_difficulty':
        return scene == 'difficulty'
    if kind == 'pick_difficulty':
        return scene == 'difficulty' and after.get('selected_level') == level
    if kind in ('keep_difficulty','apply_difficulty'):
        # When the small badge is uncertain after applying, the next observation
        # opens the modal again and checks the selected radio before departure.
        return (scene == 'guild' and before.get('selected_level') == level
                and after.get('difficulty') in (level, None))
    if kind in ('browse_guild','browse_difficulty'):
        field = 'visible_guild_ids' if kind == 'browse_guild' else 'levels'
        a, b = before.get(field), after.get(field)
        if scene != before['scene'] or not a or not b:
            return False
        previous = action.get('direction') == 'previous'
        if not previous and action.get('direction') != 'next':
            return False
        expanded = min(b) < min(a) if previous else max(b) > max(a)
        if expanded:
            return True
        if kind != 'browse_guild':
            return False
        # A partly clipped card can lose its name at the edge. A shared named
        # card moving at least a quarter card width proves a horizontal scroll.
        shifts = []
        for guild in set(a) & set(b):
            old = before.get('controls', {}).get(str(guild))
            new = after.get('controls', {}).get(str(guild))
            if _box(old) and _box(new):
                shifts.append(_center(new)[0] - _center(old)[0])
        return bool(shifts) and all((dx if previous else -dx) >= 90 for dx in shifts)
    return False
