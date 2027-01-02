"""Read only section counts. Navigation is confined to schedule.json."""
import hashlib
import json
import math
import re
from uuid import uuid4

from maa.context import Context
from maa.custom_action import CustomAction
from maa.custom_recognition import CustomRecognition
from .frame_recognition import same_frame_context
from maa.define import AlgorithmEnum

from . import native, ocr_texts
from .native import run


def _plain(pattern):
    """Extract the literal text from an anchored, metacharacter-free raw key."""
    if (not pattern.startswith('^') or not pattern.endswith('$')
            or re.search(r'[.^$*+?{}\[\]\\|()]', pattern[1:-1])):
        raise ocr_texts.OcrTextError('ocr_raw_literal_not_plain: ' + repr(pattern))
    return pattern[1:-1]


# Plain texts stay exported for receipts/tests; they now come from the catalog.
LABELS = {'notifications': _plain(ocr_texts.text('schedule.section.notifications')),
          'delegated': _plain(ocr_texts.text('schedule.section.delegated'))}


def section_counts(words):
    """Associate a count only with a visible, same-line section heading."""
    if not words:
        raise ValueError('unreadable_schedule_list')
    found = {}
    for key, title in LABELS.items():
        headings = [w for w in words if re.sub(r'\s+', '', w['text']) == title
                    and 450 <= w['box'][0] <= 720 and w.get('score', 0) >= .8]
        if len(headings) > 1:
            raise ValueError('ambiguous_section')
        if not headings:
            continue
        h = headings[0]
        counts = [w for w in words if 960 <= w['box'][0] <= 1025
                  and abs((w['box'][1] + w['box'][3]/2) - (h['box'][1] + h['box'][3]/2)) <= 14]
        match = re.fullmatch(r'\s*(\d+)\s*[/／]\s*(\d+)\s*', counts[0]['text']) if len(counts) == 1 else None
        if not match or counts[0].get('score', 0) < .8:
            raise ValueError('unreadable_section_count')
        done, total = map(int, match.groups())
        if total <= 0 or done > total:
            raise ValueError('invalid_section_count')
        found[key] = {'completed': done, 'total': total, 'count_shows_complete': done == total,
                      'heading': h, 'count': counts[0]}
    # A detached count must never be assigned using the previous frame's heading.
    for w in words:
        if 960 <= w['box'][0] <= 1025 and re.fullmatch(r'\s*\d+\s*[/／]\s*\d+\s*', w['text']):
            if not any(w == item['count'] for item in found.values()):
                raise ValueError('count_without_section')
    return found


def _guard_image(node, image):
    """Trim only unused right/bottom pixels. Keep every OCR box in screen coordinates."""
    match node:
        case {'recognition': {'type': 'And', 'param': {'all_of': [first, second]}}}:
            pass
        case _:
            return image
    right = bottom = 0
    for item in (first, second):
        match item:
            case {'recognition': {'type': 'OCR', 'param': {
                    'roi': [int(x), int(y), int(w), int(h)],
                    'roi_offset': [0, 0, 0, 0], 'color_filter': ''}}} if x >= 0 and y >= 0 and w > 0 and h > 0:
                right, bottom = max(right, x + w), max(bottom, y + h)
            case _:
                return image
    if bottom >= image.shape[0] or right >= image.shape[1]:
        return image
    return image[:bottom, :right].copy()


def _schedule_guard(context, image):
    # Maa encodes every nested debug image. Inspect and confirm each fresh
    # frame separately. Saved evidence and the main list OCR need all pixels.
    if type(context) is Context:
        image = _guard_image(context.get_node_data('ScheduleGuard'), image)
    reader = same_frame_context(context, image, request_debug_images=True)
    return reader.run_recognition('ScheduleGuard', image)


