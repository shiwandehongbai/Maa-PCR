"""Maa link-imprint offers, fixed upstream priority, and exact one-shot input.

Attribute priority is ported from LabyrinthLinkChoiceRecognition.kt
(CC BY-NC-SA 4.0): fire > dark > light > wind > water. It uses no roster,
relic, pool, or team-quality inputs. The upstream session's unknown first-slot
fallback is excluded: incomplete/unknown choices stop here.

This layout supports three distinct observed attributes. Complete positive
quantities and remaining-choice counts are read from the current frame. Random imprints are not confirmed recruited roles.
"""
from contextlib import contextmanager
from dataclasses import dataclass
import re
from .. import ocr_texts
from .batch import BatchStopped
from .ocr_evidence import remember as _remember_evidence
from .pipeline_guard import pipeline_guard
from .relics import (Word, obtained_item, obtained_pipeline, TITLE_ROI, SUBTITLE_ROI, REMAINING_ROI,
                     _ocr, _words, _normalized, _pattern, _inside, require_bright_button)
# The public receipt fixtures use the same regions as the shared dialog.
from .relics import (RESULT_TITLE_ROI as RESULT_TITLE_ROI, RESULT_MESSAGE_ROI as RESULT_MESSAGE_ROI,
                     RESULT_ITEM_ROI as RESULT_ITEM_ROI, RESULT_CLOSE_ROI as RESULT_CLOSE_ROI)

ELEMENT_PRIORITY = (ocr_texts.text('labyrinth.element.fire'), ocr_texts.text('labyrinth.element.dark'),
                    ocr_texts.text('labyrinth.element.light'), ocr_texts.text('labyrinth.element.wind'),
                    ocr_texts.text('labyrinth.element.water'))
_NAME_CAPTURE = ocr_texts.text('labyrinth.link.name_capture')
_QUANTITY_CAPTURE = ocr_texts.text('labyrinth.link.quantity_capture')
_REMAINING_CAPTURE = ocr_texts.text('labyrinth.offer.remaining_capture')
_SELECT_PATTERN = ocr_texts.text('labyrinth.select')
def _positive(value):
    return type(value) is int and 1<=value<=2**63-1

def _positive_text(value):
    if type(value) is not str or re.fullmatch(r'[1-9][0-9]{0,18}',value) is None:
        raise BatchStopped('link_quantity_unknown')
    result=int(value)
    if not _positive(result):raise BatchStopped('link_quantity_unknown')
    return result

def _imprint_name(element):
    # Data attribute plus the configured item-name suffix.
    return element+ocr_texts.text('labyrinth.link.imprint_suffix')

NAME_ROIS = tuple((x,454,215,41) for x in (140,510,880))
# Full card text line, including all quantity digits; never crop its last digit.
QUANTITY_ROIS = tuple((x,450,275,47) for x in (135,505,875))
BUTTON_ROIS = tuple((x+40,542,195,92) for x in (135,505,875))
BRIGHT_ROIS = tuple((x+85,552,100,14) for x in (135,505,875))


@dataclass(frozen=True)
class LinkOffer:
    slot: int
    element: str
    quantity: int
    quantity_marker: str
    name_words: tuple[Word, ...]
    quantity_words: tuple[Word, ...]
    button_words: tuple[Word, ...]
    remaining: int = 1


