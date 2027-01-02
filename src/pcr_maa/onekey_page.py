"""Same-frame daily page recognition and one-use input guards.

The orchestration module retains the shared current/historical day policy.
"""
import hashlib
import re
from datetime import date
from uuid import uuid4

from maa.custom_recognition import CustomRecognition

from . import native
from . import ocr_texts
from .frame_recognition import same_frame_context
from .schedule import section_counts

ITEMS = ('arena_coins', 'princess_arena_coins', 'dungeon_skip', 'mana_skip',
         'exp_skip', 'normal_gacha_free', 'guild_like', 'house_items', 'memorial_rewards')


def _plain(pattern):
    """Extract the literal text from an anchored, metacharacter-free raw key."""
    if (not pattern.startswith('^') or not pattern.endswith('$')
            or re.search(r'[.^$*+?{}\[\]\\|()]', pattern[1:-1])):
        raise ocr_texts.OcrTextError('ocr_raw_literal_not_plain: ' + repr(pattern))
    return pattern[1:-1]


# The native button starts a game-managed batch, without an item allowlist.
# Nine visible rows and a later jewel delta do not bound hidden purchases/reset.
# Default closed. Only an explicit current-invocation operator attestation may
# supply the player-managed plan scope; it is never a machine settings audit.
ONEKEY_SCOPE_BLOCKER = 'onekey_hidden_paid_scope_unproven'

# Raw OCR texts come from the catalog; the exported tables stay plain text so
# receipts, schedule_onekey and historical evidence keep the same keys/values.
HIDE = _plain(ocr_texts.text('onekey.settings.option.hide'))
SHOW = _plain(ocr_texts.text('onekey.settings.option.show'))
SKIP_OPTION = _plain(ocr_texts.text('common.skip'))
CLAIM_OPTION = _plain(ocr_texts.text('onekey.settings.option.claim'))
DRAW_GACHA = _plain(ocr_texts.text('onekey.settings.option.draw_gacha'))
RESET_OPTION = _plain(ocr_texts.text('onekey.settings.option.reset'))
KEEP_RESET = _plain(ocr_texts.text('onekey.settings.option.keep_reset'))
LIKE_OPTION = _plain(ocr_texts.text('onekey.settings.option.like'))
BUY_OPTION = _plain(ocr_texts.text('common.buy'))
CONSUME_OPTION = _plain(ocr_texts.text('onekey.settings.option.consume'))
KEEP_CONSUME = _plain(ocr_texts.text('onekey.settings.option.keep_consume'))
SCHEDULE_TAB = _plain(ocr_texts.text('home.tab.schedule'))
GIFT_TAB = _plain(ocr_texts.text('home.tab.gift'))
EXECUTE_LABEL = _plain(ocr_texts.text('common.execute'))
TICKET_WORD = _plain(ocr_texts.text('common.scan_ticket'))
MANA_CATEGORY = _plain(ocr_texts.text('home.menu.mana_quest'))
EXP_CATEGORY = _plain(ocr_texts.text('home.menu.exp_quest'))

# These are row identities, not buttons to navigate/claim independently.
ROW_LABELS = dict(zip(ITEMS, (
    _plain(ocr_texts.text('onekey.rows.arena_coins')),
    _plain(ocr_texts.text('onekey.rows.princess_arena_coins')),
    _plain(ocr_texts.text('onekey.rows.dungeon_skip')),
    _plain(ocr_texts.text('onekey.rows.mana_skip')),
    _plain(ocr_texts.text('onekey.rows.exp_skip')),
    _plain(ocr_texts.text('onekey.rows.normal_gacha_free')),
    _plain(ocr_texts.text('onekey.rows.guild_like')),
    _plain(ocr_texts.text('onekey.rows.house_items')),
    _plain(ocr_texts.text('onekey.rows.memorial_rewards')))))
HEADERS = dict(zip(ITEMS, (
    _plain(ocr_texts.text('home.menu.arena')),
    _plain(ocr_texts.text('home.menu.arena')),
    _plain(ocr_texts.text('home.menu.dungeon')),
    _plain(ocr_texts.text('onekey.headers.explore')),
    _plain(ocr_texts.text('onekey.headers.explore')),
    _plain(ocr_texts.text('onekey.headers.gacha')),
    _plain(ocr_texts.text('onekey.headers.guild')),
    _plain(ocr_texts.text('home.page.guild_house')),
    _plain(ocr_texts.text('home.menu.memorial')))))


