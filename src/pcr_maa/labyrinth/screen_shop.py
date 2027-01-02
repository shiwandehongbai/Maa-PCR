"""Single-input shop steps for the screen-only owner and its durable action log."""
from .. import ocr_texts
from . import shop_execution as shop
from .batch import BatchStopped
from .roles import strategy_value
from .screen_relic_policy import bind_offers
from .screen_shop_lineup import reward_identity
from .shop_planning import area_shop_options, choose_shop, offer_tier, refresh_floor
from .strategies import MARKS, Relic


SCENES = frozenset(('shop', 'shop_confirmation', 'shop_complete', 'shop_exit_confirmation'))
_STATES = {'shop', 'confirmation', 'complete', 'refresh_confirmation', 'exit_confirmation'}
_IMPRINT_RESULT = {'unit_choice', 'ticket_choice', 'free_role_reward', 'joined', 'event_animation'}


def _adapter(port):
    if getattr(port, '_screen_shop', None) is None:
        port._screen_shop = shop.MaaShop(port.tasker, lambda **fields: fields)
        port._screen_shop.observer.stopped = port.stop
    return port._screen_shop


def observed_fields(value):
    """Keep only observations that can be rechecked after persisting an intent."""
    if (value.get('state') not in _STATES or value.get('same_frame') is not True
            or value.get('status') != 'observed'):
        return None
    result = {'scene': 'shop', 'shop_state': value['state'], 'shop_reading': value}
    if value['state'] == 'shop':
        if type(value.get('balance')) is not int or value['balance'] < 0:
            return None
        result['gold'] = value['balance']
        items = []
        for item in value['items']:
            reward = reward_identity(item)
            items.append(item if reward is None else dict(item, reward_type=reward[0], reward_id=reward[1]))
        result['shop_reading'] = dict(value, items=items)
    return result


def observe(port, scene, *, quote_preview=False):
    # Both refresh and exit dialogs match the generic confirmation template.
    # The currency and body text on the dedicated frame distinguish them.
    try:
        adapter = _adapter(port)
        value, _receipt = adapter._capture_quote_preview() if quote_preview else adapter._capture()
    except BatchStopped as error:
        if str(error) == 'shop_readback_unknown':
            return None
        raise
    view = observed_fields(value)
    if view and view['shop_state'] == 'shop':
        bind_shelf(view)
    return view


def bind_shelf(view):
    rows = [(item['slot'], item['relic']['mark'], item['current_stacks'], item['relic']['bonus'],
             item.get('purchasable') is True)
            for item in view['shop_reading']['items']
            if item.get('kind') == 'relic' and item.get('verified') is True]
    return bind_offers(view, rows)


def _item_quote(shelf, item):
    relic = item.get('relic') or {}
    quote = dict(gold=shelf['balance'], price=item['price'], slot=item['slot'],
                kind=item['kind'], name=item['name'], catalog_id=item.get('catalog_id'),
                mark=relic.get('mark'), bonus=relic.get('bonus'))
    if 'reward_id' in item:
        quote.update(reward_type=item['reward_type'], reward_id=item['reward_id'])
    return quote


def _confirm_identity(reading, quote):
    if reading.get('state') != 'confirmation':
        return None
    try:
        _, price = shop.confirmation_terms(reading, mark=quote['mark'], bonus=quote['bonus'])
        identity = shop._item_identity(reading, quote['name'], quote['kind'],
                                       expected_catalog_id=quote['catalog_id'])
    except BatchStopped:
        return None
    if price == quote['price'] and len(reading['words'].get('Confirm', ())) == 1:
        return identity
    return None


