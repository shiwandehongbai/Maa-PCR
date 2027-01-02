"""Public icon art must retain its identity across observed card border widths."""
import cv2
import numpy as np
import pytest

from pcr_maa.labyrinth import character_recognition as cr


@pytest.fixture(scope='module')
def matcher():
    return cr.IconMatcher()


@pytest.mark.parametrize('page,size', [('battle', 130), ('boss', 130), ('roster', 120)])
@pytest.mark.parametrize('inset,trim', [(6, 14), (3, 6)])
def test_card_border_width_does_not_change_croce_to_christmas_saren(matcher, page, size, inset, trim):
    frame = np.full((720, 1280, 3), 245, np.uint8)
    x, y = 100, 260
    index = next(i for i, e in enumerate(matcher.entries) if e['unit_icon_id'] == '126431')
    width = size - trim
    frame[y+inset:y+inset+width, x+inset:x+inset+width] = cv2.resize(matcher.images[index][..., ::-1], (width, width))
    recognizer = cr.CharacterRecognizer(matcher=matcher)
    box = (x, y, size, size)
    cards = recognizer._scanned_cards(frame, (box,), {box: 'visible'}, {}, {}, page,
        cr.VIEWPORTS[page], ('1145', '1264', '1058', '1122', '1332'), dict(frame=frame))
    assert cards[0]['trusted'] and cards[0]['character_id'] == '1264'
    assert cards[0]['rival_margin'] >= cr.RIVAL_MARGIN


def test_conflicting_trusted_crops_revoke_identity(matcher, monkeypatch):
    def result(role, score):
        candidate = cr.IconCandidate(role, role, '31', score, role, role+'31')
        return cr.IconMatch(role, role, '31', score, 0, score, True, (candidate,), role+'31')

    initial = result('1264', .70)
    monkeypatch.setattr(matcher, 'match', lambda *a, **kw: result('1145', .71))
    frame = np.zeros((720, 1280, 3), np.uint8)
    actual = matcher.refine(frame, (106, 266, 116, 116), initial, fallback=(103, 263, 124, 124))
    assert not actual.trusted and actual.character_id is None
    assert actual.rival_confidence == .70
    assert actual.rival_margin < cr.RIVAL_MARGIN


@pytest.mark.parametrize('page', ['battle', 'boss'])
@pytest.mark.parametrize('wide,hint,expected', [(.694, .611, '1293'), (.53, .611, '1293'),
                                                (.694, None, '1293'), (.53, .51, None)])
def test_member_identity_is_checked_even_when_tight_crop_looks_trusted(matcher, monkeypatch, page, wide, hint, expected):
    frame = np.full((720, 1280, 3), 240, np.uint8)
    roster = ['1170', '1293']
    # There is no duplicate in the team to warn us about the first crop.
    def slots(frame, *, refine=True):
        if refine:
            return [(61, 539, 133, 133)]
        # A missing fixed slot must not borrow the next member's portrait.
        return ([(63, 541, 130, 130)] if hint else []) + [(209, 541, 130, 130)]

    def match(frame, box, **options):
        assert options['roster'] == roster
        scores = {(67, 545, 119, 119): (.520, .455),
                  (64, 542, 127, 127): (.297, wide),
                  (66, 544, 124, 124): (.304, hint)}[box]
        candidates = sorted((cr.IconCandidate(role, role, '31', score, role, role+'31')
                             for role, score in zip(roster, scores)), key=lambda c: -c.confidence)
        best, other = candidates
        return cr.IconMatch(best.character_id, best.name, best.variant, best.confidence,
                            other.confidence, best.confidence-other.confidence, True, tuple(candidates), best.unit_icon_id)

    monkeypatch.setattr(matcher, 'match', match)
    monkeypatch.setattr(cr, 'detect_grid', lambda *a, **kw: [])
    monkeypatch.setattr(cr, 'member_slots', slots)
    monkeypatch.setattr(cr, 'boss_team_index', lambda frame: 1)
    reader = cr.CharacterRecognizer(matcher=matcher)
    for members_only in (False, True):
        result = reader.recognize(frame, page, roster=roster, current_filter='ALL', members_only=members_only)
        assert result['selected'] == ([expected] if expected else [])
        assert result['members'][0]['trusted'] == bool(expected)
    assert result['stable']