# Exact labels/options seen in parent's read-only scope frames. Ordinary gacha
# being free does not establish batch/reset safety. Diagnostic use only.
SETTINGS = {
    _plain(ocr_texts.text('onekey.settings.group.normal_shop')): ((HIDE, SHOW), HIDE),
    _plain(ocr_texts.text('onekey.settings.group.limited_shop')): ((HIDE, SHOW), HIDE),
    _plain(ocr_texts.text('onekey.settings.group.dungeon')): ((HIDE, SHOW, SKIP_OPTION), SKIP_OPTION),
    _plain(ocr_texts.text('onekey.settings.group.exp_quest')): ((HIDE, SHOW, SKIP_OPTION), SKIP_OPTION),
    _plain(ocr_texts.text('onekey.settings.group.mana_quest')): ((HIDE, SHOW, SKIP_OPTION), SKIP_OPTION),
    _plain(ocr_texts.text('onekey.settings.group.arena_coins')): ((HIDE, SHOW, CLAIM_OPTION), CLAIM_OPTION),
    _plain(ocr_texts.text('onekey.settings.group.princess_arena_coins')): ((HIDE, SHOW, CLAIM_OPTION), CLAIM_OPTION),
    _plain(ocr_texts.text('onekey.settings.group.normal_gacha')): ((HIDE, SHOW, DRAW_GACHA), DRAW_GACHA),
    _plain(ocr_texts.text('onekey.settings.group.normal_gacha_detail')): ((RESET_OPTION, KEEP_RESET), KEEP_RESET),
    _plain(ocr_texts.text('onekey.settings.group.guild_like')): ((HIDE, SHOW, LIKE_OPTION), LIKE_OPTION),
    _plain(ocr_texts.text('onekey.settings.group.guild_house')): ((HIDE, SHOW, CLAIM_OPTION), CLAIM_OPTION),
    _plain(ocr_texts.text('onekey.settings.group.mana_purchase')): ((HIDE, SHOW, BUY_OPTION), HIDE),
    _plain(ocr_texts.text('onekey.settings.group.mana_purchase_detail')): ((CONSUME_OPTION, KEEP_CONSUME), KEEP_CONSUME),
    _plain(ocr_texts.text('onekey.settings.group.memorial_rewards')): ((HIDE, SHOW, CLAIM_OPTION), CLAIM_OPTION),
}
SETTINGS_PASSIVE = {
    _plain(ocr_texts.text('onekey.settings.passive.daily_event_tasks')),
    _plain(ocr_texts.text('onekey.settings.passive.event_boss')),
    _plain(ocr_texts.text('onekey.settings.passive.normal_shop_detail')),
    _plain(ocr_texts.text('onekey.settings.passive.limited_shop_detail')),
    _plain(ocr_texts.text('onekey.settings.passive.arena')),
    _plain(ocr_texts.text('onekey.settings.passive.princess_arena')),
    _plain(ocr_texts.text('onekey.settings.passive.mana_purchase_count')),
    _plain(ocr_texts.text('onekey.settings.passive.clan_battle')),
    _plain(ocr_texts.text('onekey.settings.passive.memorial_boss_a')),
    _plain(ocr_texts.text('onekey.settings.passive.memorial_boss_b')),
}


def _home_resources(words, reco):
    from .schedule_house import one, text, words_from

    pattern, roi = r'\d+[/／]\d+', [320, 5, 90, 30]
    ap = one(words, pattern, roi)
    if ap is None:
        # Whole-screen OCR can pad the left edge by 2 px. Require the same
        # unique fraction inside the original field on the very same frame.
        edge = one(words, pattern, [318, 5, 92, 30])
        if edge is not None:
            crop = reco('OneKeyOCR', roi)
            match = one(words_from(crop), pattern, roi) if crop.hit else None
            if match is not None and text(match) == text(edge):
                ap = match
    jewels = one(words, r'[0-9,]+', [330, 65, 80, 30])
    if ap is None or jewels is None:
        raise ValueError('unreadable_home_resource')
    return dict(ap=int(re.split('[/／]', text(ap))[0]), jewels=int(text(jewels).replace(',', '')))


SETTINGS_NAVIGATION = frozenset({'enter', 'settings_open', 'settings_down', 'settings_close', 'close'})