def unpaid_relic_quote_matches(view, quote, *, preview_balance=False):
    """Require the catalog-backed unpaid dialog and, on reconnect, both preview amounts."""
    from .screen_move_resume import _digest

    if not isinstance(view, dict) or not isinstance(quote, dict):
        return False
    gold, price = quote.get('gold'), quote.get('price')
    if (quote.get('kind') != 'relic' or type(gold) is not int or type(price) is not int
            or not 0 < price <= gold or type(quote.get('catalog_id')) is not int or quote['catalog_id'] <= 0
            or type(quote.get('bonus')) is not int or quote['bonus'] <= 0
            or not isinstance(quote.get('name'), str) or not quote['name'] or quote.get('mark') not in MARKS):
        return False
    reading = view.get('shop_reading')
    if (view.get('scene') != 'shop' or view.get('handler') != 'shop' or view.get('shop_state') != 'confirmation'
            or not _digest(view.get('frame')) or not isinstance(reading, dict) or reading.get('state') != 'confirmation'
            or reading.get('source') != 'maa' or reading.get('same_frame') is not True
            or reading.get('status') != 'observed'):
        return False
    catalog, words = reading.get('dialog_catalog'), reading.get('words')
    if (not isinstance(catalog, dict) or not isinstance(words, dict)
            or any(catalog.get(key) != quote[key] for key in ('name', 'mark', 'bonus'))):
        return False
    for field in ('DialogTitle', 'DialogBody', 'Confirm'):
        row = words.get(field)
        if not isinstance(row, list) or not row or any(not isinstance(w, dict)
                or not isinstance(w.get('text'), str) or not shop._box(w.get('box')) for w in row):
            return False
    if (len(words['DialogTitle']) != 1
            or ocr_texts.fullmatches('labyrinth.shop.title.purchase_confirm', words['DialogTitle'][0]['text']) is not True
            or len(words['Confirm']) != 1
            or ocr_texts.fullmatches('common.confirm', words['Confirm'][0]['text']) is not True
            or _confirm_identity(reading, quote) != 'native_observed_catalog'):
        return False
    return not preview_balance or shop.quote_preview_balance_matches(reading, gold, price)


def _receipt_quote(quote):
    """Use the confirmed icon's catalog spelling only for post-payment reads."""
    if (quote.get('identity_method') != 'native_observed_catalog' or quote.get('kind') != 'relic'
            or 'reward_id' not in quote):
        return quote
    from .relic_recognition import load_catalog

    ident = quote.get('catalog_id')
    if (type(ident) is not int or type(quote['reward_id']) is not int or quote['reward_id'] != ident
            or quote.get('reward_type') != 26 or type(quote.get('bonus')) is not int
            or not isinstance(quote.get('name'), str) or not quote['name']):
        return None
    catalog = load_catalog().by_id
    fact = catalog.get(ident)
    if not fact or (fact.mark, fact.bonus) != (quote.get('mark'), quote['bonus']):
        return None
    if fact.name == quote['name']:
        return quote
    # Never treat a second known item as an OCR variant of this one.
    if any(other.name == quote['name'] for other in catalog.values()):
        return None
    return dict(quote, name=fact.name)


