"""Verify a complete held-relic list from one CN status-window visit.

The independent total is the map's book badge, never the chest counter in
the dialog. Overlap is measured from pixels, not inferred from the swipe.
"""
import cv2
import numpy as np

from .. import ocr_texts
from .batch import BatchStopped
from .config import valid_guild_id
from .relic_recognition import load_catalog
from .inventory_view import status_tab_selected


# Known layout in 1920x1080 coordinates. Maa supplies a 720p frame.
_COLS = (118, 694, 1270)
_PITCH = 378
_FIRST, _LAST = 296, 566  # title underline on the first and last page
_TOP, _BOTTOM = 239, 849  # scroll thumb endpoints
_HASTE = ocr_texts.text('labyrinth.mark.haste')
_WEAKEN = ocr_texts.text('labyrinth.mark.weaken')
_CRIT = ocr_texts.text('labyrinth.mark.crit')
_ENHANCE = ocr_texts.text('labyrinth.mark.enhance')
_GUARD = ocr_texts.text('labyrinth.mark.guard')
_MARKS = (None, _HASTE, _WEAKEN, _CRIT, _ENHANCE, _GUARD)
_HUES = {_HASTE: 94, _WEAKEN: 141, _CRIT: 24, _ENHANCE: 8, _GUARD: 55}
MAX_PAGES = 16


class IncompleteRelics(ValueError):
    """This scan cannot safely replace missing item identities."""


def _require(ok):
    if not ok:
        raise IncompleteRelics('incomplete_relic_inventory')


def _runs(mask):
    edges = np.flatnonzero(np.diff(np.r_[0, mask.astype(np.int8), 0]))
    return [(int(a), int(b)) for a, b in zip(edges[::2], edges[1::2])]


def _normalize(frame):
    _require(type(frame) is np.ndarray and frame.dtype == np.uint8
             and frame.shape == (720, 1280, 3) and status_tab_selected(frame, 'relics'))
    return cv2.resize(frame, (1920, 1080), interpolation=cv2.INTER_CUBIC)


def _thumb(image):
    b, _, r = cv2.split(image[220:870, 1824:1830].astype(np.int16))
    spans = _runs(((b - r > 65) & (b > 205) & (r < 170)).mean(axis=1) > .84)
    if not spans:
        return None
    _require(len(spans) == 1)
    start, end = (n + 220 for n in spans[0])
    _require(230 <= start < end <= 858 and end - start > 24)
    return start, end


def _overlap(previous, current):
    # A 482px swipe on MuMu leaves only 154px of the 636px body in common.
    for height in (172, 128):
        scores = cv2.matchTemplate(previous, current[:height], cv2.TM_CCOEFF_NORMED).ravel()
        dy = int(scores.argmax())
        best = float(scores[dy])
        scores[max(0, dy - 7):dy + 8] = -1
        if height == 128 and dy <= len(previous) - 172:
            break
        if dy < 8 or best < .935 or best - float(scores.max()) < .08:
            continue
        before, after = previous[dy:], current[:len(previous) - dy]
        if (cv2.absdiff(before, after).mean() <= 7
                and cv2.matchTemplate(before, after, cv2.TM_CCOEFF_NORMED)[0, 0] >= .96):
            return dy
    raise IncompleteRelics('incomplete_relic_inventory')


def _titles(image, x):
    b, g, r = cv2.split(image[220:868, x + 37:x + 447].astype(np.int16))
    blue = (b - r > 70) & (b > 190) & (r > 72) & (r < 175) & (g > 115)
    for start, stop in _runs(blue.mean(axis=1) > .93):
        line = start + 220
        if 2 <= stop - start <= 7 and line - 58 >= 219 and line + 182 <= 862:
            yield line


def _agrees(fact, master):
    src = master.get(fact.id)
    if not src:
        return False
    mark = src.get('relic_mark_id')
    return (src.get('relic_id') == fact.id and src.get('name') == fact.name
            and src.get('rarity') == fact.rarity and 1 <= fact.rarity <= 3
            and src.get('relic_mark_count') == fact.bonus
            and type(mark) is int and 0 <= mark < len(_MARKS) and _MARKS[mark] == fact.mark)