def link_pipeline():
    nodes = {
        'LabyLinkTitle':_ocr(ocr_texts.text('labyrinth.offer.title'),TITLE_ROI),
        'LabyLinkSubtitle':_ocr(ocr_texts.text('labyrinth.link.subtitle'),SUBTITLE_ROI),
        'LabyLinkRemaining':_ocr(ocr_texts.text('labyrinth.offer.remaining'),REMAINING_ROI),
        'LabyLinkGuardRequired':_ocr('^__qualified_link_offer_required__$',TITLE_ROI),
    }
    observed = ['LabyLinkTitle','LabyLinkSubtitle','LabyLinkRemaining']
    for slot in range(3):
        for kind,expected,roi in (('Name',ocr_texts.text('labyrinth.link.name'),NAME_ROIS[slot]),
                ('Quantity',ocr_texts.text('labyrinth.link.quantity'),QUANTITY_ROIS[slot]),('Button',ocr_texts.text('labyrinth.select'),BUTTON_ROIS[slot])):
            name=f'LabyLink{kind}{slot}';nodes[name]=_ocr(expected,roi)
            if kind=='Quantity':nodes[name]['only_rec']=True
            observed.append(name)
        bright=f'LabyLinkBright{slot}'
        nodes[bright]=dict(recognition='ColorMatch',roi=list(BRIGHT_ROIS[slot]),method=40,
            lower=[85,70,220],upper=[130,255,255],count=800,connected=True,
            action='DoNothing',next=[],timeout=1500,pre_delay=0,post_delay=0)
        observed.append(bright)
        nodes[f'LabyLinkGuardQuantity{slot}']=_ocr('^__qualified_link_offer_required__$',TITLE_ROI)
    nodes['LabyLinkObserved']=dict(recognition='And',all_of=observed,action='DoNothing',next=[],
        timeout=3000,pre_delay=0,post_delay=0)
    nodes['LabyLinkSelectOnce']=dict(recognition='And',all_of=['LabyLinkGuardRequired'],
        action='Click',target=True,max_hit=1,next=[],timeout=2500,rate_limit=250,
        pre_delay=0,post_delay=0)
    _remember_evidence('LabyLinkTitle','labyrinth.offer.title')
    _remember_evidence('LabyLinkSubtitle','labyrinth.link.subtitle')
    _remember_evidence('LabyLinkRemaining','labyrinth.offer.remaining')
    for slot in range(3):
        _remember_evidence(f'LabyLinkName{slot}','labyrinth.link.name')
        _remember_evidence(f'LabyLinkQuantity{slot}','labyrinth.link.quantity')
        _remember_evidence(f'LabyLinkButton{slot}','labyrinth.select')
    return nodes


def _link_words(detail,roi,*,maximum=1):
    try:return _words(detail,roi,maximum=maximum)
    except BatchStopped:raise BatchStopped('link_offers_unknown') from None


def _offer(slot,name_words,quantity_words,button_words,remaining=1):
    text=_normalized(''.join(w.text for w in name_words))
    element=re.fullmatch(_NAME_CAPTURE,text)
    if element is None:raise BatchStopped('link_element_unknown')
    quantity=_normalized(''.join(w.text for w in quantity_words))
    count=re.fullmatch(_QUANTITY_CAPTURE,quantity)
    if count is None or count[1]!=element[1]:
        raise BatchStopped('link_quantity_unknown')
    if re.fullmatch(_SELECT_PATTERN,_normalized(''.join(w.text for w in button_words))) is None:
        raise BatchStopped('link_button_unknown')
    return LinkOffer(slot,element[1],_positive_text(count[3]),count[2],name_words,quantity_words,button_words,remaining)


def _validate_offers(offers):
    if type(offers) not in (tuple,list) or len(offers)!=3:
        raise BatchStopped('link_offers_unknown')
    for slot,offer in enumerate(offers):
        if (type(offer) is not LinkOffer or type(offer.slot) is not int or offer.slot!=slot
                or type(offer.element) is not str or type(offer.quantity) is not int
                or type(offer.quantity_marker) is not str or not _positive(offer.remaining)):
            raise BatchStopped('link_offers_unknown')
        groups=[]
        for words,roi,maximum in ((offer.name_words,NAME_ROIS[slot],2),
                (offer.quantity_words,QUANTITY_ROIS[slot],1),(offer.button_words,BUTTON_ROIS[slot],1)):
            if (type(words) is not tuple or any(type(w) is not Word or type(w.box) is not tuple
                    or not _inside(w.box,roi) for w in words)):
                raise BatchStopped('link_offers_unknown')
            groups.append(_link_words(dict(filtered=[dict(text=w.text,box=list(w.box),score=w.score)
                for w in words]),roi,maximum=maximum))
        if _offer(slot,*groups,remaining=offer.remaining)!=offer:raise BatchStopped('link_offers_unknown')
    if len({o.remaining for o in offers})!=1:raise BatchStopped('link_remaining_unknown')
    if len({o.element for o in offers})!=3:raise BatchStopped('link_elements_ambiguous')
    return tuple(offers)


