"""Event-specific Maa identity and row reader, sharing confirmation/settlement."""
import json
import re
import time
import traceback
from contextlib import contextmanager
from maa.custom_recognition import CustomRecognition
from .frame_recognition import same_frame_context
from . import native, ocr_texts
from .preset_scan import Collector, checked_glyph
from .preset_confirmation import ConfirmationPage
from .preset_execution_native import NativePreset, completed
from .event import valid_event_identity, is_story_h_title, read_map_stage_word


_CATALOG = None


def _catalog():
    """Load the OCR catalog once per process; language follows the session."""
    global _CATALOG
    if _CATALOG is None:
        _CATALOG = ocr_texts.load_catalog()
    return _CATALOG


def _plain(pattern):
    """Extract the literal text from an anchored, metacharacter-free raw key."""
    if (not pattern.startswith('^') or not pattern.endswith('$')
            or re.search(r'[.^$*+?{}\[\]\\|()]', pattern[1:-1])):
        raise ocr_texts.OcrTextError('ocr_raw_literal_not_plain: ' + repr(pattern))
    return pattern[1:-1]


# Raw-reader words resolved from the catalog; public row/evidence values keep
# their exact zh-Hans text.
PERIOD_LABEL = _plain(ocr_texts.text('event.period.label', catalog=_catalog()))
CATEGORY_TITLE = _plain(ocr_texts.text('event.title', catalog=_catalog()))
DIFFICULTY_HARD = _plain(ocr_texts.text('common.hard', catalog=_catalog()))
ROW_EXHAUSTED_PATTERN = ocr_texts.text('event.row_exhausted', catalog=_catalog())
DRIVE_LABEL = _plain(ocr_texts.text('event.single_adventure_car', catalog=_catalog()))


def _story_identity(recognition):
    words = []
    def find(value):
        if isinstance(value, dict):
            if value.get('name') == 'StoryEventNavigationInitial':
                # Custom results repeat the same evidence under all and filtered.
                matches = (value.get('detail') or {}).get('filtered', [])
                if len(matches) != 1:
                    raise RuntimeError('Ambiguous story event navigation evidence')
                find(matches[0].get('detail'))
                return
            if value.get('name') == 'StoryEventPeriod':
                words.extend((value.get('detail') or {}).get('filtered', []))
            for child in value.values():
                find(child)
        elif isinstance(value, list):
            for child in value:
                find(child)
    find(recognition)
    if len(words) != 1 or not .9 <= words[0].get('score', 0) <= 1:
        raise RuntimeError('Story event period is not verified')
    period = re.sub(r'\s+', '', words[0]['text']).replace('～', '~')
    period = re.sub('^' + re.escape(PERIOD_LABEL) + '[:：]', PERIOD_LABEL + '：', period)
    identity = dict(layout='story_event_h', period=period)
    if not valid_event_identity(identity):
        raise RuntimeError('Story event period is invalid')
    return identity


def _hard_locked_map_name(navigation):
    lock_nodes = [node for node in navigation['nodes']
                  if node['name'] == 'EventHardLocked' and node['completed']]
    if len(lock_nodes) != 1:
        return None
    detail = lock_nodes[0].get('recognition')
    for name in ('EventNormalMapGuard', 'EventNormalMapName'):
        if not isinstance(detail, list):
            return None
        matches = [node for node in detail if isinstance(node, dict) and node.get('name') == name]
        if len(matches) != 1:
            return None
        detail = matches[0].get('detail')
    words = detail.get('filtered') if isinstance(detail, dict) else None
    if (not isinstance(words, list) or not words or not isinstance(words[0], dict)
            or any(word != words[0] for word in words[1:])):
        return None
    # Batch OCR may repeat the same result with identical text, confidence and box.
    text, score = words[0].get('text'), words[0].get('score')
    if isinstance(text, str) and type(score) in (float, int) and .9 <= score <= 1:
        name = re.sub(r'\s+', '', text)
        if len(name) >= 2:
            return name
    return None