class SchedulePage(CustomRecognition):
    error = None

    @staticmethod
    def day_change_text(context, image, node, roi, pattern):
        result = context.run_recognition(node, image)
        if result is None or result.algorithm != AlgorithmEnum.OCR or result.hit is not True:
            return False
        detail = result.raw_detail
        if not isinstance(detail, dict) or not isinstance(detail.get('all'), list) or len(detail['all']) != 1:
            return False
        word = detail['all'][0]
        return (isinstance(word, dict) and word.get('box') == roi
                and isinstance(word.get('text'), str)
                and type(word.get('score')) in (int, float)
                and math.isfinite(word['score']) and word['score'] >= .8
                and re.fullmatch(pattern, re.sub(r'\s+', '', word['text'])) is not None)

    def day_change_detected(self, context, image):
        # Both fixed popup labels must be read from the failed guard's frame.
        return (self.day_change_text(context, image, 'ScheduleDayChangeTitle',
                                     [540, 170, 180, 65], ocr_texts.text('schedule.day_change_title'))
                and self.day_change_text(context, image, 'ScheduleDayChangeBody',
                                         [530, 335, 190, 60], ocr_texts.text('schedule.day_change_body')))

    def analyze(self, context, argv):
        try:
            return self.read(context, argv)
        except Exception as exc:
            # Do not let exceptions cross the SDK's ctypes callback boundary.
            self.error = f'schedule_evidence_failed: {exc}'
            return None

    def read(self, context, argv):
        # The SDK only tries this terminal alternative after ScheduleRead
        # misses. Keep both labels on this frame, with no navigation action.
        if argv.node_name == 'ScheduleDayChanged':
            context = same_frame_context(context, argv.image, request_debug_images=True)
            if not self.day_change_detected(context, argv.image):
                return None
            self.error = 'game_day_changed_requires_relogin'
            return self.AnalyzeResult([540, 170, 180, 65], {'reason': self.error})
        guard = _schedule_guard(context, argv.image)
        if not guard or not guard.hit:
            return None
        context = same_frame_context(context, argv.image, request_debug_images=True)
        ocr = context.run_recognition('ScheduleOCR', argv.image)
        words = ocr.raw_detail.get('all', []) if ocr else []
        from .native import RUNTIME
        path = RUNTIME / ('schedule-frame-' + uuid4().hex + '.png')
        if not native.write_png(path, argv.image):
            raise RuntimeError('Cannot save schedule source image')
        error = None
        try:
            counts = section_counts(words)
        except ValueError as exc:
            counts, error = {}, str(exc)
        detail = {'sections': counts, 'error': error, 'words': words, 'screenshot': str(path),
                  'image_sha256': hashlib.sha256(path.read_bytes()).hexdigest(),
                  'guard': guard.raw_detail}
        return self.AnalyzeResult([250, 118, 790, 478], detail)


def _prefer_decision(context, decision):
    """Move only the expected branch first. It must still recheck the new frame."""
    targets = {'up': 'ScheduleUp', 'down': 'ScheduleDown', 'done': 'ScheduleDone'}
    target = targets.get(decision)
    if not target:
        return
    node = context.get_node_data('ScheduleRead')
    rows = node.get('next') if isinstance(node, dict) else None
    if not isinstance(rows, list) or len(rows) != 4:
        return
    names = [row['name'] for row in rows if isinstance(row, dict) and isinstance(row.get('name'), str)]
    if (len(names) != 4 or names[0] == target or names[-1] != 'ScheduleUnknown'
            or set(names[:-1]) != set(targets.values())
            or rows != [{'name': name, 'anchor': False, 'jump_back': False} for name in names]):
        return
    # A refused reorder leaves the ordinary decision list in place.
    names.remove(target)
    context.override_next('ScheduleRead', [target, *names])