def link_offers(receipt):
    """One same-frame native page; quantities are read independently of × OCR."""
    if type(receipt) is not dict or receipt.get('native_ok') is not True:
        raise BatchStopped('link_offers_unknown')
    nodes=receipt.get('nodes')
    if type(nodes) is not list or any(type(n) is not dict for n in nodes):
        raise BatchStopped('link_offers_unknown')
    found=[n for n in nodes if n.get('name')=='LabyLinkObserved']
    if len(found)!=1 or found[0].get('completed') is not True:
        raise BatchStopped('link_offers_unknown')
    raw=found[0].get('recognition');expected=set(link_pipeline()['LabyLinkObserved']['all_of'])
    if (type(raw) is not list or any(type(r) is not dict or type(r.get('name')) is not str for r in raw)
            or len(raw)!=len(expected) or {r['name'] for r in raw}!=expected):
        raise BatchStopped('link_offers_unknown')
    rows={r['name']:r.get('detail') for r in raw}
    for label,roi,pattern in (('Title',TITLE_ROI,ocr_texts.text('labyrinth.offer.title')),
            ('Subtitle',SUBTITLE_ROI,ocr_texts.text('labyrinth.link.subtitle'))):
        words=_link_words(rows['LabyLink'+label],roi)
        if re.fullmatch(pattern,_normalized(words[0].text).rstrip('.')) is None:raise BatchStopped('link_page_unknown')
    words=_link_words(rows['LabyLinkRemaining'],REMAINING_ROI)
    match=re.fullmatch(_REMAINING_CAPTURE,_normalized(words[0].text))
    if match is None:raise BatchStopped('link_remaining_unknown')
    remaining=_positive_text(match[1])
    offers=[]
    for slot in range(3):
        require_bright_button(rows[f'LabyLinkBright{slot}'], BRIGHT_ROIS[slot], 'link_button_unknown')
        offers.append(_offer(slot,_link_words(rows[f'LabyLinkName{slot}'],NAME_ROIS[slot],maximum=2),
            _link_words(rows[f'LabyLinkQuantity{slot}'],QUANTITY_ROIS[slot]),
            _link_words(rows[f'LabyLinkButton{slot}'],BUTTON_ROIS[slot]),remaining))
    return _validate_offers(offers)


def preferred_choice(offers,ordered_elements=ELEMENT_PRIORITY):
    """Upstream fixed-attribute policy; no unknown first-slot fallback.

    Unique recognized attributes make the upstream same-attribute confidence
    tiebreaker unnecessary. A full five-element permutation mirrors its config.
    """
    offers=_validate_offers(offers)
    if (type(ordered_elements) not in (tuple,list) or len(ordered_elements)!=5
            or any(type(e) is not str for e in ordered_elements)
            or set(ordered_elements)!=set(ELEMENT_PRIORITY)):
        raise BatchStopped('link_priority_unknown')
    return min(offers,key=lambda offer:ordered_elements.index(offer.element))


def plan_link(offers, profiles, owned, forecast, priority=ELEMENT_PRIORITY):
    """Choose one of the three observed elements. A missing pool falls back as a set."""
    from .decision import Decision, DecisionPolicy
    from .recruitment import Roster
    from .route_planning import RATES, ROLE_POINTS

    baseline = preferred_choice(offers, priority)
    roster = Roster(profiles, owned, forecast)
    gains = roster.compare({o.element: (roster.elements.get(o.element), o.quantity) for o in offers}, forecast)
    if not gains:
        return baseline, '角色池不完整，沿用属性顺序'
    mode = forecast.state.get('route_mode', 'smart_score')
    unit = ROLE_POINTS * RATES[forecast.difficulty - 1] / 100
    selected = []
    for optimistic in (False, True):
        proposals = []
        for offer in sorted(offers, key=lambda o: priority.index(o.element)):
            gain = gains[offer.element]
            added = gain.no_duplicates if optimistic else gain.added
            proposals.append(Decision(offer, added * unit + gain.points, gain.win,
                                      -gain.seconds, fit=gain.fit, reason=gain.describe()))
        selected.append(DecisionPolicy.decide(mode, proposals, 'recruit', 0))
    winner, optimistic = selected
    note = '，抽取规则会影响首选，按允许重复估算' if winner.action != optimistic.action else ''
    return winner.action, f'{winner.action.element}属性，{winner.reason}{note}'