class StoryEventNavigation(CustomRecognition):
    def __init__(self):
        super().__init__()
        self.identity = None
        self.attempts = 0
        self.last_attempt = 0
        self.changed = False

    def analyze(self, context, argv):
        try:
            kind = json.loads(argv.custom_recognition_param)
            if self.changed:
                return None
            if kind == 'map' and self.identity:
                guard = context.run_recognition('StoryEventMapGuard', argv.image)
                return self.AnalyzeResult(guard.box, guard.raw_detail) if guard and guard.hit else None
            if kind not in ('initial', 'retry'):
                return None
            if kind == 'initial' and self.attempts or kind == 'retry' and not self.attempts:
                return None
            if self.attempts >= 3 or self.attempts and time.monotonic() - self.last_attempt < 2:
                return None
            guard = context.run_recognition('StoryEventHomeGuard', argv.image)
            if not guard or not guard.hit:
                return None
            identity = _story_identity(guard.raw_detail)
            if self.identity is not None and identity != self.identity:
                self.changed = True
                return None
            self.identity = identity
            self.attempts += 1
            self.last_attempt = time.monotonic()
            return self.AnalyzeResult(guard.box, guard.raw_detail)
        except Exception:
            traceback.print_exc()
            return None


class EventPage(CustomRecognition):
    def __init__(self, event_identity=None, *, map_name=None):
        super().__init__()
        if event_identity is not None and not valid_event_identity(event_identity):
            raise ValueError('Invalid story event identity')
        self.event_identity = dict(event_identity) if event_identity is not None else None
        self.map_name = map_name

    def analyze(self, context, argv):
        try:
            return self.read(context, argv)
        except Exception:
            traceback.print_exc()
            return None

    def read(self, context, argv):
        kind = json.loads(argv.custom_recognition_param)
        if kind == 'preset_guard':
            return self.read_preset_guard(context, argv)
        evidence = {}

        context = same_frame_context(context, argv.image, request_debug_images=True)
        def reco(name, override=None):
            r = context.run_recognition(name, argv.image, override)
            evidence[name] = dict(hit=bool(r and r.hit), raw=r.raw_detail if r else None)
            return r if r and r.hit else None

        def hit(name):
            return reco(name) is not None

        if not hit('EventListGuard') or not hit('EventCheckedLabel'):
            return None
        story = valid_event_identity(self.event_identity)
        short_map = kind == 'short' and not story
        if short_map and not self.map_name:
            return None
        top = hit('EventBlueTop') and hit('EventGrayBottom')
        bottom = hit('EventGrayTop') and hit('EventBlueBottom')
        blue, gray = hit('EventRailBlue'), hit('EventRailGray')
        rail = blue and gray
        if kind == 'short':
            if top or bottom or blue or gray:
                return None
        elif not rail or not {'top': top, 'bottom': bottom, 'page': not top and not bottom}[kind]:
            return None
        raw = reco('EventRowsOCR')
        words = raw.raw_detail.get('filtered', []) if raw else []
        rows, partial = [], []
        row_rois = {}
        gaps = False
        for w in words:
            if not story:
                w = read_map_stage_word(w, self.map_name, reco, 'EventRowsOCR')
            title = re.sub(r'\s+', '', w['text']).replace('－', '-').replace('—', '-').replace('–', '-')
            x, y, width, height = w['box']
            accepted = is_story_h_title(title) if story else re.fullmatch(r'[^\d]+\d+-\d+', title)
            if not accepted or x > 530:
                continue
            if short_map and not re.fullmatch(re.escape(self.map_name) + r'\d+-\d+', title):
                return None
            if y <= 188 or y+64 > 501:
                partial.append(w)
                continue

            def value(name, pattern):
                if name not in row_rois:
                    row_rois[name] = list(context.get_node_data(name)['attach']['row_roi'])
                roi = list(row_rois[name])
                roi[1] += y
                r = reco(name, {name: {'roi': roi}})
                values = r.raw_detail.get('filtered', []) if r else []
                if len(values) != 1 or values[0].get('score', 0) < .9:
                    return None
                s = values[0]['text'].strip()
                return s if re.fullmatch(pattern, s) else None

            category = value('EventRowCategory', CATEGORY_TITLE)
            difficulty = value('EventRowDifficulty', DIFFICULTY_HARD)
            remaining = value('EventRowRemaining', r'\d+[/／]\d+')
            a, b = map(int, re.split('[/／]', remaining)) if remaining else (None, None)
            if (difficulty is None and (a, b) == (0, 3)
                    and value('EventRowExhausted', ROW_EXHAUSTED_PATTERN)):
                # Only short map lists have evidence of an offset between the title and badge.
                for offset in ((0, 1, 2) if short_map else (0,)):
                    if reco('EventExhaustedHard', {
                        'EventExhaustedHardText': {'roi': [281, y+41+offset, 40, 16]},
                        'EventExhaustedHardGray': {'roi': [550, y+45, 20, 10]},
                        'EventExhaustedHardDimBadge': {'roi': [239, y+43+offset, 32, 10]}}):
                        difficulty = DIFFICULTY_HARD
                        break
                    if evidence['EventExhaustedHard']['raw'] is None:
                        # A missing receipt is not a negative match at this offset.
                        return None
            check_evidence = {}
            checked = checked_glyph(context, argv.image, [1098, max(188, y-8), 80, 76],
                                    evidence=check_evidence)
            evidence['ScanCheckGlyph'] = dict(hit=check_evidence['hit'], raw=check_evidence['raw'])
            rows.append(dict(title=title, category=category, difficulty=difficulty, remaining=a, limit=b,
                             checked=checked, title_score=w['score'], ocr_box=w['box']))
            gaps |= not (category and difficulty and remaining and checked) or w['score'] < .9
        rows.sort(key=lambda r: r['ocr_box'][1])
        gaps |= not rows or any(b['ocr_box'][1]-a['ocr_box'][1] > 100 for a, b in zip(rows, rows[1:]))
        if short_map and any(b['ocr_box'][1]-a['ocr_box'][1] < 64 for a, b in zip(rows, rows[1:])):
            return None
        if kind in ('top', 'short'):
            gaps |= not rows or rows[0]['ocr_box'][1] > 217
        if kind == 'bottom':
            gaps |= any(w['box'][1]+64 > 501 for w in partial)
            # A bottom rail alone cannot excuse a missing last row.
            gaps |= not rows or rows[-1]['ocr_box'][1] < 420
        # Only a uniquely anchored, genuinely clipped bottom row may defer its
        # counter to the next page. It is never a complete row on this page.
        deferred = []
        clipped = [w for w in partial if kind != 'bottom' and rows
                   and w.get('score', 0) >= .9
                   and 65 <= w['box'][0] and w['box'][0]+w['box'][2] <= 530
                   and w['box'][1]+64 > 501 and w['box'][1]+w['box'][3] <= 501
                   and 64 <= w['box'][1]-rows[-1]['ocr_box'][1] <= 100]
        # Visible counters without a title remain gaps, except the clipped top row.
        counters = reco('EventCountersOCR')
        column = counters.raw_detail.get('filtered', []) if counters else []
        if short_map:
            # The two OCR passes must cover the same rows, regardless of detection order.
            if len(column) != len(rows) or len({r['title'] for r in rows}) != len(rows):
                return None
            for row, word in zip(rows, sorted(column, key=lambda w: w['box'][1])):
                pair = re.fullmatch(r'(\d+)[/／](\d+)', word['text'].strip())
                if (not pair or word.get('score', 0) < .9
                        or not 20 <= word['box'][1]-row['ocr_box'][1] <= 62
                        or tuple(map(int, pair.groups())) != (row['remaining'], row['limit'])):
                    return None
            counts = []
        else:
            counts = [w for w in column if re.fullmatch(r'\d+[/／]\d+', w['text'].strip())]
        for w in counts:
            if kind != 'short' and w['box'][1] <= 238:
                continue
            if any(20 <= w['box'][1]-r['ocr_box'][1] <= 62 for r in rows):
                continue
            anchors = [p for p in clipped if 20 <= w['box'][1]-p['box'][1] <= 62]
            if (len(anchors) != 1 or w.get('score', 0) < .9
                    or not (585 <= w['box'][0] and w['box'][0]+w['box'][2] <= 648
                            and w['box'][1]+w['box'][3] <= 503)
                    or sum(20 <= c['box'][1]-anchors[0]['box'][1] <= 62 for c in counts) != 1):
                gaps = True
                continue
            p = anchors[0]
            title = re.sub(r'\s+', '', p['text']).replace('－', '-').replace('—', '-').replace('–', '-')
            a, b = map(int, re.split('[/／]', w['text'].strip()))
            deferred.append(dict(title=title, remaining=a, limit=b, title_box=p['box'], counter=w))
        if kind == 'short':
            # No rail is only a candidate. The complete last row must be followed
            # by the actual continuous gray list surface, through the content end.
            if gaps or partial or deferred:
                return None
            tail = context.get_node_data('EventShortBlankTail')['attach']
            start = rows[-1]['ocr_box'][1] + tail['tail_offset']
            height = tail['tail_bottom'] - start
            if height < tail['min_tail_height']:
                return None
            roi = [tail['tail_x'], start, tail['tail_width'], height]
            if not reco('EventShortBlankTail', {'EventShortBlankTail': {
                    'roi': roi, 'count': roi[2] * roi[3]}}):
                return None
        detail = dict(kind=kind, rows=rows, partial=partial, deferred=deferred,
                      gaps=bool(gaps), evidence=evidence)
        if story:
            detail['event_identity'] = dict(self.event_identity)
        return self.AnalyzeResult([50, 188, 1185, 315], detail)


    def read_preset_guard(self, context, argv):
        """Locate all amount glyphs on this action frame; keep plain Maa OCR."""
        story = valid_event_identity(self.event_identity)
        if not story and not self.map_name:
            return None
        evidence = {}
        def reco(name):
            found = context.run_recognition(name, argv.image)
            evidence[name] = dict(hit=bool(found and found.hit), raw=found.raw_detail if found else None)
            return found if found and found.hit else None
        guard = reco('EventListGuard')
        if not guard or not reco('EventCheckedLabel'):
            return None
        if not story:
            # The detector misses a thin 1. Use the compact OCR crop only when
            # all numeral ink on the button fits inside it on this frame.
            footer = context.get_node_data('ExecCount')['attach']
            x, y, w, h = footer['normal_roi']
            glyph = reco('EventCountGlyph')
            boxes = [part['box'] for part in glyph.raw_detail['filtered']] if glyph else []
            compact = bool(boxes) and all(
                x < bx and y < by and bx + bw < x + w and by + bh < y + h
                for bx, by, bw, bh in boxes)
            count = dict(roi=footer['normal_roi'] if compact else footer['default_roi'],
                         only_rec=True if compact else footer['default_only_rec'])
            if not context.override_pipeline({'ExecCount': count}):
                return None
            return self.AnalyzeResult(guard.box, dict(evidence=evidence))
        # Read the full original numeric domain afresh, including every digit.
        # Do not reuse a narrowed ROI left by a prior frame or exact-value check.
        glyph = reco('StoryEventStaminaAfterGlyph')
        regions = glyph.raw_detail.get('filtered', []) if glyph else []
        full = context.get_node_data('StoryEventStaminaAfterGlyph')['recognition']['param']['roi']
        x, y, width, height = full
        boxes = [region.get('box') for region in regions]
        if (not boxes or any(not isinstance(box, list) or len(box) != 4
                or box[2] <= 0 or box[3] <= 0 or box[0] < x or box[1] < y
                or box[0]+box[2] > x+width or box[1]+box[3] > y+height for box in boxes)):
            return None
        left = max(x, min(box[0] for box in boxes)-3)
        top = max(y, min(box[1] for box in boxes)-3)
        right = min(x+width, max(box[0]+box[2] for box in boxes)+3)
        bottom = min(y+height, max(box[1]+box[3] for box in boxes)+3)
        roi = [left, top, right-left, bottom-top]
        # Preserve current expected (including the inherited opening guard's
        # exact quoted value), threshold and OCR output schema.
        if not context.override_pipeline({'ExecStaminaAfter': {'roi': roi, 'only_rec': True}}):
            return None
        amount = reco('ExecStaminaAfter')
        words = amount.raw_detail.get('filtered', []) if amount else []
        if len(words) != 1 or words[0].get('score', 0) < .9 or not re.fullmatch(r'\d{1,9}', words[0]['text'].strip()):
            return None
        return self.AnalyzeResult(guard.box, dict(event_identity=dict(self.event_identity),
            numeric_roi=roi, evidence=evidence))