def saved_unpaid_relic_quote(state, *, payment=None):
    """Verify the settled shelf selection before treating its preview as a continuation."""
    from .config import valid_guild_id
    from .screen_map_registration import _nodes
    from .screen_move_resume import _digest

    action = state.get('last_action') or {}
    move = state.get('move_target') or {}
    previous = state.get('last_before') or {}
    last = state.get('last_after') or {}
    if not all(isinstance(value, dict) for value in (action, move, previous, last)):
        return None
    encounter = move.get('encounter') or {}
    origin = move.get('map') or {}
    if not isinstance(encounter, dict) or not isinstance(origin, dict):
        return None
    target = move.get('target')
    target_node = _nodes(origin).get(target) if type(target) is int else None
    if (action.get('type') != 'shop_buy_quote' or state.get('shop_balance_due') is not None
            or state.get('external_run') or not valid_guild_id(state.get('actual_guild_id'))
            or state['actual_guild_id'] != state.get('target_guild_id')
            or move.get('kind') != 'shop' or encounter.get('kind') != 'shop'
            or encounter.get('scene') != 'shop' or not _digest(encounter.get('frame'))
            or not _digest(origin.get('frame_sha256')) or origin.get('region') != state.get('region')
            or not target_node or target_node[2] != 'shop' or origin.get('current') == target
            or not all(_digest(view.get('frame')) for view in (previous, last))
            or previous['frame'] == last['frame']):
        return None
    quote = action.get('quote')
    if not isinstance(quote, dict):
        return None
    expected = quote
    if payment is not None:
        if (payment != dict(quote, identity_method='native_observed_catalog')
                or 'reward_id' not in quote):
            return None
        expected = _receipt_quote(payment)
    if not unpaid_relic_quote_matches(last, expected):
        return None
    reading = previous.get('shop_reading') or {}
    if (not isinstance(reading, dict) or previous.get('scene') != 'shop' or previous.get('handler') != 'shop'
            or previous.get('shop_state') != 'shop' or reading.get('state') != 'shop'
            or reading.get('source') != 'maa' or reading.get('same_frame') is not True
            or reading.get('status') != 'observed' or type(quote.get('slot')) is not int
            or not 0 <= quote['slot'] <= 2
            or any(type(gold) is not int or gold != quote['gold']
                   for gold in (state.get('gold'), previous.get('gold'), reading.get('balance')))
            or not isinstance(reading.get('items'), list)):
        return None
    items = [item for item in reading['items'] if isinstance(item, dict) and item.get('slot') == quote['slot']]
    if len(items) != 1:
        return None
    item = items[0]
    if payment is not None and (item.get('identity_source') != 'static_icon'
                                or item.get('catalog_name') != expected['name']):
        return None
    if (item.get('verified') is not True or item.get('purchasable') is not True
            or item.get('kind') != 'relic' or item.get('name') != quote['name'] or item.get('price') != quote['price']
            or not isinstance(item.get('relic'), dict)
            or ('reward_id' in item and 'reward_type' not in item)):
        return None
    return quote if _item_quote(reading, item) == quote else None


def _dialog_matches(reading, quote, state):
    if reading.get('state') != state or len(reading.get('words', {}).get('Confirm', ())) != 1:
        return False
    try:
        body, price = shop.confirmation_terms(reading)
        if state == 'complete':
            expected = _receipt_quote(quote)
            if expected is not quote:
                # An OCR correction must name the exact catalog item and show
                # both balances, even when the ordinary dialog omits them.
                return paid_receipt_matches(observed_fields(reading), quote)
            if ocr_texts.text('labyrinth.shop.purchased_prefix') not in body or not shop.paid_details_match(reading, quote):
                return False
            if quote.get('identity_method') not in ('native_observed_catalog', 'native_observed_icon'):
                shop._item_identity(reading, quote['name'], quote['kind'])
        elif (ocr_texts.text('labyrinth.shop.word.update') not in body
              and ocr_texts.text('labyrinth.shop.word.refresh') not in body
              or shop.refresh_dialog_balance(reading) != quote['gold']):
            return False
    except BatchStopped:
        return False
    return price == quote['price']


