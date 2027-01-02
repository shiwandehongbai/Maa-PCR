"""Read gold and other terms from the selected event card's own OCR."""
from functools import lru_cache
import json
from pathlib import Path
import re
import unicodedata

from .. import ocr_texts

_TITLE = re.compile(ocr_texts.text('labyrinth.event_gold.arena_title'))
_DESCRIPTION = re.compile(ocr_texts.text('labyrinth.event_gold.arena_description'))
_KINDS = {ocr_texts.text('labyrinth.event_gold.kind.normal'): 'normal_challenge',
          ocr_texts.text('labyrinth.event_gold.kind.ex'): 'ex_challenge'}
_GUILD_TITLE = re.compile(ocr_texts.text('labyrinth.event_gold.guild_title'))
_GUILD_DESCRIPTION = re.compile(ocr_texts.text('labyrinth.event_gold.guild_description'))
_GUILD_OPTION = re.compile(ocr_texts.text('labyrinth.event_gold.guild_option'))


def _text_in(words, rect):
    x, y, width, height = rect
    inside = []
    for word in words:
        box, text = word.get('box'), word.get('text')
        if not (isinstance(text, str) and isinstance(box, (tuple, list)) and len(box) == 4
                and all(type(v) is int for v in box)):
            continue
        left, top, w, h = box
        if w > 0 and h > 0 and x <= left and left + w <= x + width and y <= top and top + h <= y + height:
            inside.append((top + h / 2, left, h, text))
    lines = []
    for center, left, h, text in sorted(inside):
        if not lines or center - lines[-1][0] > h / 2:
            lines.append((center, []))
        lines[-1][1].append((left, text))
    return ''.join(text for _, row in lines for _, text in sorted(row))


def _normalize(text):
    return ''.join(unicodedata.normalize('NFKC', text).split())


def _parse_card(text):
    normalized = _normalize(text)
    if (normalized.count(ocr_texts.text('labyrinth.item.alpha_coin')) != 1
            or normalized.count(ocr_texts.text('labyrinth.event_gold.battle_prefix')) != 1):
        return None
    match = _DESCRIPTION.search(normalized)
    if not match:
        return None
    amount = int(match[2])
    if amount > 2**63 - 1:
        return None
    return amount, _KINDS[match[1]]


def _parse_guild_card(text):
    if not isinstance(text, str):
        return None
    match = _GUILD_DESCRIPTION.fullmatch(_normalize(text))
    if not match or match['bubble'] not in (None, match['role']):
        return None
    count, gold = int(match['count']), int(match['gold'])
    if max(count, gold) > 2**63 - 1:
        return None
    return gold, match['role'], count


@lru_cache(maxsize=1)
def _guild_slots():
    # The catalogue supplies slot/role identity only. Quantities always come from OCR.
    path = Path(__file__).resolve().parents[3] / 'assets/labyrinth/event-recognition.json'
    slots = {}
    for event in json.loads(path.read_text(encoding='utf-8'))['events']:
        if not _GUILD_TITLE.fullmatch(_normalize(event['name'])):
            continue
        for option in event['choices']:
            named = _GUILD_OPTION.fullmatch(_normalize(option['name']))
            if named:
                slots[int(event['id']), int(option['id'])] = (named[1], option['slot'])
    return slots


def attach_event_offer_ocr(controls, words, title_rect, card_rects, frame, read_card):
    """Bind OCR to each card's calibrated rectangle, using the caller's single image."""
    if len(controls) != 2 or len(card_rects) != 2:
        return
    title = _text_in(words, title_rect)
    if _TITLE.fullmatch(_normalize(title)):
        key, parse = 'arena_ocr', _parse_card
    elif _GUILD_TITLE.fullmatch(_normalize(title)):
        key, parse = 'guild_offer_ocr', _parse_guild_card
    else:
        return
    for control, rect in zip(controls, card_rects):
        description = _text_in(words, rect)
        if parse(description) is None:
            description = _text_in(read_card(rect), rect)
        if parse(description) is not None:
            control[key] = dict(frame=frame, title=title, description=description)


attach_arena_ocr = attach_event_offer_ocr


def _selected_evidence(before, action, key):
    if (before.get('scene') != 'event' or action.get('type') != 'event_select'
            or before.get('event_id') != action.get('event_id')
            or action not in before.get('candidate_actions', ())):
        return None
    controls = [c for c in before.get('controls', ()) if c.get('choice_id') == action.get('choice_id')]
    if len(controls) != 1 or controls[0].get('enabled_confidence', 0) < .35:
        return None
    evidence = controls[0].get(key, {})
    frame = before.get('frame')
    if not isinstance(frame, str) or not re.fullmatch('[0-9a-f]{64}', frame) or evidence.get('frame') != frame:
        return None
    return evidence


def arena_offer(before, action):
    """Return the quoted battle reward; the card does not prove payment."""
    evidence = _selected_evidence(before, action, 'arena_ocr')
    if evidence is None:
        return None
    if not _TITLE.fullmatch(_normalize(evidence.get('title', ''))):
        return None
    card = _parse_card(evidence.get('description', ''))
    if card is None:
        return None
    amount, kind = card
    return dict(event_id=action['event_id'], choice_id=action['choice_id'], offer_frame=evidence['frame'],
                amount=amount, challenge_kind=kind)


def direct_quote_matches(evidence):
    """Check a recorded guild offer against its card text and known slot identity."""
    if not isinstance(evidence, dict):
        return False
    for field in ('event_id', 'choice_id', 'amount', 'imprint_count'):
        if type(evidence.get(field)) is not int:
            return False
    frame = evidence.get('offer_frame')
    if not isinstance(frame, str) or not re.fullmatch('[0-9a-f]{64}', frame):
        return False
    identity = _guild_slots().get((evidence['event_id'], evidence['choice_id']))
    if not identity or evidence.get('role_type') != identity[0]:
        return False
    if 'slot' in evidence and (type(evidence['slot']) is not int or evidence['slot'] != identity[1] - 1):
        return False
    return _parse_guild_card(evidence.get('offer_description')) == (
        evidence['amount'], evidence['role_type'], evidence['imprint_count'])


def direct_event_offer(before, action):
    """Return the guild role/imprint offer. Character identity is read on the joined page."""
    evidence = _selected_evidence(before, action, 'guild_offer_ocr')
    if evidence is None or not _GUILD_TITLE.fullmatch(_normalize(evidence.get('title', ''))):
        return None
    description = evidence.get('description')
    terms = _parse_guild_card(description)
    if terms is None:
        return None
    amount, role, count = terms
    quote = dict(event_id=action['event_id'], choice_id=action['choice_id'], offer_frame=evidence['frame'],
                 offer_description=description, amount=amount, role_type=role, imprint_count=count)
    slot = next(c.get('slot') for c in before['controls'] if c.get('choice_id') == action['choice_id'])
    return quote if direct_quote_matches(dict(quote, slot=slot)) else None