@pytest.mark.parametrize('page', ['battle', 'boss'])
@pytest.mark.parametrize('rival,expected', [(.59, ['1020']), (.71, [])])
def test_uncertain_member_refines_detected_border_without_ignoring_rivals(
        matcher, monkeypatch, page, rival, expected):
    frame = np.full((720, 1280, 3), 240, np.uint8)
    roster = ['1020', '1022']
    # Measured and nominal borders differ. Only a small adjustment to the
    # measured full portrait separates the member from a tight-crop rival.
    def slots(frame, *, refine=True):
        return [(498, 538, 135, 135)] if refine else [(500, 541, 130, 130)]

    def match(frame, box, **options):
        assert options['roster'] == roster
        scores = {(501, 541, 129, 129): (.588, .41),
                  (503, 544, 124, 124): (.587, .42),
                  (503, 544, 121, 121): (.39, rival),
                  (502, 542, 127, 127): (.726, .38)}.get(box, (.46, .49))
        candidates = tuple(sorted((cr.IconCandidate(role, role, '31', score, role, role+'31')
                                   for role, score in zip(roster, scores)), key=lambda c: -c.confidence))
        best, other = candidates
        margin = best.confidence - other.confidence
        trusted = margin >= matcher.margin
        return cr.IconMatch(best.character_id if trusted else None, None, None, best.confidence,
                            other.confidence, margin, trusted, candidates)

    monkeypatch.setattr(matcher, 'match', match)
    monkeypatch.setattr(cr, 'member_slots', slots)
    monkeypatch.setattr(cr, 'detect_grid', lambda *a, **kw: [])
    monkeypatch.setattr(cr, 'boss_team_index', lambda frame: 1)
    reader = cr.CharacterRecognizer(matcher=matcher)
    for short in (False, True):
        result = reader.recognize(frame, page, roster=roster, current_filter='FIRE', members_only=short)
        assert result['selected'] == expected
        assert result['members'][0]['trusted'] == bool(expected)


@pytest.fixture
def grid(matcher, monkeypatch):
    frame = np.full((720, 1280, 3), 245, np.uint8)
    index = next(i for i, e in enumerate(matcher.entries) if e['unit_icon_id'] == '126431')
    frame[266:382, 106:222] = cv2.resize(matcher.images[index][..., ::-1], (116, 116))
    boxes = [(100, 260, 130, 130)]
    control = dict(tab=1, position=0., selected=False)
    monkeypatch.setattr(cr, 'detect_grid', lambda *a, **kw: boxes)
    monkeypatch.setattr(cr, 'card_presence', lambda *a: 1.)
    monkeypatch.setattr(cr, 'member_slots', lambda *a, **kw: [])
    monkeypatch.setattr(cr, 'boss_team_index', lambda frame: control['tab'])
    monkeypatch.setattr(cr, 'scrollbar', lambda *a: dict(position=control['position']))
    monkeypatch.setattr(cr, 'battle_marker', lambda *a: float(control['selected']))
    calls, original = [], matcher.match
    def counted(frame, box, **kwargs):
        calls.append(box)
        return original(frame, box, **kwargs)
    monkeypatch.setattr(matcher, 'match', counted)
    reader = cr.CharacterRecognizer(matcher=matcher)
    def read(page='boss', roster=('1145', '1264', '1058'), current_filter='ALL', **kwargs):
        return reader.recognize(frame.copy(), page, roster=roster, current_filter=current_filter, **kwargs)
    initial = read()
    assert initial['cards'][0]['character_id'] == '1264' and calls
    calls.clear()
    return read, frame, calls, boxes, control, initial


def test_exact_portraits_do_not_reuse_mutable_card_or_selection(grid):
    read, frame, calls, _, control, initial = grid
    initial['cards'][0].update(character_id='9999', selected=False)
    control['selected'] = True
    frame[0, 0] = 0
    seen = read()
    assert not calls and seen['cards'][0]['character_id'] == '1264' and seen['cards'][0]['selected']
    # A pixel on the outside edge is still inside the possible refinement window.
    frame[260, 100, 0] ^= 1
    read()
    assert calls


@pytest.mark.parametrize('change', ['roster', 'page', 'tab', 'filter', 'scroll', 'grid', 'threshold', 'members'])
def test_portrait_cache_is_only_for_one_identical_grid(grid, matcher, monkeypatch, change):
    read, _, calls, boxes, control, _ = grid
    kwargs = {}
    if change == 'roster':
        kwargs.update(roster=['1145', '1264'])
    elif change == 'page':
        kwargs.update(page='battle')
    elif change == 'tab':
        control['tab'] = 2
    elif change == 'filter':
        kwargs.update(current_filter='LIGHT')
    elif change == 'scroll':
        control['position'] += .001
    elif change == 'grid':
        boxes.append((241, 260, 130, 130))
    elif change == 'threshold':
        monkeypatch.setattr(matcher, 'margin', .10)
    elif change == 'members':
        read(members_only=True)
    read(**kwargs)
    assert (106, 266, 116, 116) in calls


def test_duplicate_rechecked_before_using_identical_cards(grid):
    read, frame, calls, boxes, _, _ = grid
    frame[260:390, 241:371] = frame[260:390, 100:230]
    boxes.append((241, 260, 130, 130))
    assert not any(c['trusted'] for c in read()['cards'])
    calls.clear()
    assert not any(c['trusted'] for c in read()['cards']) and not calls
    frame[260:390, 241:371] = 245
    assert read()['cards'][0]['character_id'] == '1264'
    assert (106, 266, 116, 116) not in calls and (247, 266, 116, 116) in calls
