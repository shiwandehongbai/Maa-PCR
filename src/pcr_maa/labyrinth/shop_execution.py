"""Run-coin relic shop; adapted upstream shop layout / commit semantics.

CC BY-NC-SA 4.0 for adapted source. Cards, confirmation and completion are read
from fresh Maa frames. A shelf relic is identified by the trusted static relic
icon (id/name/mark/bonus, cross-checked with the same-frame attribute line);
OCR text and the captured-icon template remain the fallback when that identity
is unavailable. Imprints and configured refresh share the same ACK/readback
path. The final spend runs inside Batch.purchase's existing intent, never a
nested one.
"""
from hashlib import sha256
import json,math,re
import cv2
import numpy as np
from maa.custom_recognition import CustomRecognition
from .. import native,ocr_texts,player_log
from ..frame_recognition import same_frame_context
from .batch import BatchStopped
from .ocr_evidence import remember as _remember_evidence
from .scene import (MaaSceneRuntime, OBSERVATION_TIMEOUT_SECONDS, _primitive,
                    _box, _complete_ocr_miss, runtime_resource, _RULES)
from .strategies import Relic, MARKS
from .shop_budget import FEES
from .shop_planning import area_shop_options, choose_shop, closing_need, future_stops, offer_tier, refresh_floor
from .route_planning import RELIC_POINTS, ROLE_POINTS
from .relics import Word,_attribute,RelicIconCapture,THRESHOLD,relic_catalog
from .timing import Timings
from .shop_viewport import shop_scroll_position, lower_row_offsets, lower_sold_slots, top_sold_slots
from .relic_recognition import exact_relic_rarity
from .text_normalize import (SHOP_DIALOG_CHARS as _DIALOG_CHARS,
                             SHOP_IMPRINT_CHARS as _IMPRINT_CHARS, normalize_shop)

NODE='LabyShopStateObserved';NAME='LabyrinthShop'
_QUOTE_PREVIEW_NODE = 'LabyShopQuotePreviewObserved'
# Keep every conflicting page; scoped recognition short-circuits missing anchors.
_EXIT_PAGES=frozenset(_RULES)
X=(56,441,825)
# Fixed upstream shop card/dialog icon geometry, mapped from 1920x1080.
SHOP_ICON_ROIS=((67,210,103,103),(453,210,103,103),(836,210,103,103))
SHOP_DIALOG_ICON_ROI=(356,279,130,130)
# Upstream 1920x1080 reference (500,930,350,85) mapped for the 1280x720 capture.
# A locked/finished refresh keeps its "用N更新" text and frame but dims: live
# frames measure ~163 inner luma while actionable and ~100 once the per-shop
# refresh cap is reached, so OCR text/price alone cannot prove the control is
# clickable. Only the inner blue body is sampled to avoid the bright border.
REFRESH_BUTTON_RECT=(333,620,233,56)
DISABLED_BUTTON_LUMA=110.0
ENABLED_BUTTON_LUMA=145.0
MIN_ENABLED_BUTTON_EVIDENCE=.50
# The confirmation dialog shows within a couple of reads on live machines; a
# disabled refresh never shows it at all, so a bounded probe must classify the
# click as refused instead of spending the generic 30s readback budget.
REFRESH_CONFIRM_BUDGET=12.
REFRESH_LATE_BUDGET=8.
# Every required shop read keeps the product's single-page observation budget: a
# live 12.096s recognition (R59) must never be mistaken for a stall. The frame is
# still bounded so a hung native dispatch cannot consume the whole 30s business
# wait; after that dispatch is stopped, one read-only frame may be read again.
SHOP_READ_BUDGET=OBSERVATION_TIMEOUT_SECONDS
SHOP_READ_STALL_RETRIES=1

def refresh_enabled_evidence(image):
    """Upstream-parity inner-luma evidence for the refresh control, or None.

    None means the frame does not cover the fixed 1280x720 geometry; synthetic
    and offscreen images then keep the legacy OCR-only evidence path.
    """
    try:height,width=image.shape[:2]
    except AttributeError:return None
    x,y,w,h=REFRESH_BUTTON_RECT
    if width<x+w or height<y+h:return None
    left=x+round(w*.15);right=x+round(w*.85);top=y+round(h*.20);bottom=y+round(h*.80)
    pixels=image[top:bottom:3,left:right:3,:3]
    if pixels.size==0:return None
    # Maa frames are BGR; Rec.709 luma, matching the upstream Android evidence.
    luma=float(np.mean(pixels[:,:,0]*.0722+pixels[:,:,1]*.7152+pixels[:,:,2]*.2126))
    return max(0.,min(1.,(luma-DISABLED_BUTTON_LUMA)/(ENABLED_BUTTON_LUMA-DISABLED_BUTTON_LUMA)))

def _same_shop_row(left,right):
    def row(value):
        items=value.get('items') or ()
        return tuple(sorted((item.get('slot'),item.get('kind'),item.get('name'),item.get('price'),
            item.get('purchasable'),item.get('verified')) for item in items if isinstance(item,dict)))
    return row(left)==row(right) and left.get('stock_state')==right.get('stock_state')

def _same_shop(left,right,price):
    return (left.get('balance')==right.get('balance') and refresh_quote(right)==price
        and _same_shop_row(left,right))

_READS={
 'Currency':(ocr_texts.text('labyrinth.shop.currency'),[570,625,235,48]),
 'Balance':(r'^[0-9][0-9,， ]*$',[830,625,115,48]),
 'DialogTitle':(ocr_texts.text('labyrinth.shop.dialog_titles'),[420,70,450,190]),
 'Refresh':(ocr_texts.text('labyrinth.shop.refresh_line'),[330,615,250,70]),
 'DialogBody':(r'.+',[310,145,650,340]),
 'Confirm':(ocr_texts.text('common.confirm'),[430,420,450,190]),
}
for i,x in enumerate(X):
    # The right-hand NEW badge is outside the item title.
    _READS[f'Name{i}']=(r'.+',[x+23,153,250,46])
    _READS[f'Attribute{i}']=(r'.+',[x+113,272,202,43])
    _READS[f'Price{i}']=(r'^[0-9][0-9,， ]*$',[x+43,326,126,42])
    _READS[f'Buy{i}']=(ocr_texts.text('common.buy'),[x+177,320,195,61])

_QUOTE_BALANCE_READ = (ocr_texts.text('labyrinth.shop.balance_or_currency'),[350,480,585,53])
_READ_EVIDENCE = {
    'Currency': 'labyrinth.shop.currency',
    'DialogTitle': 'labyrinth.shop.dialog_titles',
    'Refresh': 'labyrinth.shop.refresh_line',
    'Confirm': 'common.confirm',
    'Buy0': 'common.buy',
    'Buy1': 'common.buy',
    'Buy2': 'common.buy',
    'QuoteBalance': 'labyrinth.shop.balance_or_currency',
}
_ALPHA_COIN = ocr_texts.text('labyrinth.item.alpha_coin')
_HOLD_ALPHA_PATTERN = ocr_texts.text('labyrinth.shop.currency')
_SHOP_TITLE_PURCHASE_CONFIRM = ocr_texts.text('labyrinth.shop.title.purchase_confirm')
_SHOP_TITLE_COMPLETE = ocr_texts.text('labyrinth.shop.title.complete')
_SHOP_TITLE_REFRESH = ocr_texts.text('labyrinth.shop.title.refresh')
_SHOP_TITLE_EXIT = ocr_texts.text('labyrinth.shop.title.exit')
_SHOP_CONFIRM_PATTERN = ocr_texts.text('common.confirm')
_PURCHASED_PREFIX = ocr_texts.text('labyrinth.shop.purchased_prefix')
_SHOP_UPDATE_WORD = ocr_texts.text('labyrinth.shop.word.update')
_SHOP_REFRESH_WORD = ocr_texts.text('labyrinth.shop.word.refresh')
_SHOP_BUY_WORD = ocr_texts.text('labyrinth.shop.word.buy')
_SHOP_EXIT_BODY = ocr_texts.text('labyrinth.shop.word.exit_body')
_SHOP_REQUIRED_LABEL = ocr_texts.text('labyrinth.shop.required_label')
_SHOP_REQUIRED_LABEL_EXACT = ocr_texts.text('labyrinth.shop.required_label_exact')
_SHOP_REFRESH_SHOP = ocr_texts.text('labyrinth.shop.word.refresh_shop')
_SHOP_UPDATE_SHOP = ocr_texts.text('labyrinth.shop.word.update_shop')
_IMPRINT_MARKER_CHAR = ocr_texts.text('labyrinth.shop.imprint.marker_char')
_IMPRINT_NAME_WORD = ocr_texts.text('labyrinth.shop.imprint.name_word')
_IMPRINT_ROLE_WORD = ocr_texts.text('labyrinth.shop.imprint.role_word')
_IMPRINT_SELF_CHOICE = ocr_texts.text('labyrinth.shop.imprint.self_choice')
_IMPRINT_CHOICE_IMPRINT = ocr_texts.text('labyrinth.shop.imprint.choice_imprint')
_IMPRINT_ALL_CHOICE = ocr_texts.text('labyrinth.shop.imprint.all_choice')
_IMPRINT_CHOICE = ocr_texts.text('labyrinth.shop.imprint.choice')
_IMPRINT_ROLE_SUFFIX = ocr_texts.text('labyrinth.shop.imprint.role_suffix')
_IMPRINT_RANDOM_LABEL = ocr_texts.text('labyrinth.shop.imprint.random_label')
_SHOP_NO_SERIES = ocr_texts.text('labyrinth.shop.attribute.no_series')
_SHOP_SERIES_LABEL = ocr_texts.text('labyrinth.shop.series_label')
_SHOP_COST_LINE = ocr_texts.text('labyrinth.shop.cost_line')
_SHOP_REFRESH_PRICE = ocr_texts.text('labyrinth.shop.refresh.price_capture')
_ROLE_IMPRINT = ocr_texts.text('labyrinth.shop.imprint.role_line')
_RANDOM_IMPRINT = ocr_texts.text('labyrinth.shop.imprint.random_line')
_SHOP_RISK_INTERRUPTION = ocr_texts.text('labyrinth.shop.risk.interruption')
_SHOP_ROLE_CLASSES = {
    ocr_texts.text('labyrinth.shop.role.tank'): '掩护者',
    ocr_texts.text('labyrinth.shop.role.heal'): '治疗者',
    ocr_texts.text('labyrinth.shop.role.enhance'): '增幅者',
    ocr_texts.text('labyrinth.shop.role.buff'): '增益者',
    ocr_texts.text('labyrinth.shop.role.debuff'): '减益者',
    ocr_texts.text('labyrinth.shop.role.disrupt'): '妨碍者',
    ocr_texts.text('labyrinth.shop.role.attack'): '攻击者',
    ocr_texts.text('labyrinth.shop.role.pierce'): '破防者',
}


def _normalized(text):
    return normalize_shop(text)

def _integer(text):
    if type(text) is not str or not re.fullmatch(r'[0-9][0-9,， ]*',text):raise BatchStopped('shop_amount_unknown')
    value=int(re.sub('[,， ]','',text))
    if not 0<=value<=2**63-1:raise BatchStopped('shop_amount_unknown')
    return value

def _refresh_price(words):
    if len(words)!=1:return None
    match=re.fullmatch(_SHOP_REFRESH_PRICE,_normalized(words[0]['text']))
    if match is None:return None
    try:price=_integer(match[1])
    except BatchStopped:return None
    return price if price>0 else None

def refresh_quote(observation):
    """Visible refresh price for this frame; None when the label carries no number."""
    words=observation.get('words',{}).get('Refresh',())
    if type(words) not in (list,tuple) or len(words)!=1 or type(words[0]) is not dict:return None
    return _refresh_price(words)