def paid_receipt_matches(view, quote):
    """Match the purchase named on a completion receipt and both currency amounts."""
    if not isinstance(view, dict) or not isinstance(quote, dict):
        return False
    gold, price, name = quote.get('gold'), quote.get('price'), quote.get('name')
    if type(gold) is not int or type(price) is not int or not 0 < price <= gold or not isinstance(name, str) or not name:
        return False
    reading = view.get('shop_reading')
    if (view.get('scene') != 'shop' or view.get('shop_state') != 'complete' or not isinstance(reading, dict)
            or reading.get('state') != 'complete' or reading.get('same_frame') is not True
            or reading.get('status') != 'observed' or reading.get('source') != 'maa'):
        return False
    words = reading.get('words')
    if not isinstance(words, dict):
        return False
    for field in ('DialogTitle', 'DialogBody', 'Confirm'):
        row = words.get(field)
        if not isinstance(row, list) or not row or any(not isinstance(w, dict)
                or not isinstance(w.get('text'), str) or not shop._box(w.get('box')) for w in row):
            return False
    if (len(words['DialogTitle']) != 1
            or not ocr_texts.fullmatches('labyrinth.shop.title.complete', words['DialogTitle'][0]['text'])
            or len(words['Confirm']) != 1
            or not ocr_texts.fullmatches('common.confirm', words['Confirm'][0]['text'])):
        return False
    try:
        expected = _receipt_quote(quote)
        return (expected is not None and shop.confirmation_terms(reading)[1] == price
                and shop.paid_details_match(reading, expected, require_all=True))
    except (BatchStopped, ValueError):
        return False


def _shop_area(before, progress):
    area = before.get('region', progress.get('region'))
    if type(area) is int and 1 <= area <= 5 and progress.get('region', area) == area:
        return area
    return None


def _may_refresh(settings, progress, area):
    strategy = strategy_value(settings, 'strategy', None)
    limit = strategy_value(strategy, 'shop_refresh_limit', 0)
    count = progress.get('shop_refresh_count', 0)
    _, enabled = area_shop_options(area, final_shop=area == 5,
        refresh_shop=strategy_value(settings, 'refresh_shop', True),
        refresh_from_area=strategy_value(strategy, 'refresh_from_area', 5))
    return (strategy_value(settings, 'buy_relics', True) and enabled
            and type(count) is int and count >= 0 and (not limit or count < limit))


def _refresh_minimum(settings):
    return strategy_value(strategy_value(settings, 'strategy', None), 'refresh_min_balance', 0)


def _random_imprint(item):
    identity = shop.imprint_identity(item['name'])
    return (item.get('choice_imprint') is False and identity is not None
            and identity['choice_imprint'] is False)


def _same_tier_choice(port, before, progress, decision, chosen, offers):
    """The optional advisor can only break a tie among verified, equally priced relics."""
    if decision is None or chosen.get('reward_type') != 26 or chosen['kind'] != 'relic':
        return chosen
    peers = [i for i in offers if i['kind'] == 'relic' and i.get('reward_type') == 26
             and offer_tier(i) == offer_tier(chosen) and i['price'] == chosen['price']]
    if len(peers) > 1:
        choices = [dict(choice_num=i['slot'] + 1, relic_id=i['reward_id'], count=1) for i in peers]
        answer = port.suggest(decision, 'relic_choice', {'choices': choices}, before, progress)
        if answer and answer.get('action') == 'select' and type(answer.get('choice_num')) is int:
            return next((i for i in peers if i['slot'] + 1 == answer['choice_num']), chosen)
    return chosen