def selection_override(offers,slot):
    offers=_validate_offers(offers)
    if type(slot) is not int or slot not in (0,1,2):raise BatchStopped('link_guard_invalid')
    offer=offers[slot]
    overrides={'LabyLinkRemaining':_ocr(ocr_texts.pattern('labyrinth.offer.remaining_exact',
        {'remaining':offer.remaining}),REMAINING_ROI)}
    _remember_evidence('LabyLinkRemaining','labyrinth.offer.remaining_exact',{'remaining':offer.remaining})
    name=f'LabyLinkGuardQuantity{slot}'
    # The full line binds attribute and quantity; separator OCR does not change either.
    overrides[name]=dict(_ocr(ocr_texts.pattern('labyrinth.link.quantity_exact',
        {'element':offer.element,'quantity':offer.quantity}),
        QUANTITY_ROIS[slot]),only_rec=True)
    _remember_evidence(name,'labyrinth.link.quantity_exact',{'element':offer.element,'quantity':offer.quantity})
    first=f'LabyLinkButton{slot}'
    rest=['LabyLinkTitle','LabyLinkSubtitle','LabyLinkRemaining',name]
    rest += [f'LabyLinkBright{slot}']
    overrides['LabyLinkSelectOnce']=dict(recognition='And',all_of=[first]+rest,
        action='Click',target=True,max_hit=1,next=[],timeout=2500,rate_limit=250,
        pre_delay=0,post_delay=0)
    return overrides


@contextmanager
def selection_guard(tasker,offers,slot):
    """Fresh selected-card identity guard; caller owns the durable intent/result reader."""
    with pipeline_guard(tasker.resource, selection_override(offers, slot), 'link'):
        yield


# Obtained imprints are items; this page does not prove recruited characters.
def _result_element(selected):
    if type(selected) is LinkOffer:
        if not _positive(selected.quantity):
            raise BatchStopped('link_identity_required')
        selected = selected.element
    if type(selected) is not str or selected not in ELEMENT_PRIORITY:
        raise BatchStopped('link_identity_required')
    return selected


def _result_quantity(selected,quantity=None):
    if type(selected) is LinkOffer:
        if quantity is not None and quantity!=selected.quantity:raise BatchStopped('link_identity_required')
        quantity=selected.quantity
    if not _positive(quantity):raise BatchStopped('link_identity_required')
    return quantity

def result_pipeline(selected=None,*,quantity=None):
    element = '__qualified_link_element_required__' if selected is None else _result_element(selected)
    count = '__qualified_link_quantity_required__' if selected is None else str(_result_quantity(selected,quantity))
    item = _imprint_name(element)+'×'+count
    return obtained_pipeline('LabyLink', item)


def link_obtained(receipt, selected, *, quantity=None):
    """Exact same-frame selected attribute and full quantity; no role inference."""
    element = _result_element(selected);quantity = _result_quantity(selected,quantity)
    expected = set(result_pipeline()['LabyLinkObtainedObserved']['all_of'])
    text, _ = obtained_item(receipt, 'LabyLinkObtained', expected, 'link_result_unknown')
    name = _imprint_name(element)
    if text != name+'×'+str(quantity):
        raise BatchStopped('link_result_mismatch')
    return dict(verified=True, element=element, imprint_name=name, quantity=quantity,
                imprints_obtained=True, native=receipt)


@contextmanager
def obtained_guard(tasker, selected, *, quantity=None):
    item = _imprint_name(_result_element(selected))+'×'+str(_result_quantity(selected,quantity))
    overrides = {'LabyLinkObtainedItem':dict(expected=_pattern(item))}
    with pipeline_guard(tasker.resource, overrides, 'link_result'):
        yield