def _refresh_within_budget(current, price, minimum_balance):
    balance = current.get('balance')
    return (current.get('refresh_allowed') is True and current.get('refresh_enabled') is not False
        and price is not None and type(balance) is int and balance - price >= minimum_balance)

def shop_pipeline():
    nodes={f'LabyShopRead_{key}':dict(recognition='OCR',expected=pattern,roi=roi,threshold=.8,
        action='DoNothing',next=[],pre_delay=0,post_delay=0) for key,(pattern,roi) in dict(_READS, QuoteBalance=_QUOTE_BALANCE_READ).items()}
    nodes[NODE]=dict(recognition='Custom',custom_recognition=NAME,roi=[0,0,1280,720],action='DoNothing',next=[],timeout=4000,pre_delay=0,post_delay=0)
    nodes[_QUOTE_PREVIEW_NODE] = dict(nodes[NODE], custom_recognition_param=dict(quote_preview=True))
    nodes['LabyShopSelectedIconCapture']=dict(recognition='Custom',custom_recognition='LabyShopSelectedIconCapture',action='DoNothing',next=[],timeout=1500,pre_delay=0,post_delay=0)
    nodes['LabyShopConfirmedIcon']=dict(recognition='Custom',custom_recognition='LabyShopSelectedIconCapture',custom_recognition_param=dict(mode='obtained'),action='DoNothing',next=[],timeout=1500,pre_delay=0,post_delay=0)
    nodes['LabyShopConfirmedIconNative']=dict(recognition='TemplateMatch',template='LabyShopSelectedIcon.png',roi=[0,0,80,80],method=5,threshold=THRESHOLD,action='DoNothing',next=[],timeout=1500,pre_delay=0,post_delay=0)
    for key,read_key in _READ_EVIDENCE.items():
        _remember_evidence('LabyShopRead_'+key,read_key)
    return nodes

def _words(detail,key,*,roi=None):
    if detail is None or detail.hit is not True:return []
    raw=detail.raw_detail
    if type(raw) is not dict:return []
    values=raw.get('filtered')
    if type(values) is not list or not 1<=len(values)<=12:return []
    if roi is None:
        roi = (_QUOTE_BALANCE_READ if key == 'QuoteBalance' else _READS[key])[1]
    out=[]
    for word in values:
        if type(word) is not dict or type(word.get('text')) is not str or not _box(word.get('box')):return []
        score=word.get('score')
        if type(score) not in (int,float):return []
        try:valid=math.isfinite(score) and .8<=score<=1
        except (ValueError,OverflowError):valid=False
        x,y,w,h=word['box']
        if not valid or not(roi[0]<=x and roi[1]<=y and x+w<=roi[0]+roi[2] and y+h<=roi[1]+roi[3]):return []
        out.append(dict(word))
    return sorted(out,key=lambda v:(v['box'][1],v['box'][0]))

def _text(words):return ''.join(w['text'] for w in words)


def _wallet_amount(words):
    if len(words) != 1:
        return None
    text = _normalized(words[0]['text'])
    if len(text) > 25 or not re.fullmatch(r'(?:[0-9]+|[0-9]{1,3}(?:,[0-9]{3})+)', text):
        return None
    try:
        return _integer(text)
    except BatchStopped:
        return None