class ClosedAdventurePage(CustomRecognition):
    """Accept only the observed ordinary adventure layout with no event entrance."""

    # Coordinates are in Maa's 1280x720 frame. Missing/replaced tiles fail closed.
    ANCHORS = (
        (_plain(ocr_texts.text('home.tab.adventure', catalog=_catalog())), 60, 0, 190, 80),
        (_plain(ocr_texts.text('home.tab.my_page', catalog=_catalog())), 40, 670, 180, 720),
        (_plain(ocr_texts.text('adventure.main_story', catalog=_catalog())), 670, 245, 840, 320),
        (_plain(ocr_texts.text('optional_sweep.special_first', catalog=_catalog())), 920, 190, 1050, 255),
        (_plain(ocr_texts.text('optional_sweep.special_second', catalog=_catalog())), 920, 225, 1050, 290),
        (_plain(ocr_texts.text('home.menu.memorial', catalog=_catalog())), 1080, 205, 1260, 285),
        (_plain(ocr_texts.text('home.menu.explore', catalog=_catalog())), 700, 390, 800, 470),
        (_plain(ocr_texts.text('adventure.deep_story', catalog=_catalog())), 910, 390, 1060, 470),
        (_plain(ocr_texts.text('clan_battle.lobby_title', catalog=_catalog())), 1100, 390, 1250, 470),
        (_plain(ocr_texts.text('home.menu.arena', catalog=_catalog())), 670, 535, 800, 620),
        (_plain(ocr_texts.text('abyss.princess_arena', catalog=_catalog())), 860, 535, 1020, 620),
        (_plain(ocr_texts.text('labyrinth.withdraw.map_title', catalog=_catalog())), 1060, 535, 1260, 620),
        (DRIVE_LABEL, 490, 545, 610, 625),
    )

    def analyze(self, context, argv):
        try:
            result = context.run_recognition('ScreenOCR', argv.image)
            words = (result.raw_detail or {}).get('all', []) if result and result.hit else []
            if not words:
                return None

            def anchored(label, left, top, right, bottom):
                return any(w.get('text') == label and w.get('score', 0) >= .9
                           and left <= w['box'][0] and top <= w['box'][1]
                           and w['box'][0] + w['box'][2] <= right
                           and w['box'][1] + w['box'][3] <= bottom for w in words)

            if (not all(anchored(*anchor) for anchor in self.ANCHORS)
                    or any(re.search(ocr_texts.pattern('event.risk.adventure_cues', catalog=_catalog()),
                                     w.get('text', '')) for w in words)):
                return None
            return self.AnalyzeResult([45, 675, 120, 42],
                                      dict(layout='ordinary_adventure', anchors=len(self.ANCHORS),
                                           entry=DRIVE_LABEL, event_cue_found=False))
        except Exception:
            traceback.print_exc()
            return None