def can_scan_guild(models, guild_id):
    """Check icon coverage for the guaranteed type-26 departure reward.

    Never infer ownership here. A complete acquisition ledger can bypass
    this reader even when the installed icon pack predates the guild.
    """
    if not valid_guild_id(guild_id):
        return False
    try:
        fact = load_catalog().by_id.get(40000 + guild_id)
    except BatchStopped as error:
        if error.args != ('relic_resource_changed',):
            raise
        return False
    return fact is not None and _agrees(fact, models.catalog.rows['relics'])


def _identity(image, x, line, master):
    y = line + 22
    match = load_catalog().match(image, (x, y, 156, 156))
    fact = match.facts
    _require(match.trusted and fact and match.score >= .65 and match.margin >= .15
             and _agrees(fact, master))

    badge = cv2.cvtColor(image[y + 114:y + 146, x + 9:x + 41], cv2.COLOR_BGR2HSV)
    hues = badge[:, :, 0][(badge[:, :, 1] > 110) & (badge[:, :, 2] > 120)]
    if fact.mark is None:
        _require(len(hues) < 55 and fact.bonus == 0)
    else:
        _require(len(hues) >= 300 and abs(float(np.median(hues)) - _HUES[fact.mark]) <= 7)
    for i, dx in enumerate((20, 41, 62)):
        b, g, r = cv2.split(image[y + 10:y + 28, x + dx - 7:x + dx + 7].astype(np.int16))
        score = ((r > 200) & (g > 150) & (r - b > 78) & (g - b > 24)).mean()
        _require(score >= .38 if i < fact.rarity else score <= .25)
    return fact.id


class RelicScan:
    """One pass from the top to the bottom. A repeated page is not a new row."""

    def __init__(self, models, expected_count):
        _require(type(expected_count) is int and 1 <= expected_count <= 32)
        self.master = models.catalog.rows['relics']
        self.count = expected_count
        self.last_row = (expected_count - 1) // len(_COLS)
        self.slots = {}
        self.previous = self.thumb = self.header = None
        self.offset = self.pages = 0
        self.complete = False

    def append(self, frame):
        _require(not self.complete and self.pages < MAX_PAGES)
        image = _normalize(frame)
        thumb = _thumb(image)
        body = cv2.cvtColor(image[226:862, 96:1805], cv2.COLOR_BGR2GRAY)
        header = image[131:207, 90:1850]
        if not self.last_row:
            _require(thumb is None or abs(thumb[0] - _TOP) <= 4 and abs(thumb[1] - _BOTTOM) <= 4)
            final = True
        else:
            _require(thumb is not None)
            top, bottom = thumb
            if self.previous is None:
                _require(abs(top - _TOP) <= 4)
                self.header = header.copy()
            else:
                _require(top - self.thumb[0] >= 3
                         and abs((bottom - top) - (self.thumb[1] - self.thumb[0])) <= 4
                         and cv2.absdiff(self.header, header).mean() < .65)
                self.offset += _overlap(self.previous, body)
            distance = self.last_row * _PITCH + _FIRST - _LAST
            final = abs(bottom - _BOTTOM) <= 4
            _require(abs(self.offset - distance) <= 5 if final else self.offset < distance)
        self.previous, self.thumb = body, thumb
        self.pages += 1
        for col, x in enumerate(_COLS):
            for line in _titles(image, x):
                dy = line + self.offset - _FIRST
                row = round(dy / _PITCH)
                slot = len(_COLS) * row + col
                _require(0 <= slot < self.count and abs(dy - row * _PITCH) <= 5)
                identity = _identity(image, x, line, self.master)
                _require(self.slots.setdefault(slot, identity) == identity)
        if final:
            # A truncated last row needs positive evidence of each empty cell.
            y = (_LAST if self.last_row else _FIRST) - 53
            for col in range(self.count - self.last_row * len(_COLS), len(_COLS)):
                x = _COLS[col]
                blank = image[y:y + 329, x - 12:x + 515]
                _require((blank.min(axis=2) >= 242).mean() > .99)
            _require(len(self.slots) == len(set(self.slots.values())) == self.count)
            self.complete = True

    def result(self):
        if self.complete:
            return tuple(self.slots[k] for k in range(self.count))
        return None


def read_relic_frames(frames, models, *, expected_count):
    """Pure replay of the same scanner. No screenshot or input dispatch."""
    try:
        scan = RelicScan(models, expected_count)
        for frame in frames:
            scan.append(frame)
    except IncompleteRelics:
        return None
    return scan.result()