class OneKeyPage(CustomRecognition):
    """Same-frame Maa OCR/ColorMatch; custom code associates rows and states only."""
    def __init__(self, game_day, *, allow_home_banner=False, attest_current_plan=False,
                 gui_start_intent=False, settings_only=False):
        super().__init__()
        self.game_day = game_day
        # Compatibility argument only; page/control guards do not classify ads.
        self.allow_home_banner = allow_home_banner
        self.settings_only = settings_only is True
        self.last = None
        self.expected = None
        self.allowed_action = None
        self.session_id = uuid4().hex
        self.capture_index = 0
        self.attest_current_plan = attest_current_plan is True
        self.gui_start_intent = gui_start_intent is True
        self.onekey_guard_used = False
        self.dungeon_finish_guard_used = False
        self.exploration_stage = None
        self.exploration_actions_used = set()
        self.readonly_unresolved = False
        self.recovery_result_actions = set()

    @staticmethod
    def signature(detail):
        return {k: detail.get(k) for k in ('state', 'rows', 'sections', 'bottom', 'quote', 'resources', 'settings', 'settings_top')}

    @staticmethod
    def dungeon_summary_advanced(expected, current):
        return (expected == OneKeyPage.signature({'state': 'dungeon_finish'})
                and current == OneKeyPage.signature({'state': 'sweep_result'}))

    @staticmethod
    def navigation_matches(expected, current):
        """Non-consuming schedule navigation tolerates OCR row omissions and 2px jitter."""
        if not expected or expected.get('state') != 'schedule' or current.get('state') != 'schedule':
            return False
        before, after = expected.get('rows'), current.get('rows')
        if not isinstance(before, dict) or not isinstance(after, dict):
            return False
        common = before.keys() & after.keys()
        if not common and (before or after):
            return False
        for rows in (before, after):
            for key, row in rows.items():
                if (key not in ROW_LABELS or not isinstance(row, dict)
                        or type(row.get('y')) is not int
                        or row.get('state') not in ('pending', 'complete')
                        or (key not in common and row.get('label') != ROW_LABELS[key])):
                    return False
            if len({row['y'] for row in rows.values()}) != len(rows):
                return False
        for key in common:
            row, other = before[key], after[key]
            if (abs(row['y'] - other['y']) > 2
                    or row | {'y': other['y']} != other):
                return False
        # Shared rows anchor the same viewport; crossing them is not OCR jitter.
        if (sorted(common, key=lambda key: before[key]['y'])
                != sorted(common, key=lambda key: after[key]['y'])):
            return False
        return expected | {'rows': after} == current
    def analyze(self, context, argv):
        import json
        kind = json.loads(argv.custom_recognition_param)
        permitted = self.allowed_action == kind
        if kind not in ('observe', 'skip_result_ready'):
            self.allowed_action = None  # Any failed/unknown guard consumes this dispatch.
        detail = dict(state='unknown', reason='unverified', evidence={})
        try:
            from .schedule_onekey import check_day, now_cn
            check_day(self.game_day)
            self.capture_index += 1
            detail.update(session_id=self.session_id, capture_index=self.capture_index,
                          captured_at=now_cn().isoformat(), acquisition='current_tasker_capture')
            path = native.RUNTIME / ('onekey-exec-' + uuid4().hex + '.png')
            if not native.write_png(path, argv.image):
                raise ValueError('cannot_save_frame')
            detail.update(screenshot=str(path), image_sha256=hashlib.sha256(path.read_bytes()).hexdigest())
            self.read(context, argv.image, detail)
        except Exception as exc:
            detail.update(state='unknown', reason=str(exc))
        self.last = detail
        if self.settings_only and kind != 'observe' and kind not in SETTINGS_NAVIGATION:
            return None
        if self.readonly_unresolved:
            if (detail.get('state') == 'schedule'
                    and detail.get('date') != [date.fromisoformat(self.game_day).month,
                                              date.fromisoformat(self.game_day).day]):
                detail.update(state='unknown', reason='unresolved_trusted_same_day_required')
            if kind not in ('observe', 'enter', 'up', 'down', 'close') and kind not in self.recovery_result_actions:
                return None
        if kind == 'observe':
            return self.AnalyzeResult([0, 0, 1280, 720], detail)
        if kind == 'skip_result_ready':
            if (self.allowed_action in ('mana_skip_finish', 'exp_skip_finish')
                    and self.exploration_stage == self.allowed_action.split('_')[0]
                    and detail['state'] == 'sweep_result'
                    and detail.get('evidence', {}).get('OneKeyGuard_sweep_result', {}).get('hit') is True):
                return self.AnalyzeResult([0, 0, 1280, 720], detail)
            return None
        required_state = {
            'enter': 'home', 'onekey': 'schedule', 'close': 'schedule',
            'up': 'schedule', 'down': 'schedule', 'settings_open': 'schedule',
            'settings_down': 'settings', 'settings_close': 'settings',
            'dungeon_confirm': 'dungeon_confirm', 'mana_confirm': 'mana_confirm',
            'exp_confirm': 'exp_confirm', 'dungeon_result': 'sweep_result',
            'dungeon_finish': 'dungeon_finish',
            'mana_result': 'sweep_result', 'exp_result': 'sweep_result',
            'mana_skip_finish': 'sweep_animation', 'exp_skip_finish': 'sweep_animation',
            'mana_max_exp_dismiss': 'max_exp', 'exp_max_exp_dismiss': 'max_exp',
            'like_result': 'like_result', 'item_result': 'item_result',
        }.get(kind)
        if kind == 'dungeon_finish':
            used = self.dungeon_finish_guard_used
            self.dungeon_finish_guard_used = True  # Unknown/failure cannot be rearmed.
            if used:
                return None
        if kind == 'onekey':
            used = self.onekey_guard_used
            self.onekey_guard_used = True  # Failure also consumes this session's one-key guard.
            if not (self.attest_current_plan or self.gui_start_intent) or used:
                if detail['state'] != 'unknown':
                    detail['reason'] = ONEKEY_SCOPE_BLOCKER if not (self.attest_current_plan or self.gui_start_intent) else 'duplicate_onekey_guard'
                return None
            if detail['state'] != 'schedule' or detail.get('bottom') is not True:
                return None
        current = self.signature(detail)
        summary_advanced = (kind == 'dungeon_finish'
                            and self.dungeon_summary_advanced(self.expected, current)
                            and detail.get('evidence', {}).get('OneKeyGuard_sweep_result', {}).get('hit') is True)
        if summary_advanced:
            required_state = 'sweep_result'
        matches = (self.navigation_matches(self.expected, current) if kind in ('up', 'down', 'close')
                   else self.expected == current or summary_advanced)
        if (not permitted or not matches
                or required_state is None or detail['state'] != required_state):
            return None
        if required_state in ('sweep_animation', 'max_exp'):
            if self.exploration_stage != kind.split('_')[0] or kind in self.exploration_actions_used:
                return None
            self.exploration_actions_used.add(kind)
            return self.AnalyzeResult(detail['skip_box' if required_state == 'sweep_animation' else 'confirm_box'], detail)
        if kind in ('mana_confirm', 'exp_confirm'):
            self.exploration_stage = kind.split('_')[0]
        elif kind in ('mana_result', 'exp_result'):
            self.exploration_stage = None
        return self.AnalyzeResult([0, 0, 1280, 720], detail)

    def read(self, context, image, detail):
        from .schedule_house import words_from, one, text  # Generic validators only.
        from .schedule_onekey import observed_date

        context = same_frame_context(context, image, request_debug_images=True)
        def reco(name, roi=None):
            r = context.run_recognition(name, image, {name: {'roi': roi}} if roi else None)
            if r is None:
                raise ValueError('missing_recognition:' + name)
            detail['evidence'][name + (str(roi) if roi else '')] = dict(hit=r.hit, raw=r.raw_detail)
            return r

        def require(name):
            if not reco(name).hit:
                raise ValueError('unverified:' + name)

        if reco('HomeDataConnection').hit:
            raise ValueError('page_connection_in_progress')
        if self.exploration_stage is not None:
            popup = reco('ExecMaxExpGuard')
            if popup.hit:
                detail.update(state='max_exp', reason=None, confirm_box=list(popup.box))
                return
            animation = reco('ExecSweepSkipGuard')
            if animation.hit:
                detail.update(state='sweep_animation', reason=None, skip_box=list(animation.box))
                return
        words = words_from(reco('OneKeyOCR'))
        detail['words'] = words
        def region_number(pattern, roi):
            word = one(words, pattern, roi)
            if not word:
                raise ValueError('unreadable_number_in:' + str(roi))
            return text(word).replace(',', '')
        titles = {text(w) for w in words if w['score'] >= .8}
        if one(words, ocr_texts.text('schedule_onekey.settings_title'), [530, 30, 230, 60]):
            self.read_settings(words, reco, require, detail)
            return
        # Its schedule target and resource crops are fixed to the default layout.
        home = (SCHEDULE_TAB in titles and GIFT_TAB in titles and reco('ObserveHome').hit
                and reco('HomeDefaultTextLayout').hit)
        # Same-frame home anchors and unobstructed controls, independent of ad copy.
        if home:
            # Home navigation has no blue dialog action in the central panel.
            # Check its pixels, not its caption: blank/renamed buttons also stop.
            if reco('OneKeyHomeDialogBlue').hit:
                raise ValueError('unexpected_home_dialog_control')
            # A standalone settings inspection never settles resources or authorizes a batch.
            resources = None if self.settings_only else _home_resources(words, reco)
            detail.update(state='home', reason=None, resources=resources)
            return
        for kind, title, roi in (
                ('dungeon_finish', ocr_texts.text('schedule_onekey.dungeon_finish_title'), [530, 5, 215, 40]),
                ('dungeon_confirm', ocr_texts.text('schedule_onekey.dungeon_skip_confirm_title'), [410, 165, 450, 65]),
                ('mana_confirm', ocr_texts.pattern('schedule_onekey.skip_confirm_title', {'category': MANA_CATEGORY}), [410, 165, 450, 65]),
                ('exp_confirm', ocr_texts.pattern('schedule_onekey.skip_confirm_title', {'category': EXP_CATEGORY}), [410, 165, 450, 65]),
                ('sweep_result', ocr_texts.text('common.sweep_result'), [500, 15, 290, 65]),
                ('like_result', ocr_texts.text('schedule_onekey.like_complete'), [480, 165, 320, 65]),
                ('item_result', ocr_texts.text('common.claim_rewards'), [490, 15, 320, 65])):
            if not one(words, title, roi):
                continue
            require('OneKeyGuard_' + kind)
            if kind in ('mana_confirm', 'exp_confirm'):
                # Only the actual skip-confirmation body supplies ticket facts.
                body = [text(w) for w in words if w['score'] >= .8
                        and 330 <= w['box'][0] < w['box'][0] + w['box'][2] <= 950
                        and 250 <= w['box'][1] < w['box'][1] + w['box'][3] <= 440]
                if any(TICKET_WORD in t for t in body) and any(ocr_texts.matches('onekey.risk.insufficient', t) for t in body):
                    raise ValueError('insufficient_sweep_tickets')
                def quote_number(roi):
                    # Tiny digits are unreliable in whole-screen detection. Read
                    # this exact field again on the same image, without relaxing
                    # uniqueness, numeric syntax or the .9 confidence requirement.
                    result = reco('OneKeyQuoteNumber', roi)
                    word = one(words_from(result), r'[0-9]+', roi)
                    if not result.hit or word is None:
                        raise ValueError('unreadable_quote_number_in:' + str(roi))
                    return int(text(word))
                detail['quote'] = {k: quote_number(roi) for k, roi in {
                    'times': [600, 337, 40, 30], 'remaining': [895, 337, 40, 30],
                    'tickets': [600, 373, 40, 30]}.items()}
                q = detail['quote']
                if q['times'] != 2 or q['remaining'] != 2 or q['tickets'] != 2:
                    raise ValueError('unseen_or_insufficient_two_times_two_tickets_quote')
            elif kind == 'like_result':
                before = int(region_number(r'\d+', [695, 354, 70, 38]))
                after = int(region_number(r'\d+', [872, 354, 70, 38]))
                if after - before != 10:
                    raise ValueError('like_ap_delta_not_ten')
                detail['quote'] = dict(ap_before=before, ap_after=after, ap_delta=10)
            detail.update(state=kind, reason=None)
            return
        require('ScheduleGuard')
        require('OneKeyLabel')
        require('OneKeyPanelBright')
        md = observed_date(words, reco, self.game_day,
            captured_at=detail.get('captured_at') if detail.get('acquisition') == 'current_tasker_capture' else None)
        sections = section_counts(words)
        rows = {}
        for key, label in ROW_LABELS.items():
            matches = [w for w in words if text(w) == label and 260 <= w['box'][0] < 500
                       and 150 <= w['box'][1] <= 563 and w['score'] >= .9]
            if len(matches) > 1:
                raise ValueError('duplicate_row:' + key)
            if not matches:
                continue
            body = matches[0]
            y = body['box'][1]
            if not one(words, HEADERS[key], [285, y-45, 155, 42]):
                continue  # Clipped header is not a row proof.
            if not reco('OneKeyRowBright', [700, y-25, 120, 10]).hit:
                raise ValueError('dimmed_row:' + key)
            strike = reco('OneKeyStrike', [480, y-3, 390, 23])
            stamp = reco('OneKeyStamp', [925, y-40, 90, 74])
            buttons = [w for w in words if text(w) == EXECUTE_LABEL and 915 <= w['box'][0] < 1015
                       and y-32 <= w['box'][1] <= y+8 and w['score'] >= .9]
            if strike.hit and stamp.hit and not buttons:
                box = strike.raw_detail['best']['box']
                if box[2] < 300 or box[3] > 20:
                    raise ValueError('invalid_completion_mark')
                state = 'complete'
            elif len(buttons) == 1 and not strike.hit and not stamp.hit:
                if not reco('OneKeyButtonBlue', [925, y-28, 85, 42]).hit:
                    raise ValueError('disabled_execute_button')
                state = 'pending'
            else:
                raise ValueError('row_state_conflict:' + key)
            rows[key] = dict(state=state, y=y, label=label)
        # Every complete visible Execute row must have an allowed identity.
        for w in words:
            if text(w) == EXECUTE_LABEL and 915 <= w['box'][0] < 1015 and 150 <= w['box'][1] <= 530:
                if not any(r['y']-32 <= w['box'][1] <= r['y']+8 for r in rows.values()):
                    raise ValueError('unrecognized_executable_row')
        detail.update(state='schedule', reason=None, rows=rows, date=md,
                      sections={k: {f: v[f] for f in ('completed', 'total')} for k, v in sections.items()},
                      bottom=reco('OneKeyBottom').hit)

    @staticmethod
    def read_settings(words, reco, require, detail):
        """Read radio groups only. No action ever targets a radio or reset button."""
        from .schedule_house import one, text
        require('OneKeySettingsTitle')
        require('OneKeySettingsClose')
        require('OneKeySettingsBright')

        def visible_header(word):
            x, y, _, height = word['box']
            # A full 720p title can have OCR padding above the list at y=96.
            # For an overlapping box require 22 visible pixels and at least 3/4 of the title.
            clipped = max(0, 96 - y)
            if clipped and (height - clipped < 22 or clipped * 4 > height):
                return False
            return 70 <= x <= 90 and y < 580 and word['score'] >= .9 and ocr_texts.matches('onekey.settings.heading_suffix', text(word))

        headers = sorted(filter(visible_header, words), key=lambda w: w['box'][1])
        selections = {}
        for header in headers:
            label = text(header)
            if label not in SETTINGS:
                if label not in SETTINGS_PASSIVE:
                    raise ValueError('unknown_settings_group:' + label)
                continue
            y = header['box'][1] + header['box'][3]
            end = min([w['box'][1] for w in headers if w['box'][1] > y] + [592])
            options, expected = SETTINGS[label]
            labels = [one(words, re.escape(option), [x+29, y, 145, max(0, end-y)])
                      for x, option in zip((714,1018) if len(options)==2 else (411,714,1018), options)]
            if any(w is None for w in labels):
                continue  # Clipped groups provide no proof; require coverage later.
            ys = [w['box'][1]+w['box'][3]//2 for w in labels]
            if max(ys)-min(ys) > 6 or min(ys)-y < 40:
                raise ValueError('settings_option_association_unknown:' + label)
            selected=[]
            for x, option, cy in zip((714,1018) if len(options)==2 else (411,714,1018), options, ys):
                if reco('OneKeyRadioBlue', [x-12,cy-12,24,24]).hit:
                    selected.append(option)
                elif not reco('OneKeyRadioWhite', [x-10,cy-10,20,20]).hit:
                    raise ValueError('settings_radio_unreadable:' + label)
            if selected != [expected]:
                raise ValueError('unsafe_setting:' + label + ':' + ','.join(selected))
            selections[label] = expected
        detail.update(state='settings', reason=None, settings=selections,
                      settings_top=bool(one(words, ocr_texts.text('onekey.settings.passive.daily_event_tasks'), [70,100,400,65])))