class Collector(CustomAction):
    def __init__(self):
        super().__init__()
        self.pages = []
        self.sections = {}
        self.decision = 'unknown'
        self.reason = 'page_unverified'
        self.previous_words = None
        self.previous_direction = None

    def run(self, context, argv):
        self.decision = 'unknown'
        try:
            ok = self.collect(argv)
            if ok and type(context) is Context and argv.node_name == 'ScheduleRead':
                _prefer_decision(context, self.decision)
            return ok
        except Exception as exc:
            self.decision = 'unknown'
            self.reason = f'schedule_collection_failed: {exc}'
            return True

    def collect(self, argv):
        page = argv.reco_detail.raw_detail['best']['detail']
        if isinstance(page, str):
            page = json.loads(page)
        self.pages.append(page)
        self.decision = 'unknown'
        self.reason = page['error']
        if self.reason:
            return True
        for key, value in page['sections'].items():
            old = self.sections.get(key)
            if old and (old['completed'], old['total']) != (value['completed'], value['total']):
                self.reason = 'conflicting_section_count'
                return True
            self.sections[key] = value | {'screenshot': page['screenshot']}
        if len(self.sections) == 2:
            self.decision, self.reason = 'done', None
            return True
        direction = 'down' if 'notifications' in self.sections else 'up'
        signature = [(w['text'], w['box']) for w in page['words']]
        if self.previous_words == signature and self.previous_direction == direction:
            self.reason = 'no_progress'
            return True
        self.previous_words, self.previous_direction = signature, direction
        self.decision, self.reason = direction, 'section_unseen_or_scroll_limit'
        return True


class Decision(CustomRecognition):
    def __init__(self, collector):
        super().__init__()
        self.collector = collector

    def analyze(self, context, argv):
        try:
            if self.collector.decision != json.loads(argv.custom_recognition_param):
                return None
            guard = _schedule_guard(context, argv.image)
            if not guard or not guard.hit:
                return None
            return self.AnalyzeResult([250, 118, 790, 478], {'decision': self.collector.decision})
        except Exception as exc:
            self.collector.decision = 'unknown'
            self.collector.reason = f'schedule_guard_failed: {exc}'
            return None


def release_readers(readers, report):
    """A completed click with an unreliable SDK cleanup cannot authorize more work."""
    try:
        readers.close()
    except RuntimeError:
        report.update(outcome='unknown', reason='reader_release_failed')


def inspect_schedule(tasker, *, start, source='offline replay'):
    if start not in ('home', 'schedule'):
        raise ValueError('start must be home or schedule')
    collector = Collector()
    page, decision = SchedulePage(), Decision(collector)
    with native.callback_scope(tasker) as callbacks:
        callbacks.register_custom_recognition('SchedulePage', page)
        callbacks.register_custom_recognition('ScheduleDecision', decision)
        callbacks.register_custom_action('CollectSchedule', collector)
        result = run(tasker, 'InspectScheduleHome' if start == 'home' else 'InspectScheduleOpen')
    names = [n['name'] for n in result['nodes'] if n['completed']]
    if (result.get('native_evidence') or {}).get('stop_action') == 'HomeDisconnect6002Stop':
        page.error = 'game_disconnected_6002'
    complete = result['native_ok'] and 'ScheduleDone' in names and collector.decision == 'done' and not page.error
    def section(key):
        value = collector.sections.get(key)
        return {'status': 'observed' if complete and value else 'unknown',
                'completed': value['completed'] if value else None,
                'total': value['total'] if value else None,
                'count_shows_complete': value['count_shows_complete'] if complete and value else None,
                'evidence': value}
    result.update(source=source, start=start, pages=collector.pages,
                  notifications=section('notifications'), delegated=section('delegated'),
                  inspection_complete=complete, navigation_complete=bool(collector.pages),
                  incomplete_reason=None if complete else (page.error or collector.reason or 'native_stop_or_page_unverified'),
                  daily_complete=False, scope='section counts only; no task inventory or execution',
                  action_limits={'home_clicks': 1, 'up_swipes': 8, 'down_swipes': 8},
                  schedule_executed=False)
    return result