def _shelf_action(port, before, progress, decision):
    reading = before['shop_reading']
    due = progress.get('shop_balance_due')
    if due and before['gold'] != due['before'] - due['price']:
        return None
    settings = port.settings
    leave = {'type': 'shop_leave'}
    if not strategy_value(settings, 'buy_relics', True):
        return leave
    area = _shop_area(before, progress)
    viewport = reading.get('viewport', 'absent')
    if (area is None or reading.get('balance') != before['gold']
            or viewport not in ('top', 'bottom', 'absent')):
        return None
    if reading.get('stock_state') == 'unknown':
        # Area four's mark-less orb can obscure the top row. It can never
        # authorize a purchase. A trusted viewport still permits a scroll.
        if area != 4 or viewport != 'top':
            return None
        if not progress.get('shop_bottom_floor') and before['gold'] > 0:
            return {'type': 'shop_scroll', 'target': 'bottom', 'gold': before['gold']}
        return leave
    # Preserve the serializable observation. Only the common verifier needs
    # Relic objects, and issued quotes must still match the original card.
    known = [i for i in reading['items'] if i.get('verified') is True and i.get('currency') == 'run_coins'
             and type(i.get('price')) is int and i['price'] > 0 and isinstance(i.get('name'), str)]
    if len({i.get('slot') for i in known}) != len(known):
        raise BatchStopped('shop_item_conflict')
    try:
        rows = [dict(i, relic=Relic(**i['relic'])) if i['kind'] == 'relic' else i for i in known]
        shop.calibrated_stacks(None, rows)
    except (KeyError, TypeError, ValueError):
        return None
    held = set(progress.get('owned_relic_ids', ())) | set(progress.get('known_relic_ids', ()))
    available = shop._verified_offers(rows, before['gold'], held, set(), allow_imprints=True, viewport=viewport)
    slots = {i['slot'] for i in available}
    offers = [i for i in known if i['slot'] in slots]
    fee = shop.refresh_quote(reading)
    permitted = viewport != 'bottom' and _may_refresh(settings, progress, area)
    if not permitted or not shop._refresh_within_budget(reading, fee, _refresh_minimum(settings)):
        fee = None
    # No route is available in screen-only mode. Treat area five as the last
    # opportunity unless the map explicitly says that another shop follows.
    floor = refresh_floor(known)
    lower_floor = progress.get('shop_bottom_floor')
    if type(lower_floor) is int and lower_floor > 0:
        floor = min(floor, lower_floor)
    plan = choose_shop(area=area, balance=before['gold'], offers=offers,
                       refresh_price=fee, floor=floor,
                       final_shop=before.get('final_shop', area == 5) is True)
    # The lower row has its own clickable prices. Never infer an offer from
    # the clipped headers, or refresh above a potentially affordable imprint.
    late_relic = (plan.action == 'buy' and plan.offer['kind'] == 'relic' and offer_tier(plan.offer) == 3)
    if (viewport == 'top' and not lower_floor and before['gold'] > 0 and shop.needs_lower_row(known)
            and (plan.action != 'buy' or late_relic)):
        return {'type': 'shop_scroll', 'target': 'bottom', 'gold': before['gold']}
    if viewport == 'bottom' and plan.action != 'buy':
        return {'type': 'shop_scroll', 'target': 'top', 'gold': before['gold']}
    if permitted and reading.get('refresh_known') is False and (late_relic or plan.action != 'buy'):
        return None
    if plan.action == 'buy':
        item = _same_tier_choice(port, before, progress, decision, plan.offer, offers)
        return {'type': 'shop_buy_quote', 'quote': _item_quote(reading, item)}
    if plan.action == 'refresh':
        return {'type': 'shop_refresh_quote', 'quote': {'gold': before['gold'], 'price': fee}}
    return leave