class EventCollector(Collector):
    """Keep partial-row obligations local to the event reader."""
    def run(self, context, argv):
        page = argv.reco_detail.raw_detail['best']['detail']
        if isinstance(page, str):
            page = json.loads(page)
        for pending in self.pages[-1].get('deferred', []) if self.pages else []:
            matches = [r for r in page['rows'] if r['title'] == pending['title']]
            if (len(matches) != 1
                    or matches[0]['ocr_box'][1] >= pending['title_box'][1]
                    or (matches[0]['remaining'], matches[0]['limit']) != (pending['remaining'], pending['limit'])):
                self.pages.append(page)
                self.complete = False
                self.reason = 'deferred_row_missing_or_conflicting'
                return False
        return super().run(context, argv)


class NativeEvent(NativePreset):
    def __init__(self, tasker, *, start, target=None):
        super().__init__(tasker)
        if start not in ('home', 'event'):
            raise ValueError('Event start must be home or event')
        self.start = start
        if target is not None and (start != 'home' or target not in ('current', 'revival')):
            raise ValueError('Explicit event target requires entry from home')
        self.target = target
        self.entered = False
        self._navigation_attempted = False
        self.map_name = None
        self.original_view = None
        self.closed_adventure_verified = False
        self.hard_locked_map = None
        self.closed_home_notice = None
        self.event_identity = None
        self._event_identity_lost = False
        self._preset_guard_active = False

    @contextmanager
    def _confirmation_scope(self):
        """Keep event confirmation nodes local to one synchronous port operation."""
        resource = self.tasker.resource
        names = ('ExecPresetGuard', 'ExecCancelled', 'ExecRowCategory',
                 'ExecOpenSweep', 'ExecReturnedPreset', 'ExecCount')
        story = valid_event_identity(self.event_identity) and not self._event_identity_lost
        if story:
            names += ('ExecStaminaAfter',)
        saved = {name: resource.get_node_data(name) for name in names}
        if any(not isinstance(value, dict) for value in saved.values()):
            raise RuntimeError('Cannot snapshot event confirmation scope')
        footer = saved['ExecCount']['attach']
        overrides = {
            # A previous normal preset uses a narrower numeric crop. Event
            # binds its declared default for this scope, then restores the
            # complete prior node even for nested scopes and failures.
            'ExecCount': {'roi': footer['default_roi'],
                          'only_rec': footer['default_only_rec']},
            'ExecPresetGuard': {'all_of': ['EventListGuard', 'EventCheckedLabel']},
            'ExecCancelled': {'all_of': ['EventListGuard', 'EventCheckedLabel']},
            'ExecRowCategory': {'expected': ocr_texts.text('event.title', catalog=_catalog())},
            'ExecOpenSweep': {'all_of': ['EventSweepButton', 'ExecPresetGuard', 'ExecOpenCount',
                                        'ExecOpenStaminaBefore', 'ExecOpenStaminaAfter']},
        }
        owns_guard = False
        bind_guard = story or bool(self.map_name and not self._event_identity_lost)
        if bind_guard:
            overrides['ExecPresetGuard'] = dict(recognition='Custom',
                custom_recognition='EventPage', custom_recognition_param='preset_guard')
        with native.callback_scope(self.tasker, resource=resource) as callbacks:
            # A nested confirmation borrows its outer binding.
            if bind_guard and not self._preset_guard_active:
                page = EventPage(self.event_identity, map_name=self.map_name)
                callbacks.register_custom_recognition('EventPage', page)
                owns_guard = self._preset_guard_active = True
            try:
                if not resource.override_pipeline(overrides):
                    raise RuntimeError('Cannot bind event confirmation scope')
                yield
            finally:
                if owns_guard:
                    self._preset_guard_active = False
                # A blocked borrowed Context cannot safely continue after a failed restore.
                try:
                    restored = resource.override_pipeline(saved)
                except BaseException as exc:
                    raise RuntimeError('Cannot restore event confirmation scope; root must stop') from exc
                if not restored:
                    raise RuntimeError('Cannot restore event confirmation scope; root must stop')

    def confirmation_page(self, *, stable_short=False):
        return ConfirmationPage(stable_short=stable_short, event=True, event_identity=self.event_identity, map_name=self.map_name)

    def return_guard(self, quote):
        return ['EventListGuard', 'EventCheckedLabel']

    def _bind_story_identity(self, navigation):
        nodes = [n for n in navigation['nodes']
                 if n['name'] == 'StoryEventOpenQuests' and n['completed']]
        if not nodes:
            return False
        if len(nodes) != 1:
            raise RuntimeError('Ambiguous story event home evidence')
        identity = _story_identity(nodes[0].get('recognition'))
        if self.event_identity is not None and self.event_identity != identity:
            self._event_identity_lost = True
            raise RuntimeError('Story event period changed; root must stop')
        self.event_identity = identity
        return True

    def _identity_matches(self, reading, quote=None):
        if self._event_identity_lost or reading.get('event_identity') != self.event_identity:
            return False
        if quote is not None and quote.get('event_identity') != self.event_identity:
            return False
        if self.event_identity is not None:
            return valid_event_identity(self.event_identity)
        return not any(is_story_h_title(row.get('title')) for row in reading.get('rows', []))

    def read(self):
        if self._event_identity_lost:
            return dict(native_ok=False, event_verified=False, list_complete=False,
                        rows=[], incomplete_reason='event_identity_changed', daily_complete=False)
        if not self.entered:
            if self._navigation_attempted:
                return dict(native_ok=False, event_verified=False, list_complete=False,
                            rows=[], incomplete_reason='event_entry_already_attempted_no_retry',
                            navigation=getattr(self, 'navigation', None), daily_complete=False)
            self._navigation_attempted = True
            from .activity_navigation import absent_entry, prepare_home
            if self.start == 'home':
                self.preparation = prepare_home(self.tasker)
                if not completed(self.preparation, 'ObserveHome'):
                    return dict(native_ok=False, rows=[], incomplete_reason='activity_start_unknown')
            with absent_entry(self.tasker, 'event', self.target) as absence:
                navigation = native.run(self.tasker, 'EventFromHome' if self.start == 'home' else 'EventFromEvent',
                    reset_hits=('EventAdventure', 'EventEnter', 'EventLoginRewardClose',
                                'EventOpenQuests', 'EventOpenList', 'EventSwitchHard',
                                'StoryEventOpenQuests', 'StoryEventRetryOpenQuests', 'StoryEventOpenList'))
            self.navigation = navigation
            if completed(navigation, 'EventUnavailable'):
                self.closed_adventure_verified = True
                return dict(native_ok=True, event_verified=False, list_complete=False, rows=[],
                            availability='closed', closed_verified=True, navigation=navigation,
                            daily_complete=False)
            if (completed(navigation, 'EventHardLocked')
                    and (self.start == 'event' or completed(navigation, 'EventEnter'))
                    and not completed(navigation, 'StoryEventOpenQuests')):
                # From home, EventEnter already matched the requested tile on its action frame.
                # A direct CLI start has no explicit target and identifies the current legacy map.
                self.hard_locked_map = _hard_locked_map_name(navigation)
                if self.hard_locked_map:
                    return dict(native_ok=True, event_verified=False, list_complete=False, rows=[],
                                availability='hard_locked', hard_locked_verified=True,
                                hard_locked_map=self.hard_locked_map,
                                navigation=navigation, daily_complete=False)
            if not completed(navigation, 'EventListReady'):
                result = dict(native_ok=False, event_verified=False, list_complete=False, rows=[],
                              incomplete_reason='entry_unknown_or_not_supported', navigation=navigation,
                              daily_complete=False)
                if (self.target is not None and absence is not None and absence.checks
                        and not any(n['name'] == 'EventEnter' for n in navigation.get('nodes', []))):
                    from . import player_log
                    result['entry_check'] = dict(checks=absence.checks, best_streak=absence.best_streak,
                                                 required=absence.absence.required)
                    player_log.text(f'活动入口核对了 {absence.checks} 次，最多连续 {absence.best_streak} 次'
                                    '读到未开放的画面。入口仍未确认，已停止，请保留冒险页截图。')
                return result
            if not self._bind_story_identity(navigation):
                # A late login reward can interrupt the first map reading.
                node = next((n for n in reversed(navigation['nodes'])
                             if n['name'] == 'EventMapName' and n['completed']), None)
                words = (node.get('recognition') or {}).get('filtered', []) if node else []
                if len(words) != 1 or words[0].get('score', 0) < .9:
                    return dict(native_ok=False, rows=[], event_verified=False, list_complete=False,
                                incomplete_reason='event_map_identity_unknown', navigation=navigation)
                self.map_name = re.sub(r'\s+', '', words[0]['text'])
            self.entered = True
        result = self.read_list()
        result['navigation'] = self.navigation
        matches = (all(is_story_h_title(r['title']) for r in result['rows'])
                   if valid_event_identity(self.event_identity) else
                   all(re.fullmatch(re.escape(self.map_name)+r'\d+-\d+', r['title']) for r in result['rows']))
        if not (result['rows'] or result.get('empty_selection_verified')) or not matches:
            result.update(event_verified=False, list_complete=False,
                          incomplete_reason=result['incomplete_reason'] or 'event_map_title_mismatch')
        result['reading_receipt'] = str(native.save_receipt(result, 'event-reading'))
        return result

    def read_list(self):
        if self._event_identity_lost:
            return dict(native_ok=False, event_verified=False, list_complete=False, rows=[], pages=[],
                        incomplete_reason='event_identity_changed', daily_complete=False)
        collector = EventCollector()
        with native.callback_scope(self.tasker) as callbacks:
            callbacks.register_custom_recognition('EventPage', EventPage(self.event_identity, map_name=self.map_name))
            callbacks.register_custom_action('CollectEvent', collector)
            receipt = native.run(self.tasker, 'EventScanStart')
        if self.original_view is None:
            self.original_view = ('all' if any(n['name'] == 'EventToggle' and n['completed']
                                             for n in receipt['nodes']) else 'checked')
        empty = completed(receipt, 'EventCheckedEmpty') and not collector.pages
        complete = receipt['native_ok'] and (collector.complete or empty)
        result = dict(receipt, event_verified=bool(collector.pages) or empty, view='checked' if complete else 'unknown',
                      list_complete=complete, rows=collector.rows, pages=collector.pages,
                      empty_selection_verified=empty,
                      incomplete_reason=None if complete else collector.reason,
                      source='native event list reading', daily_complete=False)
        if valid_event_identity(self.event_identity):
            result['event_identity'] = dict(self.event_identity)
        return result

    def quote(self, reading):
        if not self._identity_matches(reading):
            return dict(verified=False, identity_verified=False, incomplete_reason='event_identity_mismatch')
        identity = {'scope': 'event-hard'}
        if self.event_identity is not None:
            identity['event_identity'] = dict(self.event_identity)
        with self._confirmation_scope():
            return self.read_quote(reading, identity)

    def read_confirmation(self):
        if self._event_identity_lost:
            return dict(native_ok=False, list_complete=False, rows=[], pages=[],
                        incomplete_reason='event_identity_changed')
        with self._confirmation_scope():
            result = super().read_confirmation()
        if self.event_identity is not None:
            if (not valid_event_identity(self.event_identity) or not result['pages']
                    or any(page.get('event_identity') != self.event_identity for page in result['pages'])):
                result.update(native_ok=False, list_complete=False, incomplete_reason='event_identity_mismatch')
            else:
                result['event_identity'] = dict(self.event_identity)
        return result

    def confirm(self, reading, quote):
        if not self._identity_matches(reading, quote):
            return dict(verified=False, incomplete_reason='event_identity_mismatch')
        with self._confirmation_scope():
            return super().confirm(reading, quote)

    def cancel_confirmation(self):
        with self._confirmation_scope():
            return super().cancel_confirmation()

    def submit(self, quote):
        snapshot = getattr(self, '_confirmed', None)
        if (self._event_identity_lost or quote.get('event_identity') != self.event_identity
                or snapshot is not None and not self._identity_matches(snapshot[0], quote)):
            self._confirmed = None
            raise native.NativeInputNotSent(dict(input_execution='not_sent',
                reason='event_identity_mismatch', dispatch_attempted=False))
        with self._confirmation_scope():
            return super().submit(quote)

    def recover_result(self, record):
        self.event_identity = record['before'].get('event_identity')
        try:
            with self._confirmation_scope():
                result = super().recover_result(record)
                if result['recovery_verified']:
                    result['recovery_verified'] = (completed(result['result_evidence'], 'ObserveHome')
                                                   or self.home())
                    if result['recovery_verified']:
                        self.start = 'home'
                        self.entered = self._navigation_attempted = False
                        self.map_name = self.original_view = None
                        self.closed_adventure_verified = False
                        self.hard_locked_map = None
                return result
        finally:
            self.event_identity = None  # next read must independently bind the current event

    def home(self):
        if self._event_identity_lost:
            return False
        if self.closed_adventure_verified:
            from .activity_navigation import return_home
            self.home_receipt = return_home(self.tasker)
            return completed(self.home_receipt, 'ObserveHome')
        if self.hard_locked_map:
            return self._locked_map_home()
        if self.original_view == 'all':
            if not completed(native.run(self.tasker, 'EventRestoreView',
                                        reset_hits=('EventRestoreToggle',)), 'EventAllReady'):
                return False
        return completed(native.run(self.tasker, 'EventReturnHome',
                                    reset_hits=('EventListCancel', 'EventMapHome')), 'ObserveHome')

    def _locked_map_home(self):
        resource = self.tasker.resource
        name = 'EventNormalMapName'
        saved = resource.get_node_data(name)
        if not isinstance(saved, dict):
            raise RuntimeError('Cannot snapshot locked event map recognition')
        expected = r'^\s*' + r'\s*'.join(re.escape(char) for char in self.hard_locked_map) + r'\s*$'
        try:
            if not resource.override_pipeline({name: {'expected': expected}}):
                raise RuntimeError('Cannot bind locked event map recognition')
            self.home_receipt = native.run(self.tasker, 'EventHardLockedReturn',
                                           reset_hits=('EventHardLockedHome',))
            return completed(self.home_receipt, 'ObserveHome')
        finally:
            if not resource.override_pipeline({name: saved}):
                raise RuntimeError('Cannot restore locked event map recognition; root must stop')

    def _closed_adventure(self, entry):
        with native.callback_scope(self.tasker) as callbacks:
            callbacks.register_custom_recognition('ClosedAdventurePage', ClosedAdventurePage())
            return native.run(self.tasker, entry)