def _wallet_crop(context, image, padding, *, enlarge):
    """Read a second geometry on the same shelf frame, keeping native score/box checks."""
    x, y, w, h = _READS['Balance'][1]
    x, y, w, h = x - padding, y - padding, w + 2 * padding, h + 2 * padding
    if image.shape[0] < y + h or image.shape[1] < x + w:
        return []
    node = 'LabyShopRead_Balance'
    if not enlarge:
        roi = [x, y, w, h]
        return _words(context.run_recognition(node, image, {node: dict(roi=roi)}),
                      'Balance', roi=roi)
    # A lone zero can be too small for the detector. Never mutate native receipts
    # when converting the enlarged crop's boxes back to screenshot coordinates.
    crop = cv2.resize(image[y:y+h, x:x+w, :3], (w*4, h*4), interpolation=cv2.INTER_CUBIC)
    roi = [0, 0, w*4, h*4]
    words = _words(context.run_recognition(node, crop, {node: dict(roi=roi)}),
                   'Balance', roi=roi)
    mapped = []
    for word in words:
        a, b, c, d = word['box']
        left, top = a // 4, b // 4
        mapped.append(dict(word, box=[x + left, y + top, (a+c+3)//4 - left, (b+d+3)//4 - top]))
    return mapped


def _verified_wallet(context, image, primary, stopped):
    """A missing read has no vote. Conflicting amounts invalidate the whole frame."""
    first = _wallet_amount(primary)
    reads = [first]
    chosen = primary
    if len(primary) > 1:
        return [], reads, 'shop_balance_conflict'
    checks = ((3, False), (6, True)) if first is not None else ((0, True), (3, True))
    for padding, enlarge in checks:
        if stopped is not None and stopped():
            return [], reads, 'stopped'
        words = _wallet_crop(context, image, padding, enlarge=enlarge)
        amount = _wallet_amount(words)
        reads.append(amount)
        if len(words) > 1 or (amount is not None and first is not None and amount != first):
            return [], reads, 'shop_balance_conflict'
        if amount is not None:
            if first is not None:
                return chosen, reads, None
            first, chosen = amount, words
    return [], reads, 'shop_balance_unconfirmed'


def _dialog_amount(words, label, *, held=False):
    labels = [word for word in words if re.fullmatch(label, _normalized(word['text'])) is not None]
    if not labels:
        return None
    if len(labels) != 1 or not _box(labels[0].get('box')):
        raise BatchStopped('shop_quote_unknown')
    x, y, width, height = labels[0]['box']
    candidates = [word for word in words if re.fullmatch(r'[0-9][0-9,，. ]*', word['text'])
                  and _box(word.get('box')) and word['box'][0] >= x + width
                  and word['box'][1] < y + height and word['box'][1] + word['box'][3] > y]
    # The refresh modal sometimes reads 5,560 as 5.560. Only the held
    # balance is checked against a known wallet. Never reinterpret the fee.
    if held and len(candidates) == 1:
        value = candidates[0]['text']
        if re.fullmatch(r'[1-9][0-9]{0,2}\.[0-9]{3}', value):
            return int(value.replace('.', ''))
    amount = _wallet_amount(candidates)
    if amount is None:
        raise BatchStopped('shop_quote_unknown')
    return amount

def refresh_dialog_balance(observation):
    if observation.get('state') != 'refresh_confirmation':
        return None
    return _dialog_amount(observation.get('words', {}).get('DialogBody', ()), _HOLD_ALPHA_PATTERN, held=True)

def _balance_pair_matches(body, gold, price, *, require_all):
    if not isinstance(body, (tuple, list)) or any(not isinstance(w, dict)
            or not isinstance(w.get('text'), str) or not _box(w.get('box')) for w in body):
        return False
    labels = [w for w in body if _normalized(w['text']) == _ALPHA_COIN
              or re.fullmatch(_HOLD_ALPHA_PATTERN, _normalized(w['text'])) is not None]
    if not labels:
        return not require_all
    if len(labels) != 1:
        return False
    x, y, width, height = labels[0]['box']
    values = sorted((w for w in body if re.fullmatch(r'[0-9][0-9,， ]*', w['text']) and w['box'][0] >= x + width
                     and w['box'][1] < y + height and w['box'][1] + w['box'][3] > y), key=lambda w: w['box'][0])
    if len(values) < 2:
        return not require_all
    if len(values) != 2 or values[0]['box'][0] + values[0]['box'][2] > values[1]['box'][0]:
        return False
    try:
        return _integer(values[0]['text']) == gold and _integer(values[1]['text']) == gold - price
    except (BatchStopped, ValueError):
        return False


def quote_preview_balance_matches(reading, gold, price):
    return _balance_pair_matches(reading.get('words', {}).get('QuoteBalance', ()), gold, price,
                                 require_all=True)


def paid_details_match(reading, quote, *, require_all=False):
    """Reject a different named purchase or debit on a visible completion receipt."""
    gold, price, name = quote.get('gold'), quote.get('price'), quote.get('name')
    if type(gold) is not int or type(price) is not int or not 0 < price <= gold or not isinstance(name, str) or not name:
        return False
    body = reading.get('words', {}).get('DialogBody', ())
    if not _balance_pair_matches(body, gold, price, require_all=require_all):
        return False
    if _dialog_conflict(reading.get('words', {})):
        return False
    purchases = [_normalized(w['text']).rstrip('。.') for w in body if _normalized(w['text']).startswith(_PURCHASED_PREFIX)]
    return not (purchases or require_all) or purchases == [_PURCHASED_PREFIX + _normalized(name)]

def _is_exit_confirmation(title, body, words):
    return (re.fullmatch(_SHOP_TITLE_EXIT, title) is not None and len(words.get('Confirm', ())) == 1
            and _SHOP_EXIT_BODY in body
            and not any(term in body for term in (_SHOP_REFRESH_WORD, _SHOP_UPDATE_WORD,
                                                  _SHOP_BUY_WORD, _SHOP_REQUIRED_LABEL)))

def confirmation_terms(observation, *, mark=None, bonus=None):
    if observation.get('state') not in ('confirmation','complete','refresh_confirmation'):raise BatchStopped('shop_quote_unknown')
    if _dialog_conflict(observation.get('words',{}), check_imprints=observation['state'] != 'refresh_confirmation'):
        raise BatchStopped('shop_quote_changed')
    words=observation.get('words',{}).get('DialogBody',[])
    body=_normalized(_text(words))
    # Native OCR word boundaries keep unrelated background digits out of prices.
    amounts=re.findall(_SHOP_COST_LINE,
        ' '.join(_normalized(word['text']) for word in words))
    # Refresh uses a required-currency row, separate from the balance below it.
    required = _dialog_amount(words, _SHOP_REQUIRED_LABEL_EXACT)
    if required is not None:
        if amounts and (len(amounts)!=1 or _integer(amounts[0])!=required):raise BatchStopped('shop_quote_unknown')
        amounts=[str(required)]
    if len(amounts)!=1:raise BatchStopped('shop_quote_unknown')
    if mark is not None:
        from .strategies import ALIASES
        # Read the series row on this frame; OCR y order can put its value before its label.
        labels=[w for w in words if _normalized(w['text'])==_SHOP_SERIES_LABEL]
        series=body.rsplit(_SHOP_SERIES_LABEL,1)[-1]
        if len(labels)==1:
            x,y,w,h=labels[0]['box']
            series=_text(sorted((v for v in words if v['box'][0]>=x+w
                and v['box'][1]<y+h and v['box'][1]+v['box'][3]>y),key=lambda v:v['box'][0]))
        actual_mark,actual_bonus,_=_attribute(series,require_current=False)
        if (actual_mark,actual_bonus)!=(ALIASES.get(mark,mark),bonus):raise BatchStopped('shop_quote_changed')
    return body,_integer(amounts[0])

def _quote_readable(value):
    if len(value['words'].get('Confirm',()))!=1:return False
    try:confirmation_terms(value)
    except BatchStopped as error:
        if error.args not in (('shop_quote_unknown',),('shop_amount_unknown',)):raise
        return False
    return True


_DIALOG_IMPRINT = re.compile(rf'{_IMPRINT_ALL_CHOICE}|{_ROLE_IMPRINT}|{_RANDOM_IMPRINT}')
_DIALOG_INTERRUPTION = re.compile(_SHOP_RISK_INTERRUPTION)


def _dialog_conflict(words, *, check_imprints=True):
    """Veto mixed evidence on the existing frame. A bare 6002 can be a balance."""
    body = _normalized(_text(words.get('DialogBody', ())))
    if _DIALOG_INTERRUPTION.search(_normalized(_text(words.get('DialogTitle', ()))) + body):
        return True
    if not check_imprints or _IMPRINT_MARKER_CHAR not in body:
        return False
    # Only complete labels count. Match groups encode the role and random/choice
    # form. These extra spellings can veto a purchase but cannot authorize one.
    text = body.translate(_DIALOG_CHARS).replace(_IMPRINT_SELF_CHOICE, _IMPRINT_CHOICE_IMPRINT)
    return len({m.groups() for m in _DIALOG_IMPRINT.finditer(text)}) > 1


def imprint_identity(text):
    # Fixed upstream exact shop title classification; coarse labels never authorize spending.
    value=_normalized(text).translate(_IMPRINT_CHARS)
    if value==_IMPRINT_ALL_CHOICE:return dict(imprint_label=_IMPRINT_ALL_CHOICE,choice_imprint=True,role_class=None)
    roles=_SHOP_ROLE_CLASSES
    match=re.fullmatch(_ROLE_IMPRINT,value)
    if match:return dict(imprint_label=match[1]+_IMPRINT_ROLE_SUFFIX,choice_imprint=match[2]==_IMPRINT_CHOICE,role_class=roles[match[1]])
    match=re.fullmatch(_RANDOM_IMPRINT,value)
    if match:return dict(imprint_label=_IMPRINT_RANDOM_LABEL,choice_imprint=match[1]==_IMPRINT_CHOICE,role_class=None)
    return None

def _item_identity(observation,name,kind=None,*,expected_catalog_id=None):
    if _dialog_conflict(observation.get('words',{})):raise BatchStopped('shop_quote_changed')
    words=observation.get('words',{}).get('DialogBody',[])
    if kind=='relic':
        catalog=observation.get('dialog_catalog')
        if type(catalog) is dict and type(catalog.get('id')) is int and expected_catalog_id is not None:
            # A trusted same-frame catalog id is never downgraded: when the
            # persisted intent already has one, a different id is a changed
            # quote, not "no static identity". Letting the captured icon or the
            # text fallback decide would spend run coins on a dialog whose own
            # icon names another relic (same price, same series). Only a frame
            # without a trusted catalog result keeps the legacy paths.
            if catalog['id']!=expected_catalog_id:raise BatchStopped('shop_quote_changed')
            return 'native_observed_catalog'
    if kind=='relic' and observation.get('selected_icon_verified') is True:return 'native_observed_icon'
    if _normalized(name) in _normalized(_text(words)):return 'exact_ocr'
    if kind=='role_imprint':
        expected=imprint_identity(name)
        if expected is not None and any(imprint_identity(_normalized(w['text']).removeprefix(_PURCHASED_PREFIX).rstrip('。.'))==expected for w in words):
            return 'imprint_semantics'
    raise BatchStopped('shop_quote_changed')


def _identity_satisfies_quote(identity, expected):
    if expected == 'native_observed_catalog':
        return identity == expected
    if expected == 'native_observed_icon':
        return identity in ('native_observed_icon', 'native_observed_catalog')
    return True


def calibrated_stacks(stacks,items):
    actual={}
    for item in items:
        if item.get('kind')!='relic':continue
        relic=item['relic'];mark=relic.mark;value=item['current_stacks']
        if mark in actual and actual[mark]!=value:raise BatchStopped('relic_stacks_conflicting')
        actual[mark]=value
    if stacks is None:return None
    return dict(stacks,**actual)

def parse_shop_inventory(words,buttons):
    if len(words.get('Currency',[]))!=1 or re.fullmatch(_HOLD_ALPHA_PATTERN,_text(words['Currency'])) is None or len(words.get('Balance',[]))!=1:raise BatchStopped('shop_currency_unknown')
    balance=_integer(_text(words['Balance']));items=[]
    for slot in range(3):
        # NEW is a card badge, absent from confirmation and acquisition names.
        name=_text(words.get(f'Name{slot}',[])).removeprefix('NEW').strip()
        price_words=words.get(f'Price{slot}',[]);button=buttons.get(slot)
        if not name or len(name)>48 or len(price_words)!=1 or button is None or button.get('sold'):continue
        price=_integer(_text(price_words))
        if price<=0:continue
        identifier='visible-shop-item:'+sha256(name.encode('utf-8')).hexdigest()[:16]
        common=dict(slot=slot,name=name,currency='run_coins',price=price,balance=balance,
            verified=True,purchasable=button['enabled'] and price<=balance,box=button['box'])
        imprint=imprint_identity(name)
        if imprint is not None:
            items.append(dict(common,kind='role_imprint',item_id=identifier,**imprint));continue
        if _IMPRINT_NAME_WORD in name or _IMPRINT_ROLE_WORD in name:continue
        try:mark,bonus,current=_attribute(tuple(Word(w['text'],tuple(w['box']),w['score'])
            for w in sorted(words.get(f'Attribute{slot}',[]),key=lambda w:w['box'][0])))
        except BatchStopped:continue
        items.append(dict(common,kind='relic',current_stacks=current,relic=Relic(identifier,mark,bonus)))
    return balance,items

def _stock_state(words,buttons,items):
    known={item['slot']:item for item in items};unknown=False;available=False
    for slot in range(3):
        button=buttons.get(slot)
        if button is None:unknown=True;continue
        if not button['enabled']:continue
        item=known.get(slot)
        name=_text(words.get(f'Name{slot}',[]))
        if item is not None and item['kind'] == 'role_imprint':
            continue
        imprint = imprint_identity(name)
        if imprint is not None:
            # A bright random card with a missing price cannot authorize
            # refreshing away the shelf. A choice card is always excluded.
            unknown |= not imprint['choice_imprint']
            continue
        # An incomplete imprint can still be worth buying even without a series.
        if (item is None and name.strip() and _IMPRINT_NAME_WORD not in name and _IMPRINT_ROLE_WORD not in name
                and _text(words.get(f'Attribute{slot}',[]))==_SHOP_NO_SERIES):continue
        if item is not None:available=True
        else:unknown=True
    return 'unknown' if unknown else 'ready' if available else 'exhausted'


def needs_lower_row(items):
    # Three confirmed imprint cards mean the entire imprint row has
    # compacted to the top; only sold cards remain below.
    return len(items) != 3 or not all(i.get('verified') is True and i.get('kind') == 'role_imprint'
                                      for i in items)


def _verified_offers(items, balance, collected, seen_names, allow_imprints, viewport):
    offers = []
    for item in items:
        if (item.get('verified') is not True or item.get('currency') != 'run_coins'
                or type(item.get('slot')) is not int or not 0 <= item['slot'] < 3
                or type(item.get('price')) is not int or not 0 < item['price'] <= balance
                or item.get('purchasable') is not True):
            continue
        if item['kind'] == 'relic':
            relic = item['relic']
            if (viewport != 'bottom' and relic.recognized and relic.mark in MARKS
                    and offer_tier(item) and item.get('catalog_id') not in collected
                    and relic.relic_id not in seen_names):
                offers.append(item)
        elif (item['kind'] == 'role_imprint' and allow_imprints is True
                and item.get('choice_imprint') is False and item.get('item_id')):
            identity = imprint_identity(item['name'])
            if identity and identity['choice_imprint'] is False:
                offers.append(item)
    return offers


def _verified_shop_balance(reading):
    amount = reading.get('balance')
    reads = reading.get('balance_reads') or ()
    return (reading.get('state') == 'shop' and reading.get('same_frame') is True
            and type(amount) is int and amount >= 0 and isinstance(reads, (tuple, list))
            and sum(type(n) is int and n == amount for n in reads) >= 2
            and all(n is None or type(n) is int and n == amount for n in reads))


def _top_shelf(reading):
    """Compare the physical slots, ignoring OCR confidence and icon match scores."""
    if (reading.get('source') != 'maa' or reading.get('status') != 'observed'
            or reading.get('stock_state') not in ('ready', 'exhausted')
            or not _verified_shop_balance(reading)):
        return None
    buttons, items = reading.get('buttons'), reading.get('items')
    if not isinstance(buttons, dict) or len(buttons) != 3 or not isinstance(items, list):
        return None
    identity, boxes = [], []
    cards = {}
    for item in items:
        slot = item.get('slot')
        if (type(slot) is not int or slot not in range(3) or slot in cards
                or item.get('balance') != reading['balance'] or item.get('verified') is not True):
            return None
        cards[slot] = item
    for slot in range(3):
        button = buttons.get(str(slot), buttons.get(slot))
        if not isinstance(button, dict) or type(button.get('enabled')) is not bool:
            return None
        item = cards.get(slot)
        if button.get('sold'):
            if button['enabled'] or item is not None:
                return None
            identity.append('sold')
            continue
        box = button.get('box')
        if not _box(box) or (item is not None and item.get('box') != box):
            return None
        # Disabled controls and special cards without a series can have no offer.
        facts = {k: v for k, v in (item or {}).items() if k not in ('box', 'catalog_match')}
        identity.append((button['enabled'], facts))
        boxes.extend(box)
    return (reading['stock_state'], identity), boxes


def _bottom_imprint_row(reading):
    """Bind all three slots, including sold seals. Only the button boxes may move."""
    if (not isinstance(reading, dict) or reading.get('source') != 'maa' or reading.get('status') != 'observed'
            or reading.get('viewport') != 'bottom' or reading.get('stock_state') != 'exhausted'
            or not _verified_shop_balance(reading)):
        return None
    items, buttons = reading.get('items'), reading.get('buttons')
    if not isinstance(items, list) or not isinstance(buttons, dict) or len(buttons) != 3:
        return None
    cards = {}
    for item in items:
        if not isinstance(item, dict):
            return None
        slot, box = item.get('slot'), item.get('box')
        if (type(slot) is not int or slot not in range(3) or slot in cards or not _box(box)
                or item.get('kind') != 'role_imprint' or item.get('verified') is not True
                or item.get('currency') != 'run_coins' or item.get('balance') != reading['balance']
                or not item.get('item_id') or type(item.get('price')) is not int or item['price'] <= 0
                or not isinstance(item.get('name'), str)):
            return None
        identity = imprint_identity(item['name'])
        x, _, width, _ = _READS[f'Buy{slot}'][1]
        if (not identity or any(item.get(k) != v for k, v in identity.items())
                or not (x <= box[0] and box[0] + box[2] <= x + width
                        and 476 <= box[1] and box[1] + box[3] <= 579)):
            return None
        cards[slot] = item
    for slot in range(3):
        # The native JSON round trip stringifies numeric keys.
        button = buttons.get(str(slot), buttons.get(slot))
        if not isinstance(button, dict) or type(button.get('enabled')) is not bool:
            return None
        item = cards.get(slot)
        if item is None:
            if button.get('sold') is not True or button['enabled']:
                return None
        elif (button.get('sold') or button.get('box') != item['box']
              or item.get('purchasable') is not (button['enabled'] and item['price'] <= reading['balance'])):
            return None
    return cards


def _remaining_imprints(lower, upper):
    """After an upper sale, verify the exact card that moved up. Hints only."""
    if lower is None or upper.get('viewport') != 'top' or not _verified_shop_balance(upper):
        return None
    if not lower:
        return () if len(upper['items']) < 3 else None
    moved = next((i for i in upper['items'] if i.get('slot') == 2), None)
    if (not moved or moved.get('verified') is not True or moved.get('kind') != 'role_imprint'
            or any(moved.get(k) != lower[0][k] for k in ('item_id', 'name', 'price', 'currency'))):
        return None
    # Slot positions are local to each row. Re-read the lower row before a
    # purchase there, even if a previous quote still wins the comparison.
    return tuple(dict(card, slot=i) for i, card in enumerate(lower[1:]))


def _proposal_recognition_missed(error):
    cause = error.__cause__
    if error.args != ('native_input_not_sent',) or not isinstance(cause, native.NativeInputNotSent):
        return False
    receipt = cause.receipt
    proof = receipt.get('native_evidence')
    nodes = receipt.get('nodes')
    return (receipt.get('input_execution') == 'not_sent'
            and receipt.get('native_ok') is False and receipt.get('tasker_inited') is True
            and type(receipt.get('task_id')) is int and receipt['task_id'] > 0
            and isinstance(nodes, list) and all(isinstance(n, dict) and n.get('action') is None for n in nodes)
            and receipt.get('pre_input_validation_failed') is not True
            and isinstance(proof, dict) and proof.get('entry') == 'LabyShopActionOnce'
            and all(proof.get(k) is True for k in ('started', 'finished', 'failed', 'recognition_failed'))
            and proof.get('action_started') is False)


class ShopRecognition(CustomRecognition):
    def __init__(self,stopped=None,*,icon_capture=None,catalog=None):
        super().__init__();self.stopped=stopped;self.icon_capture=icon_capture;self.catalog=catalog
    def _identify_shelf(self,items,image):
        """Attach the trusted static relic identity to every shelf card.

        A trusted icon whose catalog mark/bonus contradicts the same-frame
        attribute line returns the conflict reason instead of letting a wrong
        stack fact reach the strategy; an untrusted icon or an absent pack keeps
        the OCR text path unchanged.
        """
        for item in items:
            if item['kind']!='relic':continue
            match=self.catalog.match(image,SHOP_ICON_ROIS[item['slot']])
            facts=match.facts
            if match.trusted is not True or facts is None:continue
            if (facts.mark is not None
                    and (facts.mark!=item['relic'].mark or facts.bonus!=item['relic'].bonus)):
                return 'shop_relic_identity_conflict'
            item['catalog_id']=facts.id
            item['catalog_name']=facts.name
            item['rarity']=facts.rarity
            item['identity_source']='static_icon'
            item['catalog_match']=dict(score=round(float(match.score),4),
                rival=round(float(match.rival),4),margin=round(float(match.margin),4))
        return None
    def analyze(self,context,argv):
        if self.stopped is not None and self.stopped():return self.AnalyzeResult(None,dict(status='unknown',reason='stopped'))
        context = same_frame_context(context, argv.image)
        connection=_primitive(context.run_recognition('HomeDataConnection',argv.image),'DATA_CONNECTION')
        if connection is not None and connection['score']>=.8:
            return self.AnalyzeResult(None,dict(status='unknown',reason='shop_connecting'))
        def read(key):
            return _words(context.run_recognition('LabyShopRead_'+key,argv.image),key)
        # Skip the large dialog text only when both possible dialog
        # indicators are clean misses. A failed probe still needs a full read.
        title_probe = context.run_recognition('LabyShopRead_DialogTitle', argv.image)
        words = {'DialogTitle': _words(title_probe, 'DialogTitle')}
        skip_body = False
        if _complete_ocr_miss(title_probe):
            confirm_probe = context.run_recognition('LabyShopRead_Confirm', argv.image)
            skip_body = _complete_ocr_miss(confirm_probe)
            words['DialogBody'] = [] if skip_body else read('DialogBody')
            words['Confirm'] = _words(confirm_probe, 'Confirm')
        else:
            words['DialogBody'] = read('DialogBody')
            words['Confirm'] = read('Confirm')
        title=_text(words['DialogTitle'])
        body=_normalized(_text(words['DialogBody']))
        refresh_title=(re.fullmatch(_SHOP_TITLE_REFRESH,title) is not None
            or re.fullmatch(_SHOP_CONFIRM_PATTERN,title) is not None)
        refresh_dialog=refresh_title and (_SHOP_UPDATE_WORD in body or _SHOP_REFRESH_WORD in body)
        state='refresh_confirmation' if refresh_dialog else 'complete' if re.fullmatch(_SHOP_TITLE_COMPLETE,title) is not None else 'confirmation' if re.fullmatch(_SHOP_TITLE_PURCHASE_CONFIRM,title) is not None else 'shop'
        if _dialog_conflict(words, check_imprints=state in ('confirmation', 'complete')):
            return self.AnalyzeResult(None,dict(status='unknown',reason='shop_dialog_conflict',words=words))
        if state == 'shop' and _is_exit_confirmation(title, body, words):
            state = 'exit_confirmation'
        if state=='shop' and (words['DialogTitle'] or words['Confirm']):
            return self.AnalyzeResult(None,dict(status='unknown',reason='shop_dialog_incomplete',words=words))
        param=json.loads(argv.custom_recognition_param or '{}')
        guard=param if type(param) is dict else {}
        if state == 'confirmation' and guard.get('quote_preview') is True:
            words['QuoteBalance'] = read('QuoteBalance')
        dialog_evidence={}
        if state=='confirmation' and self.icon_capture is not None and self.icon_capture.icon is not None:
            match=context.run_recognition('LabyShopConfirmedIcon',argv.image)
            dialog_evidence['selected_icon_verified']=match is not None and match.hit is True
        if state=='confirmation' and self.catalog is not None:
            match=self.catalog.match(argv.image,SHOP_DIALOG_ICON_ROI);facts=match.facts
            if match.trusted is True and facts is not None:
                dialog_evidence['dialog_catalog']=dict(id=facts.id,name=facts.name,mark=facts.mark,bonus=facts.bonus,
                    score=round(float(match.score),4),margin=round(float(match.margin),4))
        qualified_modal = state == 'exit_confirmation'
        if (state in ('confirmation','complete') and len(words['DialogTitle'])==1
                and len(words['Confirm'])==1 and _SHOP_BUY_WORD in body and (_PURCHASED_PREFIX in body)==(state=='complete')
                and guard.get('state',state)==state and _SHOP_REFRESH_SHOP not in body and _SHOP_UPDATE_SHOP not in body):
            try:
                _,amount=confirmation_terms(dict(state=state,words=words),mark=guard.get('mark'),bonus=guard.get('bonus'))
                catalog=dialog_evidence.get('dialog_catalog',{})
                qualified_modal=(guard.get('price',amount) in (None,amount)
                    and (not catalog or guard.get('catalog_id') in (None,catalog['id'])))
            except BatchStopped:
                pass
        viewport = 'absent'
        offsets, sold = {}, set()
        if state == 'shop':
            viewport = shop_scroll_position(argv.image)
            if viewport == 'bottom':
                offsets = lower_row_offsets(argv.image)
                sold = lower_sold_slots(argv.image)
            elif viewport == 'top':
                sold = top_sold_slots(argv.image)
        if not qualified_modal:
            for key in _READS:
                if key in words:
                    continue
                if viewport == 'bottom' and key[-1].isdigit():
                    # A lower card must have a complete, individually located
                    # Buy control. Never read a cropped title as a quote.
                    dy = offsets.get(int(key[-1]))
                    if dy is None or key.startswith('Attribute'):
                        words[key] = []
                        continue
                    node = 'LabyShopRead_' + key
                    roi = list(_READS[key][1])
                    roi[1] += dy
                    words[key] = _words(context.run_recognition(node, argv.image, {node: dict(roi=roi)}),
                                        key, roi=roi)
                else:
                    words[key] = read(key)
        if state == 'shop' and re.fullmatch(_HOLD_ALPHA_PATTERN, _text(words['Currency'])) is not None:
            words['Balance'], reads, reason = _verified_wallet(
                context, argv.image, words['Balance'], self.stopped)
            dialog_evidence['balance_reads'] = reads
            if reason:
                return self.AnalyzeResult(None, dict(status='unknown', state=state, reason=reason,
                    words=words, balance_reads=reads, refresh_allowed=False))
        buttons={}
        for slot,x in enumerate(X):
            if slot in sold:
                buttons[slot] = dict(enabled=False, sold=True)
                continue
            if len(words.get(f'Buy{slot}',()))!=1:continue
            # Ported fixed button luma evidence; never equated with probability.
            roi=[x+177,320+offsets.get(slot,0),195,61];a,b,w,h=roi;pixels=argv.image[b:b+h,a:a+w,:3]
            luma=float(np.mean(pixels[:,:,0]*.114+pixels[:,:,1]*.587+pixels[:,:,2]*.299))
            buttons[slot]=dict(box=words[f'Buy{slot}'][0]['box'],enabled=luma>=145,luma=luma)
        # The price grows per refresh (live frames: 300 then 600), never a fixed coin amount.
        refresh_price=refresh_quote(dict(words=words))
        try:balance=_integer(_text(words['Balance'])) if len(words.get('Balance',[]))==1 else None
        except BatchStopped:balance=None
        # The button keeps its label/price when it is no longer actionable, so the
        # inner-luma evidence is required in addition to OCR and balance. A frame
        # that does not cover the fixed geometry keeps the legacy OCR-only result.
        evidence=refresh_enabled_evidence(argv.image) if state=='shop' else None
        refresh_enabled=None if evidence is None else evidence>=MIN_ENABLED_BUTTON_EVIDENCE
        refresh_allowed=(refresh_price is not None and balance is not None
            and balance>=refresh_price and refresh_enabled is not False)
        refresh_known=(refresh_price is not None and balance is not None or balance==0
            or refresh_enabled is False)
        payload=dict(state=state,words=words,buttons=buttons,same_frame=True,source='maa',
            refresh_allowed=bool(refresh_allowed),refresh_price=refresh_price,refresh_known=bool(refresh_known),
            refresh_enabled=refresh_enabled,
            refresh_enabled_evidence=None if evidence is None else round(evidence,4))
        if skip_body:
            payload['dialog_body_skipped'] = True
        if state=='shop':
            try:
                balance,items=parse_shop_inventory(words,buttons)
                if viewport == 'bottom':
                    items = [i for i in items if i['kind'] == 'role_imprint']
                    recognized = {i['slot'] for i in items}
                    uncertain = any(s not in buttons or (buttons[s]['enabled'] and s not in recognized)
                                    for s in range(3))
                    payload['stock_state'] = 'unknown' if uncertain else 'exhausted'
                else:
                    if self.catalog is not None:
                        conflict=self._identify_shelf(items,argv.image)
                        if conflict is not None:return self.AnalyzeResult(None,dict(payload,status='unknown',reason=conflict))
                    for item in items:
                        if item['kind'] == 'relic' and 'rarity' not in item:
                            relic = item['relic']
                            tier = exact_relic_rarity(item['name'], relic.mark, relic.bonus)
                            if tier is not None:
                                item['rarity'] = tier
                    payload['stock_state']=_stock_state(words,buttons,items)
                payload['viewport'] = viewport
                if guard.get('viewport') is not None and guard['viewport'] != viewport:
                    self.proposal_miss = '货架位置变化'
                    return self.AnalyzeResult(None, payload)
                payload.update(balance=balance,items=[dict(i,relic=dict(relic_id=i['relic'].relic_id,mark=i['relic'].mark,bonus=i['relic'].bonus,recognized=True)) if i['kind']=='relic' else i for i in items])
            except BatchStopped:return self.AnalyzeResult(None,dict(payload,status='unknown'))
        elif not words.get('Confirm') or not words.get('DialogBody'):return self.AnalyzeResult(None,dict(payload,status='unknown'))
        payload.update(dialog_evidence)
        if type(param) is dict:
            if param.get('state') and param['state']!=state:return self.AnalyzeResult(None,payload)
            # Re-check the last frame before an input. A partial row may
            # permit a non-spending scroll, never a purchase or a refresh.
            if param.get('refresh_balance') is not None and (
                    state != 'shop' or viewport not in ('top', 'absent')
                    or payload.get('stock_state') == 'unknown' or not payload['refresh_allowed']
                    or balance != param['refresh_balance'] or refresh_price != param.get('price')):
                return self.AnalyzeResult(None,payload)
            if param.get('purchase_balance') is not None and (
                    state != 'shop' or balance != param['purchase_balance']):
                self.proposal_miss = '页面或余额变化'
                return self.AnalyzeResult(None,payload)
            if param.get('dialog_balance') is not None:
                try: current_balance = refresh_dialog_balance(payload)
                except BatchStopped: return self.AnalyzeResult(None,payload)
                if current_balance != param['dialog_balance'] or len(words['Confirm']) != 1:
                    return self.AnalyzeResult(None,payload)
            if param.get('paid_quote') is not None:
                if state != 'complete' or len(words['Confirm']) != 1 or not paid_details_match(
                        payload, param['paid_quote'], require_all=param.get('full_receipt') is True):
                    return self.AnalyzeResult(None,payload)
            if state!='shop' and (param.get('price') is not None or param.get('mark') is not None):
                try:_,price=confirmation_terms(payload,mark=param.get('mark'),bonus=param.get('bonus'))
                except BatchStopped:return self.AnalyzeResult(None,payload)
                if param.get('price') is not None and price!=param['price']:return self.AnalyzeResult(None,payload)
            if param.get('name'):
                if state=='shop':
                    item=next((i for i in payload.get('items',()) if i['slot']==param.get('slot')),None)
                    wanted = param.get('purchase_box')
                    if item is None or not item['purchasable']:
                        miss = '该格缺失或不可购买'
                    elif item['name'] != param['name']:
                        miss = '商品名不一致'
                    elif viewport in ('middle', 'unknown') or payload.get('stock_state') == 'unknown':
                        miss = '货架未读全'
                    elif wanted is not None and any(abs(a-b)>5 for a,b in zip(item['box'], wanted)):
                        delta = max(abs(a-b) for a,b in zip(item['box'], wanted))
                        miss = f"按钮偏差 {delta} 像素，当前框 {item['box']}"
                    elif param.get('price') is not None and item['price'] != param['price']:
                        miss = '价格变化'
                    else:
                        miss = None
                    if miss:
                        self.proposal_miss = miss
                        return self.AnalyzeResult(None,payload)
                else:
                    kind='relic' if param.get('mark') is not None else 'role_imprint' if imprint_identity(param['name']) else None
                    expected=param.get('identity_method')
                    try:identity=_item_identity(payload,param['name'],kind,expected_catalog_id=param.get('catalog_id'))
                    except BatchStopped:return self.AnalyzeResult(None,payload)
                    if not _identity_satisfies_quote(identity, expected):
                        return self.AnalyzeResult(None, payload)
            if state=='shop' and param.get('state')=='shop' and self.icon_capture is not None:
                # A new proposal/refresh cannot inherit a previous item's template.
                self.icon_capture.icon=None
                if param.get('name') and item['kind']=='relic':
                    captured=context.run_recognition('LabyShopSelectedIconCapture',argv.image)
                    if captured is None or not captured.hit:
                        self.proposal_miss = '未能截取遗物图标'
                        return self.AnalyzeResult(None,payload)
        return self.AnalyzeResult([0,0,1280,720],dict(payload,status='observed'))

def _readback(receipt, entry=NODE):
    if receipt.get('native_ok') is not True or receipt.get('tasker_inited') is not True or type(receipt.get('task_id')) is not int:raise BatchStopped('shop_readback_unknown')
    nodes=receipt.get('nodes');node=next((n for n in nodes or [] if n.get('name')==entry and n.get('completed') is True),None)
    raw=node.get('recognition') if node else None
    if type(raw) is not dict or set(raw)!={'all','filtered','best'} or type(raw['filtered']) is not list or len(raw['filtered'])!=1 or raw['all']!=raw['filtered'] or raw['best']!=raw['filtered'][0]:raise BatchStopped('shop_readback_unknown')
    value=raw['best'].get('detail')
    if type(value) is not dict or value.get('status')!='observed' or value.get('same_frame') is not True:raise BatchStopped('shop_readback_unknown')
    return value

def _report_read_stall(expected,reason,started,observations,stalls,error,retry):
    detail=native.stall_transcript(error)
    player_log.text(f'黎明界商店页面读回失败（{reason}）：阶段=单帧取图超时，'
        f'等待页={expected}，已用时={native.active_now()-started:.1f} 秒，'
        f'已完成观察={observations}，单帧超时={stalls} 次'
        +(f'，{detail}' if detail else '')+('，将重读一帧' if retry else '，不再重读'))

class MaaShop:
    def __init__(self,tasker,stamp,*,timings=None):
        self.tasker=tasker;self.stamp=stamp;self.timings=timings or Timings();self.blocked=False;self.pending=None;self.spent=set()
        resource=runtime_resource(tasker)
        self.catalog=relic_catalog(tasker)
        self.observer=getattr(resource,'_labyrinth_shop_observer',None)
        if self.observer is None:
            icon=RelicIconCapture(icon_rois=SHOP_ICON_ROIS,image_name='LabyShopSelectedIcon.png',
                match_node='LabyShopConfirmedIconNative',match_roi=SHOP_DIALOG_ICON_ROI)
            self.observer=ShopRecognition(icon_capture=icon,catalog=self.catalog)
            if (not resource.override_pipeline(shop_pipeline()) or not resource.register_custom_recognition(NAME,self.observer)
                or not resource.register_custom_recognition('LabyShopSelectedIconCapture',icon)):raise BatchStopped('shop_install_failed')
            resource._labyrinth_shop_observer=self.observer
        self.observer.catalog=self.catalog
        self.scene=MaaSceneRuntime(tasker,stamp,timings=self.timings)

    def _capture(self):
        with self.timings.measure('page_wait'):receipt=native.run(self.tasker,NODE)
        return _readback(receipt),receipt

    def _capture_quote_preview(self):
        with self.timings.measure('page_wait'):
            receipt = native.run(self.tasker, _QUOTE_PREVIEW_NODE)
        return _readback(receipt, _QUOTE_PREVIEW_NODE), receipt

    def _capture_bounded(self,budget):
        """One read capped to ``budget``; a stalled native wait is re-raised.

        Unlike ``_capture_once`` (optional refresh transition), a required shop read
        must keep ``native_task``/``native_stop`` so the caller can tell a stopped,
        idle owner (one safe read-only retry) from a quarantined one. An unreadable
        frame stays the legacy ``(None, None)``.
        """
        with native.bounded(budget):
            try:return self._capture()
            except BatchStopped as error:
                if error.args!=('shop_readback_unknown',):raise
                return None,None

    def _wait_state(self,batch,expected,*,accept=None,reason='shop_readback_unknown',on_gap=None):
        from .autoplay import _poll_pause
        deadline=min(native.RUN_DEADLINE.get(),native.active_now()+30)
        token=native.RUN_DEADLINE.set(deadline)
        started=native.active_now();observations=0;stalls=0
        try:
            while True:
                batch.checkpoint()
                checked=native.active_now()
                if checked>=deadline:raise BatchStopped(reason)
                observed = False
                try:current,receipt=self._capture_bounded(min(SHOP_READ_BUDGET,deadline-checked))
                except BatchStopped as error:
                    if error.args!=('shop_readback_unknown',):raise
                except RuntimeError as error:
                    if not native.wait_timeout(error):raise
                    stalls+=1
                    # Only a dispatch that stopped and proved its owner idle is safe to
                    # follow with one fresh read-only frame; a quarantined owner is not.
                    retry=stalls<=SHOP_READ_STALL_RETRIES and native.retry_after_stall(error,self.tasker)
                    _report_read_stall(expected,reason,started,observations,stalls,error,retry)
                    if not retry:
                        batch.checkpoint();raise BatchStopped(reason) from error
                else:
                    if current is not None:
                        batch.checkpoint();observations+=1
                        if native.active_now()<deadline and current['state']==expected:
                            if accept is None or accept(current):
                                return current,receipt
                            observed = True
                if not observed and on_gap is not None:
                    on_gap()
                _poll_pause(self.tasker,batch,'LabyShopPollSpacing',reason)
        except RuntimeError as error:
            if not native.wait_timeout(error):raise
            batch.checkpoint();raise BatchStopped(reason) from error
        finally:native.RUN_DEADLINE.reset(token)

    def _probe_state(self,batch,expected,*,budget=REFRESH_CONFIRM_BUDGET):
        """Bounded inspection that returns None instead of a fatal readback error.

        Used only for the optional refresh transition: "the expected dialog never
        appeared" is a business result the caller classifies, not an unknown page.
        """
        from .autoplay import _poll_pause
        deadline=min(native.RUN_DEADLINE.get(),native.active_now()+budget)
        token=native.RUN_DEADLINE.set(deadline)
        try:
            while True:
                batch.checkpoint()
                if native.active_now()>=deadline:return None,None
                try:current,receipt=self._capture()
                except BatchStopped as error:
                    if error.args!=('shop_readback_unknown',):raise
                else:
                    batch.checkpoint()
                    if native.active_now()<deadline and current.get('state')==expected:return current,receipt
                _poll_pause(self.tasker,batch,'LabyShopPollSpacing','shop_readback_unknown')
        except RuntimeError as error:
            if not native.wait_timeout(error):raise
            batch.checkpoint();return None,None
        finally:native.RUN_DEADLINE.reset(token)

    def _capture_once(self,batch,*,budget=REFRESH_LATE_BUDGET):
        """One bounded read for post-click classification; None when unreadable."""
        token=native.RUN_DEADLINE.set(min(native.RUN_DEADLINE.get(),native.active_now()+budget))
        try:return self._capture()
        except BatchStopped as error:
            if error.args!=('shop_readback_unknown',):raise
            return None,None
        except RuntimeError as error:
            if not native.wait_timeout(error):raise
            batch.checkpoint();return None,None
        finally:native.RUN_DEADLINE.reset(token)

    def _input(self,state,box,*,name=None,price=None,mark=None,bonus=None,identity_method=None,catalog_id=None,refresh_balance=None,dialog_balance=None,paid_quote=None,full_receipt=False,purchase_balance=None):
        if not _box(box):raise native.NativeInputNotSent(dict(input_execution='not_sent',pre_input_validation_failed=True,reason='shop_input_unknown'))
        if state=='shop':
            slots=[i for i in range(3) if _box(box) and box[0]>=_READS[f'Buy{i}'][1][0] and box[0]+box[2]<=_READS[f'Buy{i}'][1][0]+_READS[f'Buy{i}'][1][2]]
            if len(slots)!=1:raise native.NativeInputNotSent(dict(input_execution='not_sent',pre_input_validation_failed=True,reason='shop_input_unknown'))
            roi=list(_READS[f'Buy{slots[0]}'][1])
            lower = 476 <= box[1] and box[1] + box[3] <= 579
            if lower:
                if not imprint_identity(name or '') or imprint_identity(name)['choice_imprint']:
                    raise native.NativeInputNotSent(dict(input_execution='not_sent', reason='shop_input_unknown'))
                # Match the shelf reader's button-sized OCR window. Keep the
                # final same-frame title, wallet, price and 5px box checks.
                roi[1] = max(476, min(579 - roi[3], box[1] + box[3] // 2 - roi[3] // 2))
            if not (roi[1] <= box[1] and box[1]+box[3] <= roi[1]+roi[3]):
                raise native.NativeInputNotSent(dict(input_execution='not_sent', reason='shop_input_unknown'))
        elif state=='refresh':roi=_READS['Refresh'][1]
        else:roi=_READS['Confirm'][1]
        guard = dict(state='shop' if state=='refresh' else state, slot=slots[0] if state=='shop' else None,
            name=name, price=price, mark=mark, bonus=bonus, identity_method=identity_method,
            catalog_id=catalog_id, refresh_balance=refresh_balance, dialog_balance=dialog_balance,
            purchase_balance=purchase_balance)
        if state == 'shop':
            guard['purchase_box'] = list(box)
            if lower:
                guard['viewport'] = 'bottom'
        if paid_quote is not None:
            guard.update(paid_quote=paid_quote, full_receipt=full_receipt)
        nodes={'LabyShopActionControl':dict(recognition='OCR',expected=ocr_texts.text('common.buy') if state=='shop' else _READS['Refresh'][0] if state=='refresh' else ocr_texts.text('common.confirm'),roi=roi,threshold=.8,action='DoNothing',next=[]),
          'LabyShopActionGuard':dict(recognition='Custom',custom_recognition=NAME,custom_recognition_param=guard,roi=[0,0,1280,720],action='DoNothing',next=[]),
          'LabyShopActionOnce':dict(recognition='And',all_of=['LabyShopActionControl','LabyShopActionGuard'],action='Click',target=True,max_hit=1,next=[],timeout=3000,pre_delay=0,post_delay=0)}
        _remember_evidence('LabyShopActionControl',
            'common.buy' if state=='shop' else 'labyrinth.shop.refresh_line' if state=='refresh' else 'common.confirm')
        if state=='shop':nodes['LabyShopSelectedIconCapture']=dict(custom_recognition_param=dict(slot=slots[0]))
        if not self.tasker.resource.override_pipeline(nodes):raise native.NativeInputNotSent(dict(input_execution='not_sent',pre_input_validation_failed=True,reason='shop_input_unknown'))
        with self.timings.measure('page_wait'):receipt=native.run(self.tasker,'LabyShopActionOnce',reset_hits=('LabyShopActionOnce',))
        node=next((n for n in receipt.get('nodes',[]) if n.get('name')=='LabyShopActionOnce' and n.get('completed') is True),None)
        if receipt.get('native_ok') is not True or node is None or node.get('action',{}).get('success') is not True:raise BatchStopped('shop_input_unknown')
        return receipt

    def _scroll(self, current, target):
        """One non-purchase swipe, bound to the same shop, wallet and scroll endpoint."""
        source = {'top': 'bottom', 'bottom': 'top'}.get(target)
        gold = current.get('balance')
        if (not source or current.get('viewport') != source or current.get('state') != 'shop'
                or current.get('same_frame') is not True or type(gold) is not int or gold < 0):
            raise native.NativeInputNotSent(dict(input_execution='not_sent',
                pre_input_validation_failed=True, reason='shop_scroll_unbound'))
        begin, end = (541, 183) if target == 'bottom' else (183, 541)
        node = 'LabyShopScrollOnce'
        # Drag on the content, away from purchase buttons and the fixed footer.
        nodes = {node: dict(recognition='Custom', custom_recognition=NAME,
                    custom_recognition_param=dict(state='shop', viewport=source, purchase_balance=gold),
                    roi=[0,0,1280,720], action='Swipe', begin=[560,begin,1,1],
                    end=[560,end,1,1], duration=450, max_hit=1, next=[], timeout=3000,
                    pre_delay=0, post_delay=350)}
        if not self.tasker.resource.override_pipeline(nodes):
            raise native.NativeInputNotSent(dict(input_execution='not_sent',
                pre_input_validation_failed=True, reason='shop_scroll_unavailable'))
        with self.timings.measure('page_wait'):
            receipt = native.run(self.tasker, node, reset_hits=(node,))
        if (receipt.get('native_ok') is not True or not any(
                n.get('name') == node and n.get('completed') is True and n.get('action', {}).get('success') is True
                for n in receipt.get('nodes', []))):
            raise BatchStopped('shop_scroll_unknown')
        return receipt

    def _change_row(self, batch, enter_id, block_id, current, target, *, allow_partial_top=False):
        fields = dict(enter_id=enter_id, block_id=block_id, navigation_target=target)
        def send(oid):
            sent = self._scroll(current, target)
            return self.stamp(operation_id=oid, **fields, native=sent, input_native=sent,
                              input_action_verified=True, source='maa')
        clicked = batch.transaction('shop_scroll', fields, send)
        # The scrollbar reaches either end before the cards stop moving.
        previous = None
        consecutive = False
        def gap():
            nonlocal consecutive
            consecutive = False

        def arrived(obs):
            nonlocal previous, consecutive
            if obs.get('viewport') != target or obs.get('balance') != current['balance']:
                gap()
                return False
            if target == 'top':
                # Area four may only leave this unquotable row, never buy from it.
                if allow_partial_top and obs.get('stock_state') == 'unknown':
                    return True
                shelf = _top_shelf(obs)
                if shelf is None:
                    gap()
                    return False
                prior, previous = previous, shelf
                if not consecutive:
                    consecutive = True
                    return False
                if prior[0] != shelf[0]:
                    return False
                shift = max((abs(a-b) for a,b in zip(prior[1], shelf[1])), default=0)
                if shift > 5:
                    batch.emit_log(f'上排购买按钮仍在移动（偏差 {shift} 像素），等待货架稳定')
                    return False
                return True
            cards = _bottom_imprint_row(obs)
            # A grey button without its sold seal is an incomplete read, not
            # an empty shelf. Keep the last identities across gaps, not the boxes.
            if cards is None:
                consecutive = False
                return False
            if not cards:
                consecutive = False
                return previous is None
            prior, previous = previous, cards
            if prior is not None and (prior.keys() != cards.keys() or
                    any(dict(row, box=None) != dict(cards[i], box=None) for i, row in prior.items())):
                raise BatchStopped('shop_scroll_readback_unknown')
            if not consecutive:
                consecutive = True
                return False
            return all(abs(a-b) <= 5 for i, row in prior.items()
                       for a, b in zip(row['box'], cards[i]['box']))

        after, receipt = self._wait_state(batch, 'shop', accept=arrived,
            reason='shop_scroll_readback_unknown', on_gap=gap)
        batch.observation(self.stamp(operation_id=clicked['operation_id'], **fields, native=receipt,
            input_native=clicked['input_native'], source='maa'), **fields)
        return after, receipt

    def _propose_item(self, batch, *, enter_id, current, receipt, selected, fields):
        """Open a quote. A failed recognition may refresh a bottom imprint's location once."""
        def proposal(oid):
            self.observer.proposal_miss = None
            try:
                sent = self._input('shop', selected['box'], name=selected['name'], price=selected['price'],
                                   purchase_balance=current['balance'])
            except native.NativeInputNotSent:
                reason = self.observer.proposal_miss or '未取得明确的校验原因'
                player_log.text(f"商店未点击 · 第 {selected['slot']+1} 格 {selected['name']}，"
                                f"{selected['price']} 币，目标框 {selected['box']}，最后校验记录：{reason}")
                raise
            return self.stamp(operation_id=oid, **fields, native=sent, input_native=sent,
                              input_action_verified=True, source='maa')

        try:
            clicked = batch.transaction('shop_proposal', fields, proposal)
        except BatchStopped as error:
            if not _proposal_recognition_missed(error) or selected.get('choice_imprint') is not False:
                raise
            prior = _bottom_imprint_row(current)
            slot = selected['slot']
            if not prior or prior.get(slot) != selected or not selected['purchasable']:
                raise
            batch.checkpoint()
            batch.emit_log(f'下排第 {slot + 1} 格购买按钮未点出，重新核对货架和余额')
            fresh, fresh_receipt = self._capture_bounded(SHOP_READ_BUDGET)
            batch.checkpoint()
            cards = _bottom_imprint_row(fresh)
            if (not cards or prior.keys() != cards.keys()
                    or fresh_receipt['task_id'] in (receipt['task_id'], error.__cause__.receipt['task_id'])
                    or any(dict(item, box=None) != dict(cards[i], box=None) for i, item in prior.items())):
                batch.emit_log('未能确认仍是同一排商品和余额，停止购买')
                raise
            batch.observation(self.stamp(enter_id=enter_id, phase='shop_recheck', native=fresh_receipt,
                                         source='maa'), enter_id=enter_id, phase='shop_recheck')
            current, receipt, selected = fresh, fresh_receipt, cards[slot]
            batch.emit_log(f'货架核对一致，重新打开下排第 {slot + 1} 格的购买确认框，仅尝试一次')
            # The old intent is settled as not_sent. Use a new operation ID and
            # the normal same-frame guard. Never retry a confirmation or payment.
            clicked = batch.transaction('shop_proposal', fields, proposal)
        return clicked, current, receipt, selected

    def purchase_once(self,quote,operation_id,*,batch=None):
        if self.blocked or self.pending is None:raise BatchStopped('shop_purchase_unbound')
        stored,active=self.pending;batch=batch or active
        intent=batch.journal.last_event() or {}
        if (batch is not active or quote!=stored or type(operation_id) is not str or operation_id in self.spent
            or intent.get('state')!='in_flight' or intent.get('operation')!='purchase' or intent.get('operation_id')!=operation_id
            or intent.get('item_id')!=quote.get('item_id') or intent.get('price')!=quote.get('price')):raise BatchStopped('shop_purchase_unbound')
        batch.checkpoint();self.spent.add(operation_id)
        try:
            receipt=None
            try:
                current,receipt=self._capture();body,price=confirmation_terms(current,mark=quote.get('mark'),bonus=quote.get('bonus'))
                if current['state']!='confirmation' or price!=quote['price']:raise BatchStopped('shop_quote_changed')
                identity=_item_identity(current,quote['name'],quote['kind'],expected_catalog_id=quote.get('catalog_id'))
                expected_method=quote.get('identity_method')
                if not _identity_satisfies_quote(identity, expected_method):
                    raise BatchStopped('shop_quote_changed')
                confirms=current['words']['Confirm']
                if len(confirms)!=1:raise BatchStopped('shop_quote_changed')
            except BatchStopped as error:
                if str(error)=='stopped':raise
                # Nothing has been submitted to the input node on this path.
                raise native.NativeInputNotSent(dict(input_execution='not_sent',
                    pre_input_readback_failed=True,reason=str(error),observation=receipt)) from None
            sent=self._input('confirmation',confirms[0]['box'],name=quote['name'],price=quote['price'],mark=quote.get('mark'),bonus=quote.get('bonus'),identity_method=quote.get('identity_method'),catalog_id=quote.get('catalog_id'))
            self.pending=None
            return self.stamp(operation_id=operation_id,enter_id=quote['enter_id'],item_id=quote['item_id'],price=quote['price'],
                name=quote['name'],mark=quote.get('mark'),bonus=quote.get('bonus'),currency='run_coins',native=sent,input_native=sent,input_action_verified=True,source='maa')
        except BaseException:self.blocked=True;raise

    def purchase_readback(self,batch,quote,clicked):
        def completed(value):
            try:
                body,price=confirmation_terms(value)
                if _PURCHASED_PREFIX not in body or price!=quote['price']:return False
                if quote.get('identity_method') not in ('native_observed_icon','native_observed_catalog'):
                    _item_identity(value,quote['name'],quote['kind'],expected_catalog_id=quote.get('catalog_id'))
            except BatchStopped as error:
                if error.args not in (('shop_quote_unknown',),('shop_amount_unknown',),('shop_quote_changed',)):raise
                return False
            return len(value['words'].get('Confirm',()))==1
        _,receipt=self._wait_state(batch,'complete',accept=completed,reason='purchase_result_unknown')
        relic_id = quote.get('catalog_id') if quote.get('kind') == 'relic' else None
        identity = {'relic_id': relic_id} if type(relic_id) is int and relic_id > 0 else {}
        return self.stamp(operation_id=clicked['operation_id'],enter_id=quote['enter_id'],item_id=quote['item_id'],price=quote['price'],
            inventory_added=True,name=quote['name'],mark=quote.get('mark'),bonus=quote.get('bonus'),currency='run_coins',
            native=receipt,input_native=clicked['input_native'],input_action_verified=True,source='maa',**identity)

    buy_relic=purchase_once

    def _refresh(self,batch,enter_id,block_id,current,cycle):
        from .roles import strategy_value
        words=current.get('words',{}).get('Refresh',())
        price=refresh_quote(current)
        minimum_balance = strategy_value(getattr(batch.settings,'strategy',None),'refresh_min_balance',0)
        if not _refresh_within_budget(current, price, minimum_balance):
            raise BatchStopped('shop_refresh_quote_unknown')
        expected_balance=current['balance']-price
        fields=dict(enter_id=enter_id,block_id=block_id,cycle=cycle,price=price,currency='run_coins')
        def proposal(oid):
            sent=self._input('refresh',words[0]['box'],price=price,refresh_balance=current['balance'])
            return self.stamp(operation_id=oid,**fields,native=sent,input_native=sent,input_action_verified=True)
        clicked=batch.transaction('shop_refresh_proposal',fields,proposal)
        dialog,receipt=self._probe_state(batch,'refresh_confirmation')
        refused=False;late=late_receipt=effective=None
        if dialog is None:
            # A very slow machine can still surface the dialog after the probe
            # budget; read fresh, bounded frames before classifying the click.
            late,late_receipt=self._capture_once(batch)
            if late is not None and late.get('state')=='shop' and _same_shop(current,late,price):
                # Require two unchanged reads before treating the refresh as refused.
                late,late_receipt=self._capture_once(batch)
                refused=(late is not None and late.get('state')=='shop' and _same_shop(current,late,price))
            if late is not None and late.get('state')=='refresh_confirmation':
                dialog,receipt=late,late_receipt
            elif late is not None and late.get('state')=='shop' and late.get('balance')==expected_balance:
                effective=late
            elif not refused:raise BatchStopped('shop_refresh_result_unknown')
        if dialog is not None:
            def matches_refresh(value):
                if not _quote_readable(value):
                    return False
                body, actual = confirmation_terms(value)
                if actual != price or not (_SHOP_UPDATE_WORD in body or _SHOP_REFRESH_WORD in body):
                    raise BatchStopped('shop_refresh_quote_unknown')
                try:
                    held = refresh_dialog_balance(value)
                except BatchStopped:
                    return False
                if held is None:
                    return False
                if held != current['balance']:
                    raise BatchStopped('shop_refresh_quote_unknown')
                return True

            if not matches_refresh(dialog):
                dialog,receipt=self._wait_state(batch,'refresh_confirmation',accept=matches_refresh,
                    reason='shop_refresh_quote_unknown')
            batch.observation(self.stamp(operation_id=clicked['operation_id'],**fields,native=receipt,input_native=clicked['input_native']),**fields)
            def confirm(oid):
                sent=self._input('refresh_confirmation',dialog['words']['Confirm'][0]['box'],
                                 price=price,dialog_balance=current['balance'])
                return self.stamp(operation_id=oid,**fields,native=sent,input_native=sent,input_action_verified=True)
            # A late modal can arrive exactly as the outer run budget expires.
            if native.active_now() >= native.RUN_DEADLINE.get():
                raise BatchStopped('shop_refresh_quote_unknown')
            clicked=batch.transaction('shop_refresh_purchase',fields,confirm)
            # The shelf can become visible before the server updates the balance.
            _,receipt=self._wait_state(batch,'shop',accept=lambda value:value['balance']==expected_balance,
                reason='shop_refresh_result_unknown')
            return batch.observation(self.stamp(operation_id=clicked['operation_id'],**fields,refresh_verified=True,native=receipt,input_native=clicked['input_native']),**fields)
        # The click was sent, but the game never opened the confirmation dialog.
        # This is the per-shop refresh cap / a locked control on live builds: the
        # label keeps its price and the shop page stays unchanged. Treat it as a
        # normal "refresh unavailable" business result so the shop can still buy
        # imprints or leave instead of aborting the whole batch.
        if refused:
            batch.emit_log('商店刷新无响应，按不可刷新继续')
            return batch.observation(self.stamp(operation_id=clicked['operation_id'],**fields,
                refresh_refused=True,native=late_receipt,input_native=clicked['input_native']),**fields)
        if effective is not None:
            return batch.observation(self.stamp(operation_id=clicked['operation_id'],**fields,
                refresh_verified=True,refresh_confirmation_missing=True,native=late_receipt,
                input_native=clicked['input_native']),**fields)
        raise BatchStopped('shop_refresh_result_unknown')

    def _imprint_following(self,batch,enter_id,identifier,owned,characters,selected,reward_forecast=None):
        from .rewards import MaaRoleReward
        if characters is None:raise BatchStopped('character_callback_unavailable')
        pending=[];joined=[];scene=self.scene.wait_for(batch,{'shop','joined','free_role_reward','event_animation'},source='shop_complete',accept=lambda value:value.kind!='shop',timeout=30,reason='shop_imprint_result_unknown',acquisition_fields=dict(source='maa',enter_id=enter_id,item_id=identifier))
        for step in range(16):
            batch.checkpoint()
            if scene.kind=='shop':
                if not joined or pending:raise BatchStopped('shop_imprint_result_unknown')
                return joined
            if scene.kind=='free_role_reward':
                if not selected['choice_imprint']:raise BatchStopped('shop_imprint_result_unknown')
                forecast = reward_forecast(tuple(owned) + tuple(joined)) if reward_forecast else None
                reward=MaaRoleReward(self.tasker,self.stamp,timings=self.timings,characters=characters,
                                     forecast=forecast)
                reward_id=identifier if not pending and not joined else f'{identifier}:free:{step}'
                result=reward.choose_free(batch,enter_id,reward_id,tuple(owned)+tuple(joined)+tuple(pending),defer_joined=True)
                pending.extend(result['roles_pending']);scene=result['following_scene'];continue
            fields=dict(enter_id=enter_id,item_id=identifier,phase=scene.kind,step=step)
            if scene.kind=='joined':
                actual,receipt=characters.read(batch,'joined',stable=False)
                roles=actual['roles_joined']
                if pending and not set(roles)<=set(pending):raise BatchStopped('shop_imprint_result_unknown')
                if selected.get('role_class'):
                    from .roles import load_optimizer
                    profiles=load_optimizer().profiles
                    if any(role not in profiles or profiles[role].data.get('roleClass')!=selected['role_class'] for role in roles):raise BatchStopped('shop_imprint_result_unknown')
                joined.extend(role for role in roles if role not in joined)
                pending=[role for role in pending if role not in roles]
                batch.observation(self.stamp(**fields,roles_joined=roles,inventory_added=True,native=receipt),**fields)
                action='close_reward'
            else:action='advance_character_animation'
            def advance(oid):
                sent=self.scene.perform(scene,action)
                return self.stamp(operation_id=oid,**fields,native=sent,input_native=sent,input_action_verified=True)
            clicked=None
            try:clicked=batch.transaction('shop_imprint_'+action,fields,advance)
            except BatchStopped as error:
                cause=error.__cause__
                receipt=cause.receipt if isinstance(cause,native.NativeInputNotSent) else {}
                proof=receipt.get('native_evidence',{})
                if (action!='advance_character_animation' or error.args!=('native_input_not_sent',)
                        or receipt.get('input_execution')!='not_sent'
                        or receipt.get('pre_input_validation_failed') is True
                        or proof.get('entry')!='LabySceneActionOnce'
                        or proof.get('recognition_failed') is not True
                        or proof.get('action_started') is not False):raise
            previous_roles=tuple(roles) if scene.kind=='joined' else None
            def changed(value):
                if value.kind=='shop':return bool(joined) and not pending
                if value.kind!='joined' or previous_roles is None:return True
                actual=characters.probe(batch,'joined')
                if actual is None:return False
                return tuple(actual['roles_joined'])!=previous_roles
            scene=self.scene.wait_for(batch,{'shop','joined','free_role_reward','event_animation'},source=scene.kind,accept=changed,timeout=30,reason='shop_imprint_result_unknown',acquisition_fields=dict(source='maa',enter_id=enter_id,item_id=identifier))
            if clicked is not None:
                batch.observation(self.stamp(operation_id=clicked['operation_id'],**fields,page=scene.kind,native=scene.native,input_native=clicked['input_native']),**fields)
        raise BatchStopped('shop_imprint_result_unknown')

    def run(self,batch,enter_id,block_id,*,owned=(),stacks=None,context=None,buy_relics=True,refresh_shop=False,
            area=None,locked_focus=None,priority=(),characters=None,final_shop=False,remaining_shops=None,
            owned_relic_ids=(),reward_forecast=None,forecast=None):
        if self.blocked:raise BatchStopped('shop_blocked')
        self.observer.stopped = self.scene.stopped = self.scene.observer.stopped = batch.stopped
        observed_stacks = None if stacks is None else dict(stacks)
        purchased, calibrated_marks, roles = [], set(), list(owned)
        cycle, refreshed, refresh_unavailable = 0, False, False
        from .roles import strategy_value
        strategy = getattr(batch.settings, 'strategy', None)
        can_shop_here, refresh_permitted = area_shop_options(area, refresh_shop=refresh_shop)
        minimum_balance = strategy_value(strategy, 'refresh_min_balance', 0)
        refresh_limit = strategy_value(strategy, 'shop_refresh_limit', 0)
        collected = {rid for rid in owned_relic_ids if type(rid) is int and rid > 0}
        seen_names = set()
        lower_floor = None
        adaptive = strategy_value(strategy, 'shop_planning') == 'adaptive'
        mode = strategy_value(getattr(batch.settings, 'policy', None), 'mode', 'smart_score')
        future = future_stops(forecast) if adaptive and buy_relics else ()
        need = (closing_need(getattr(batch, 'score', None), forecast, block_id)
                if adaptive and final_shop and buy_relics and mode == 'smart_score' else 0)
        rows = {}
        lower = None
        last_purchase = ()
        roster = None

        def ready(value):
            viewport = value.get('viewport', 'absent')
            if viewport not in ('absent', 'top', 'bottom'):
                return False
            if value.get('stock_state') == 'unknown' and not (area == 4 and viewport == 'top'):
                return False
            return True

        try:
            current = None
            for _ in range(100):
                batch.checkpoint()
                if current is None:
                    current, receipt = self._wait_state(batch, 'shop')
                if not buy_relics or not can_shop_here:
                    break
                if not ready(current):
                    current, receipt = self._wait_state(batch, 'shop', accept=ready)
                viewport = current.get('viewport', 'absent')
                if current.get('stock_state') == 'unknown':
                    # Only the area-four top row can reach this point. Its
                    # special relics need no quote to inspect the imprint row.
                    if (area == 4 and viewport == 'top' and lower_floor is None
                            and characters is not None and current['balance'] > 0):
                        current, receipt = self._change_row(batch, enter_id, block_id, current, 'bottom')
                        continue
                    break
                items = [dict(i, relic=Relic(**i['relic'])) if i['kind'] == 'relic' else dict(i)
                         for i in current['items']]
                if len({i['slot'] for i in items}) != len(items):
                    raise BatchStopped('shop_item_conflict')
                observed_stacks = calibrated_stacks(observed_stacks, items)
                calibrated_marks.update(i['relic'].mark for i in items if i['kind'] == 'relic')
                balance = current['balance']
                offers = _verified_offers(items, balance, collected, seen_names, characters is not None, viewport)
                can_refresh = (refresh_permitted and not refresh_unavailable and viewport != 'bottom'
                               and (not refresh_limit or cycle < refresh_limit))
                price = refresh_quote(current)
                fee = price if can_refresh and _refresh_within_budget(current, price, minimum_balance) else None
                # A sold-out row has no visible price. The last verified sale
                # on this shelf informs the budget only, never a new quote.
                floor = refresh_floor(items or last_purchase)
                if lower_floor is not None:
                    floor = min(floor, lower_floor)
                if adaptive and viewport in ('top', 'bottom') and characters is not None:
                    if viewport == 'bottom':
                        cards = _bottom_imprint_row(current)
                        lower = (tuple(cards[i] for i in range(len(cards)))
                                 if cards is not None and set(cards) == set(range(len(cards))) else None)
                    rows[viewport] = offers, floor, fee
                    if (viewport == 'top' and 'bottom' not in rows and balance > 0
                            and needs_lower_row(items)):
                        current, receipt = self._change_row(batch, enter_id, block_id, current, 'bottom')
                        continue
                    if 'top' in rows and 'bottom' in rows:
                        # After a sale, a lower imprint moves to the top row.
                        # Both rows now describe distinct physical slots.
                        top, upper_floor, fee = rows['top']
                        bottom, lower_floor, _ = rows['bottom']
                        offers = top + bottom
                        floor = min(upper_floor, lower_floor)
                if adaptive and characters is not None and (
                        any(i['kind'] == 'role_imprint' for i in offers) or mode == 'smart_score' and (fee or future)):
                    from .recruitment import Roster
                    from .roles import load_optimizer
                    if roster is None or roster.owned != frozenset(roles):
                        roster = Roster(load_optimizer().profiles, roles, forecast)
                plan = choose_shop(area=area, balance=balance, offers=offers, final_shop=final_shop,
                                   refresh_price=fee, floor=floor, adaptive=adaptive, future=future,
                                   later_fees=FEES[cycle+1:refresh_limit or len(FEES)], minimum=minimum_balance,
                                   roster=roster, mode=mode, focus=locked_focus, need=need)
                if plan.offer is not None and not any(plan.offer is item for item in items):
                    target = 'top' if viewport == 'bottom' else 'bottom'
                    current, receipt = self._change_row(batch, enter_id, block_id, current, target,
                                                        allow_partial_top=area == 4)
                    continue
                selected = plan.offer
                # The first three cards can hide the entire random-imprint row.
                # A visible title alone is not a quote. Return to the top before
                # refreshing or spending spare coins on a three-star relic.
                ordinary = selected and offer_tier(selected) != 3
                if (not adaptive and not ordinary and viewport == 'top' and lower_floor is None
                        and characters is not None and balance > 0 and needs_lower_row(items)):
                    current, receipt = self._change_row(batch, enter_id, block_id, current, 'bottom')
                    continue
                if not selected and viewport == 'bottom':
                    lower_floor = refresh_floor(items)
                    current, receipt = self._change_row(batch, enter_id, block_id, current, 'top',
                                                        allow_partial_top=area == 4)
                    continue
                if can_refresh and not ordinary and not current.get('refresh_known', True):
                    current, receipt = self._wait_state(batch, 'shop',
                        accept=lambda v: ready(v) and v.get('refresh_known', True) and v['balance'] == balance)
                    continue
                amount = selected['price'] if selected else fee if plan.action == 'refresh' else None
                estimate = (f'，预计新增 {plan.estimated_base_points} 基础分（以实际新增为准）'
                            if plan.estimated_base_points else '')
                position = f'（下排第 {selected["slot"] + 1} 格）' if selected and viewport == 'bottom' else ''
                batch.emit_log(f"第 {area} 区商店余额 {balance} 币，" + plan.reason + position
                               + (f'，报价 {amount} 币' if amount is not None else '') + estimate)
                stats = getattr(batch, 'statistics', None)
                if stats is not None:
                    stats.event('shop', block_id=block_id, balance=balance, price=amount,
                                slot=selected['slot'] if selected else None, action=plan.action, reserved=0,
                                estimated_base_points=plan.estimated_base_points)
                if plan.action == 'refresh':
                    result = self._refresh(batch, enter_id, block_id, current, cycle) or {}
                    current = None
                    rows.clear()
                    last_purchase = ()
                    lower = None
                    if result.get('refresh_refused') is True:
                        refresh_unavailable = True
                        continue
                    cycle += 1
                    refreshed = True
                    lower_floor = None
                    continue
                if selected is None:
                    break
                if selected['kind'] == 'relic' and observed_stacks is None:
                    raise BatchStopped('shop_relic_state_unknown')
                identity=selected['relic'].relic_id if selected['kind']=='relic' else selected['item_id']
                identifier=f'{enter_id}:{block_id}:{cycle}:{len(purchased)}:{identity}'
                fields=dict(enter_id=enter_id,item_id=identifier,phase='shop_confirmation')
                clicked, current, receipt, selected = self._propose_item(
                    batch, enter_id=enter_id, current=current, receipt=receipt, selected=selected, fields=fields)
                dialog,dialog_receipt=self._wait_state(batch,'confirmation',accept=_quote_readable,
                    reason='shop_quote_unknown')
                _,amount=confirmation_terms(dialog)
                try:identity_method=_item_identity(dialog,selected['name'],selected['kind'],expected_catalog_id=selected.get('catalog_id'))
                except BatchStopped as error:
                    # A trusted icon that names another relic is a changed
                    # quote in its own right; other identity failures stay
                    # `shop_quote_unknown`.
                    if error.args==('shop_quote_changed',):raise
                    raise BatchStopped('shop_quote_unknown') from None
                if amount!=selected['price']:raise BatchStopped('shop_quote_unknown')
                batch.observation(self.stamp(operation_id=clicked['operation_id'],**fields,native=dialog_receipt,input_native=clicked['input_native'],source='maa'),**fields)
                # Stamp actual card/confirmation observations, not configured money.
                quote=self.stamp(enter_id=enter_id,item_id=identifier,kind=selected['kind'],currency='run_coins',price=selected['price'],balance=current['balance'],purchasable=True,
                    name=selected['name'],identity_method=identity_method,catalog_id=selected.get('catalog_id'),mark=selected['relic'].mark if selected['kind']=='relic' else None,bonus=selected['relic'].bonus if selected['kind']=='relic' else None,slot=selected['slot'],native=receipt,source='maa')
                self.pending=(quote,batch)
                if selected['kind']=='relic':
                    result=batch.purchase(enter_id,identifier,quote,readback=lambda clicked:self.purchase_readback(batch,quote,clicked))
                    mark = selected['relic'].mark
                    observed_stacks[mark] = min(30, observed_stacks[mark] + selected['relic'].bonus)
                else:
                    batch.observation(quote,enter_id=enter_id,item_id=identifier,kind='role_imprint',currency='run_coins')
                    fields_purchase=dict(enter_id=enter_id,item_id=identifier,price=quote['price'])
                    clicked_purchase=batch.transaction('purchase',fields_purchase,lambda oid:self.purchase_once(quote,oid,batch=batch))
                    result=batch.observation(self.purchase_readback(batch,quote,clicked_purchase),**fields_purchase)
                purchased.append(result)
                # Always replace the paid row with a fresh observation.
                rows.pop('bottom', None)
                if viewport != 'bottom':
                    rows.clear()
                    lower_floor = None
                close_fields=dict(enter_id=enter_id,item_id=identifier,navigation_target='shop')
                complete=_readback(result['native'])
                confirm=complete['words']['Confirm'][0]['box']
                def close(oid):
                    sent=self._input('complete',confirm,name=None if quote.get('identity_method') in ('native_observed_icon','native_observed_catalog') else quote['name'],price=quote['price'])
                    return self.stamp(operation_id=oid,**close_fields,native=sent,input_native=sent,input_action_verified=True,source='maa')
                clicked=batch.transaction('shop_purchase_close',close_fields,close)
                if selected['kind']=='role_imprint':
                    def picker_forecast(roster):
                        # Only a real choice page reaches here. A random imprint
                        # cannot be promoted to a choice by a model prediction.
                        paid = dict(gold=quote['balance'], price=quote['price'], name=quote['name'])
                        verified = (_verified_shop_balance(current)
                                    and paid_details_match(complete, paid, require_all=True))
                        relics = [p.get('relic_id') for p in purchased if p.get('mark') is not None]
                        return reward_forecast(shop=dict(
                            owned=roster, stacks=observed_stacks,
                            gold=quote['balance'] - quote['price'] if verified else None,
                            relic_ids=relics if all(type(r) is int and r > 0 for r in relics) else None))
                    joined=self._imprint_following(batch,enter_id,identifier,roles,characters,selected,
                                                   picker_forecast if reward_forecast else None)
                    before_count = len(roles)
                    roles.extend(role for role in joined if role not in roles)
                    need = max(0, need - (len(roles) - before_count) * ROLE_POINTS)
                elif result.get('inventory_added'):
                    need = max(0, need - RELIC_POINTS)
                expected_balance=quote['balance']-quote['price']
                current,receipt=self._wait_state(batch,'shop',accept=lambda value:value['balance']==expected_balance,
                    reason='purchase_result_unknown')
                last_purchase = (selected,)
                lower = _remaining_imprints(lower, current) if viewport == 'top' else None
                if lower is not None:
                    hints = _verified_offers(lower, expected_balance, collected, seen_names, True, 'bottom')
                    rows['bottom'] = hints, refresh_floor(lower), None
                batch.observation(self.stamp(operation_id=clicked['operation_id'],**close_fields,page='shop',native=receipt,input_native=clicked['input_native'],source='maa'),**close_fields)
                if selected['kind'] == 'relic':
                    seen_names.add(selected['relic'].relic_id)
                    if type(selected.get('catalog_id')) is int:
                        collected.add(selected['catalog_id'])
            else:raise BatchStopped('shop_action_limit')
            fields=dict(enter_id=enter_id,block_id=block_id,phase='shop_leave')
            def exit_scene():
                deadline=native.active_now()+OBSERVATION_TIMEOUT_SECONDS
                current=self.scene.observe(probe_kinds=_EXIT_PAGES)
                if current.kind!='connecting':return current
                remaining=deadline-native.active_now()
                if remaining<=0:raise BatchStopped('shop_exit_unknown')
                return self.scene.wait_for(batch,_EXIT_PAGES,timeout=remaining,reason='shop_exit_unknown')
            scene=exit_scene()
            def leave(oid):
                sent=self.scene.perform(scene,'leave_shop')
                return self.stamp(operation_id=oid,**fields,native=sent,input_native=sent,input_action_verified=True,source='maa')
            clicked=batch.transaction('shop_leave',fields,leave)
            after=self.scene.wait_for(batch,{'map','shop_exit_confirmation'},source='shop',timeout=30,reason='shop_exit_unknown')
            result=batch.observation(self.stamp(operation_id=clicked['operation_id'],**fields,page=after.kind,native=after.native,input_native=clicked['input_native'],source='maa'),**fields)
            if result['page']=='shop_exit_confirmation':
                fields=dict(enter_id=enter_id,block_id=block_id,navigation_target='map')
                scene=exit_scene()
                if scene.kind!='shop_exit_confirmation':raise BatchStopped('shop_exit_unknown')
                def confirm_leave(oid):
                    sent=self.scene.perform(scene,'confirm_shop_exit')
                    return self.stamp(operation_id=oid,**fields,native=sent,input_native=sent,input_action_verified=True,source='maa')
                clicked=batch.transaction('shop_leave_confirm',fields,confirm_leave)
                after=self.scene.wait_for(batch,{'map'},source={'shop_exit_confirmation','shop'},timeout=30,reason='shop_exit_unknown')
                result=batch.observation(self.stamp(operation_id=clicked['operation_id'],**fields,page='map',native=after.native,input_native=clicked['input_native'],source='maa'),**fields)
            # Only a final, cross-checked shelf is an absolute wallet snapshot.
            # A successful leave or an expected debit alone cannot supply it.
            wallet = {}
            if _verified_shop_balance(current):
                wallet = dict(gold=current['balance'], gold_verified=True)
            return dict(result,stacks=observed_stacks,roles=roles,purchases=purchased,refresh_performed=refreshed,
                        focus=locked_focus,calibrated_marks=sorted(calibrated_marks),**wallet)
        except BaseException:self.blocked=True;raise

# Public facade kept beside shop for the unified autoplay actions API.
from .event_execution import MaaEvent
