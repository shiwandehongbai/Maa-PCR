"""Temporarily view a map without selecting a card from an outstanding relic offer."""
from time import monotonic, sleep

from .. import ocr_texts
from .batch import BatchStopped
from .ocr_evidence import remember as _remember_evidence
from .screen_relic_offer_resume import matches_offer


_OPEN_MAP = 'LabyScreenAccountRelicOfferMap'
_READ_CARDS = 'LabyScreenAccountRelicOfferRead'
_PREVIEW = 'LabyScreenAccountRelicMapPreview'
_BACK = 'LabyScreenAccountRelicMapPreviewBack'


def _balance_pattern(gold):
    grouped = f'{gold:,}'
    if ',' not in grouped:
        return f'^{gold}$'
    # The game shows whole coins. OCR can read a thousands comma as a period.
    dotted = grouped.replace(',', r'\.')
    return f'^(?:{gold}|{grouped}|{dotted})$'


def _guard_cards(port, state, seen):
    from . import relics

    gold = state.get('gold')
    if not matches_offer(state, seen) or type(gold) is not int or gold < 0:
        raise BatchStopped('screen_old_run_resume_unknown')
    label = 'LabyScreenRelicMapLabel'
    nodes = {label: dict(recognition='OCR', expected=ocr_texts.text('labyrinth.compact_map'), only_rec=True,
                         roi=[1095, 69, 55, 26], threshold=.80, action='DoNothing', next=[])}
    guards = [label, 'LabyRelicTitle', 'LabyRelicSubtitle']
    balance = 'LabyScreenRelicOfferBalance'
    nodes[balance] = dict(recognition='OCR', expected=_balance_pattern(gold), only_rec=True,
                          roi=[991, 18, 78, 29], threshold=.85, action='DoNothing', next=[])
    guards.append(balance)
    remaining = 'LabyScreenRelicMapRemaining'
    nodes[remaining] = dict(recognition='OCR',
                            expected=ocr_texts.pattern('labyrinth.offer.remaining_exact', {'remaining': 1}),
                            roi=list(relics.REMAINING_ROI),
                            action='DoNothing', next=[])
    _remember_evidence(label,'labyrinth.compact_map')
    _remember_evidence(remaining,'labyrinth.offer.remaining_exact',{'remaining':1})
    guards.append(remaining)
    for slot, offer in enumerate(seen['choices']):
        name = f'LabyScreenRelicMapIcon{slot}'
        nodes[name] = dict(recognition='Custom', custom_recognition=relics.STATIC_ICON,
                           custom_recognition_param=dict(mode='guard', slot=slot, relic_id=offer['relic_id']),
                           action='DoNothing', next=[])
        guards.extend((name, f'LabyRelicButton{slot}', f'LabyRelicBright{slot}'))
    nodes[_READ_CARDS] = dict(recognition='And', all_of=guards, action='DoNothing',
                              timeout=0, next=[], pre_delay=0, post_delay=0)
    nodes[_OPEN_MAP] = dict(nodes[_READ_CARDS], action='Click', max_hit=1, target=[1117, 36, 12, 15])
    if not port.tasker.resource.override_pipeline(nodes):
        raise BatchStopped('screen_account_navigation_unavailable')


def _open_map(port, state, seen):
    from . import screen_account

    _guard_cards(port, state, seen)
    screen_account._click(port, _OPEN_MAP)


def visit_preview(port, context):
    from . import screen_account, screen_map
    from .game_session import _root
    from .screen_readback import is_read_miss
    from .. import native

    seen = port.observe()
    state = context['state']
    if seen.get('scene') == 'relic_choice':
        _open_map(port, state, seen)
    elif seen.get('scene') not in ('unknown', 'map'):
        return
    elif seen.get('scene') == 'unknown':
        if seen.get('raw_scene') == 'relic_reward':
            raise BatchStopped('screen_old_run_resume_unknown')
    # A map opened over a card offer has no title or balance in its header.
    # Both lower exit buttons and the region header must be visible. Only the upper-left arrow is pressed.
    guard = dict(recognition='And', all_of=['LabyScreenAccountMapArrow', 'LabyScreenAccountArrowBright',
                 'LabyMapRegionLabel', 'LabyScreenAccountMapMenu', 'LabyMapRetreatLabel', 'LabyMapReturnLabel',
                 'LabyMapFooterBright'], action='DoNothing', next=[], timeout=4000, pre_delay=0, post_delay=0)
    if not port.tasker.resource.override_pipeline({_PREVIEW: guard, _BACK: dict(guard, action='Click', target=True, max_hit=1)}):
        raise BatchStopped('screen_account_navigation_unavailable')
    if seen.get('scene') == 'unknown':
        screen_account._checkpoint(port)
        receipt = native.run(port.tasker, _PREVIEW)
        screen_account._checkpoint(port)
        if is_read_miss(receipt, _PREVIEW):
            return
        _root(receipt, _PREVIEW)
    else:
        screen_account._wait(port, _PREVIEW)
    # The preview supplies position and inventory. Its balance is visible only on the offer.
    preview = screen_map.observe_relic_preview(port)
    if preview.get('scene') != 'map' or preview.get('region') != state['region']:
        raise BatchStopped('screen_old_run_resume_unknown')
    if seen.get('scene') == 'relic_choice':
        port._relic_offer_preview = dict(preview, offer_gold=state['gold'])
    screen_account._click(port, _BACK)
    screen_account._wait(port, 'LabyClientResumeHomeObserved')
    return 'labyrinth_home'


def wait_for_cards(port, state):
    from . import screen_account
    from .screen_relic_preview import bind_preview

    deadline = monotonic() + 30
    while monotonic() < deadline:
        screen_account._checkpoint(port)
        seen = port.observe()
        if seen.get('scene') == 'relic_choice':
            if not matches_offer(state, seen):
                break
            preview = getattr(port, '_relic_offer_preview', None)
            if preview is not None:
                _guard_cards(port, state, seen)
                screen_account._wait(port, _READ_CARDS)
                bind_preview(port, preview, dict(seen, gold=state['gold']), state)
            return
        if seen.get('scene') not in ('unknown', 'labyrinth_home', 'map'):
            break
        sleep(.25)
    raise BatchStopped('screen_old_run_resume_unknown')