def _purchase_permitted(port, previous, progress, quote):
    """Check unpaid quotes against their shelf, including previews saved by an older version."""
    settings = getattr(port, 'settings', None)
    area = _shop_area(previous, progress)
    shelf = previous.get('shop_reading') or {}
    if (area is None or not strategy_value(settings, 'buy_relics', True)
            or type(quote.get('price')) is not int or type(quote.get('gold')) is not int
            or not 0 < quote['price'] <= quote['gold']):
        return False
    items = [item for item in shelf.get('items', ()) if item.get('slot') == quote.get('slot')
             and item.get('verified') is True and item.get('purchasable') is True]
    if len(items) != 1 or _item_quote(shelf, items[0]) != quote:
        return False
    item = items[0]
    if item['kind'] == 'role_imprint':
        return _random_imprint(item)
    if item['kind'] != 'relic' or area == 4 or shelf.get('viewport') == 'bottom':
        return False
    tier = offer_tier(item)
    if tier is None and type(quote.get('catalog_id')) is int:
        # Older previews may lack a tier but still have an exact icon identity.
        from .relic_recognition import load_catalog
        fact = load_catalog().by_id.get(quote['catalog_id'])
        if fact and (fact.mark, fact.bonus) == (quote['mark'], quote['bonus']):
            tier = fact.rarity
    if tier != 3:
        return tier in (1, 2)
    # Area five alone is not evidence that this was a leftover purchase.
    # Older checkpoints without a viewport cannot establish that the hidden
    # row was exhausted. Do not recontact the advisor or touch a paid receipt.
    if (area != 5 or previous.get('final_shop', True) is not True
            or previous.get('gold') != quote['gold'] or shelf.get('stock_state') != 'ready'
            or shelf.get('viewport') not in ('top', 'absent') or settings is None):
        return False
    if shelf['viewport'] == 'top':
        floor = progress.get('shop_bottom_floor')
        if type(floor) is not int or floor <= 0:
            return False
    if (_may_refresh(settings, progress, area) and shelf.get('refresh_enabled') is not False
            and shop.refresh_quote(shelf) is None):
        return False
    if (item.get('catalog_id') in progress.get('owned_relic_ids', ())
            or item.get('catalog_id') in progress.get('known_relic_ids', ())):
        return False
    plan = _shelf_action(port, previous, progress, None)
    if not plan or plan['type'] != 'shop_buy_quote':
        return False
    # An advisor can choose a different slot only in the same price/tier tie.
    planned = plan['quote']
    return (planned == quote or planned.get('reward_type') == quote.get('reward_type') == 26
            and planned['price'] == quote['price'] and any(
                i.get('slot') == planned['slot'] and offer_tier(i) == 3 for i in shelf['items']))


def _payment_permitted(port, before, progress, quote):
    previous = progress.get('last_before') or {}
    return (not progress.get('shop_balance_due') and _shop_area(before, progress) is not None
            and _purchase_permitted(port, previous, progress, quote))


def _refresh_permitted(port, before, progress, quote):
    settings = port.settings
    return (not progress.get('shop_balance_due')
            and _may_refresh(settings, progress, _shop_area(before, progress))
            and quote['gold'] - quote['price'] >= _refresh_minimum(settings))


def choose(port, before, progress, decision):
    state = before['shop_state']
    if state == 'shop':
        return _shelf_action(port, before, progress, decision)
    last = progress.get('last_action') or {}
    quote = last.get('quote')
    reading = before.get('shop_reading') or {}
    if state == 'exit_confirmation' and last.get('type') == 'shop_leave':
        return {'type': 'shop_leave_confirm'}
    if not quote:
        return None
    if (state == 'confirmation' and last.get('type') == 'shop_buy_quote'
            and _payment_permitted(port, before, progress, quote)):
        method = _confirm_identity(reading, quote)
        if method:
            return {'type': 'shop_buy_confirm', 'quote': dict(quote, identity_method=method)}
    if last.get('type') == 'shop_buy_confirm' and _dialog_matches(reading, quote, 'complete'):
        return {'type': 'shop_buy_close', 'quote': quote}
    if (last.get('type') == 'shop_refresh_quote' and _dialog_matches(reading, quote, 'refresh_confirmation')
            and _refresh_permitted(port, before, progress, quote)):
        return {'type': 'shop_refresh_confirm', 'quote': quote}
    return None