class MaaLinkReward:
    """Durable imprint choice and exact item proof, with no role acquisition flow.

    Load link_pipeline() and result_pipeline() first. Only a new persisted intent
    may rearm the two dedicated input nodes. A proven unsent selection can be
    reobserved once in this call; unknown results and later calls cannot resend.
    """
    def __init__(self, tasker, stamp, *, timings=None):
        from .timing import Timings
        self.tasker, self.stamp = tasker, stamp
        self.timings = timings or Timings()
        self.attempted = set()

    def _run(self, node, *, input=False):
        from .. import native
        with self.timings.measure('page_wait'):
            receipt = native.run(self.tasker, node, reset_hits=(node,) if input else ())
        nodes = receipt.get('nodes') if type(receipt) is dict else None
        found = [n for n in nodes if type(n) is dict and n.get('name') == node] if type(nodes) is list else []
        if (type(receipt) is not dict or receipt.get('native_ok') is not True
                or len(found) != 1 or found[0].get('completed') is not True
                or input and (type(found[0].get('action')) is not dict
                              or found[0]['action'].get('success') is not True)):
            raise BatchStopped('link_input_unknown' if input else 'link_result_unknown')
        return receipt

    def choose(self, batch, enter_id, reward_id, *, ordered_elements=ELEMENT_PRIORITY, planning=None):
        from .. import native
        from .scene import read_item_reward_through_connection
        if (type(enter_id) is not int or enter_id <= 0 or type(reward_id) is not str
                or not reward_id or len(reward_id) > 128 or any(ord(c) < 32 for c in reward_id)):
            raise BatchStopped('link_reward_identity_required')
        key = (enter_id, reward_id)
        batch.checkpoint()
        if key in self.attempted or batch.journal.any_event(
                lambda e: e.get('operation') == 'link_reward_select'
                and e.get('binding') == batch.binding.payload()
                and (e.get('enter_id'), e.get('reward_id')) == key):
            raise BatchStopped('link_reward_already_attempted')
        last = batch.journal.last_event()
        if last and last['state'] == 'in_flight':
            raise BatchStopped('blocked_in_flight')
        offers = link_offers(self._run('LabyLinkObserved'))
        with self.timings.measure('strategy'):
            if planning is not None and ordered_elements == ELEMENT_PRIORITY:
                selected, note = plan_link(offers, *planning(), priority=ordered_elements)
                batch.emit_log(f'连结印记 · {note}')
            else:
                selected = preferred_choice(offers, ordered_elements)
        fields = dict(enter_id=enter_id, reward_id=reward_id, slot=selected.slot,
                      element=selected.element, imprint_name=_imprint_name(selected.element),
                      quantity=selected.quantity)
        self.attempted.add(key)
        def send(operation_id):
            batch.checkpoint()
            selection = self._run('LabyLinkSelectOnce', input=True)
            return self.stamp(operation_id=operation_id, **fields,native=selection,
                input_native=selection,input_action_verified=True)
        for attempt in range(2):
            try:
                with selection_guard(self.tasker, offers, selected.slot):
                    clicked=batch.transaction('link_reward_select',fields,send)
                break
            except BatchStopped as error:
                cause=error.__cause__
                if attempt or error.args!=('native_input_not_sent',) or not isinstance(cause,native.NativeInputNotSent):raise
                proof=cause.receipt.get('native_evidence',{})
                if (cause.receipt.get('input_execution')!='not_sent'
                        or cause.receipt.get('pre_input_validation_failed') is True
                        or proof.get('entry')!='LabyLinkSelectOnce'
                        or any(proof.get(key) is not True for key in ('started','finished','failed','recognition_failed'))
                        or proof.get('action_started') is not False):raise
                batch.checkpoint()
                fresh=link_offers(self._run('LabyLinkObserved'))
                if ([(o.slot,o.element,o.quantity,o.remaining) for o in fresh]
                        !=[(o.slot,o.element,o.quantity,o.remaining) for o in offers]):
                    raise BatchStopped('link_offers_changed') from error
                offers=fresh;selected=offers[selected.slot]
        batch.checkpoint()
        with obtained_guard(self.tasker, selected):
            received = read_item_reward_through_connection(self.tasker, self.timings, batch,
                lambda: self._run('LabyLinkObtainedObserved'), source='link_reward', reason='link_result_unknown')
            obtained = link_obtained(received, selected)
        confirmed=batch.observation(self.stamp(operation_id=clicked['operation_id'],**fields,
            imprints_obtained=True,input_native=clicked['input_native'],input_action_verified=True,
            native=dict(selection=clicked['native'],obtained=obtained)),**fields,imprints_obtained=True)
        close_fields=dict(enter_id=enter_id,reward_id=reward_id,phase='reward_close')
        def close_result(oid):
            batch.checkpoint();close=self._run('LabyLinkResultCloseOnce',input=True)
            return self.stamp(operation_id=oid,**close_fields,native=close,input_native=close,
                input_action_verified=True,client_page_verified=False)
        closed=batch.transaction('link_reward_close',close_fields,close_result)
        batch.checkpoint();following=self._run('LabyLinkFollowingObserved')
        batch.observation(self.stamp(**close_fields,native=following,client_page_verified=True),**close_fields)
        from .relics import item_reward_values
        return dict(confirmed,closed_reward_signature=item_reward_values(confirmed['imprint_name']+'×'+str(confirmed['quantity']))['signature'],native=dict(confirmed['native'],close=closed['native'],
            following_observation=following,following_page='unclassified'))