def dispatch(port, action, before):
    op = action['type']
    if op == 'shop_leave':
        return port.runtime.perform(port.last_scene, 'leave_shop')
    adapter = _adapter(port)
    reading = before['shop_reading']
    if op == 'shop_scroll':
        if (reading.get('viewport') not in ('top', 'bottom')
                or action != _shelf_action(port, before, getattr(port, 'progress', {}), None)):
            raise BatchStopped('shop_quote_changed')
        return adapter._scroll(reading, action['target'])
    if op == 'shop_leave_confirm':
        if reading.get('state') != 'exit_confirmation':
            raise BatchStopped('shop_exit_unknown')
        return adapter._input('exit_confirmation', reading['words']['Confirm'][0]['box'])
    quote = action['quote']
    cost = quote['price']
    progress = getattr(port, 'progress', {})
    if op == 'shop_buy_quote' and _purchase_permitted(port, before, progress, quote):
        item = next(i for i in reading['items'] if i['slot'] == quote['slot'])
        return adapter._input('shop', item['box'], name=quote['name'], price=cost, purchase_balance=quote['gold'])
    if (op == 'shop_refresh_quote' and reading.get('balance') == quote['gold']
            and _refresh_permitted(port, before, progress, quote) and shop.refresh_quote(reading) == cost
            and shop._refresh_within_budget(reading, cost, _refresh_minimum(port.settings))):
        return adapter._input('refresh', reading['words']['Refresh'][0]['box'],
                              price=cost, refresh_balance=quote['gold'])
    if (op == 'shop_buy_confirm' and _confirm_identity(reading, quote) == quote['identity_method']
            and _payment_permitted(port, before, progress,
                                   {k: v for k, v in quote.items() if k != 'identity_method'})):
        return adapter._input('confirmation', reading['words']['Confirm'][0]['box'], name=quote['name'],
                              price=cost, mark=quote['mark'], bonus=quote['bonus'],
                              catalog_id=quote['catalog_id'], identity_method=quote['identity_method'])
    if op == 'shop_buy_close' and _dialog_matches(reading, quote, 'complete'):
        name = None if quote['identity_method'] in ('native_observed_catalog', 'native_observed_icon') else quote['name']
        expected = _receipt_quote(quote)
        return adapter._input('complete', reading['words']['Confirm'][0]['box'], price=cost, name=name,
                              paid_quote={key: expected[key] for key in ('gold', 'price', 'name')},
                              full_receipt=paid_receipt_matches(before, quote))
    if (op == 'shop_refresh_confirm' and _dialog_matches(reading, quote, 'refresh_confirmation')
            and _refresh_permitted(port, before, progress, quote)):
        return adapter._input('refresh_confirmation', reading['words']['Confirm'][0]['box'],
                              price=cost, dialog_balance=quote['gold'])
    raise BatchStopped('shop_quote_changed')


def reconcile(action, before, after):
    op, scene, state = action['type'], after.get('scene'), after.get('shop_state')
    if op == 'shop_leave':
        return scene == 'map' or state == 'exit_confirmation'
    if op == 'shop_leave_confirm':
        return scene == 'map'
    reading = after.get('shop_reading') or {}
    quote = action.get('quote') or {}
    if op == 'shop_scroll':
        origin = before.get('shop_reading') or {}
        return (scene == 'shop' and state == 'shop' and reading.get('state') == 'shop'
                and reading.get('same_frame') is True and reading.get('status') == 'observed'
                and (origin.get('viewport'), action.get('target')) in (('top', 'bottom'), ('bottom', 'top'))
                and reading.get('viewport') == action['target'] and type(action.get('gold')) is int
                and origin.get('balance') == before.get('gold') == action['gold']
                == reading.get('balance') == after.get('gold'))
    if op == 'shop_buy_quote':
        return _confirm_identity(reading, quote) is not None
    if op == 'shop_buy_confirm':
        return _dialog_matches(reading, quote, 'complete')
    if op == 'shop_refresh_quote':
        return _dialog_matches(reading, quote, 'refresh_confirmation') or (
            state == 'shop' and after.get('gold') == quote['gold'] - quote['price'])
    if op == 'shop_buy_close' and quote['kind'] == 'role_imprint' and scene in _IMPRINT_RESULT:
        return True  # The outstanding debit must still be checked upon returning to the shelf.
    if op in ('shop_refresh_confirm', 'shop_buy_close'):
        return state == 'shop' and after.get('gold') == quote['gold'] - quote['price']
    return False
