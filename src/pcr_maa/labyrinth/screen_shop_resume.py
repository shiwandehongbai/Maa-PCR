"""Reconcile an interrupted relic purchase without issuing its confirmation again."""
from pathlib import Path

from .. import ocr_texts
from .batch import BatchStopped
from .screen_archived_join import _runs
from .screen_event_battle_trace import _frame, _read
from .screen_event_join_trace import _action, _click, closed_tasks
from .screen_move_resume import _digest
from .screen_shop import (_receipt_quote, observed_fields, paid_receipt_matches,
                          saved_unpaid_relic_quote, unpaid_relic_quote_matches)


def pending_payment(state, pending):
    """Bind the actual pay intent to the settled shelf selection and both previews."""
    action = pending.get('action') or {}
    payment = action.get('quote')
    if (action.get('type') != 'shop_buy_confirm' or not isinstance(payment, dict)
            or not saved_unpaid_relic_quote(state, payment=payment)
            or not unpaid_relic_quote_matches(pending.get('before'), _receipt_quote(payment))):
        return None
    return payment


def _receipt_chain(tasks, before, payment):
    # One scene and one dedicated shop read per observation. Any other action
    # after the single confirmed purchase invalidates the recovered receipt.
    if (len(tasks) < 8 or len(tasks) % 2 or tasks[-1]['entry'] != 'MaaTaskerPostStop'
            or tasks[0]['entry'] != 'LabySceneObserved' or tasks[1]['entry'] != 'LabyShopStateObserved'
            or tasks[2]['entry'] != 'LabyShopActionOnce'):
        return None
    preview = _action(tasks[1], 'DoNothing')
    click = _action(tasks[2], 'Click')
    if (not _action(tasks[0], 'DoNothing') or not preview or not click
            or _read(preview, tasks[1]['entry']) != before['shop_reading']
            or not _click(click, 'LabyShopActionControl', ocr_texts.text('common.confirm'))):
        return None
    guard = _read(click, 'LabyShopActionGuard')
    if not unpaid_relic_quote_matches(dict(before, shop_reading=guard), _receipt_quote(payment)):
        return None
    for scene, page in zip(tasks[3:-1:2], tasks[4:-1:2], strict=True):
        if scene['entry'] != 'LabySceneObserved' or page['entry'] != 'LabyShopStateObserved':
            return None
        frame_node, shop_node = _action(scene, 'DoNothing'), _action(page, 'DoNothing')
        if not frame_node or not shop_node:
            return None
        frame = _frame(_read(frame_node, scene['entry']))
        view = observed_fields(_read(shop_node, page['entry']))
        if not frame or not paid_receipt_matches(view, payment):
            return None
    return dict(payment_task=tasks[2]['id'], receipt_task=page['id'], receipt_frame=frame,
                reading=view['shop_reading'])


def read_closed_receipt(app_root, row, payment, checkpoint):
    """Only a closed log tied to the exact pre-click frame can explain a dismissed receipt."""
    before = row['pending']['before']
    found = []
    for owner in _runs(Path(app_root) / '.runtime/labyrinth-work/runs'):
        checkpoint()
        try:
            chain = closed_tasks(owner, row['binding']['device'], before['frame'], 'shop_confirmation')
            if not chain:
                continue
            proof = _receipt_chain(chain[0], before, payment)
            if proof:
                found.append(dict(proof, owner=owner.name, sha256=chain[1], source=before['frame']))
        except (AttributeError, BatchStopped, KeyError, OSError, TypeError, ValueError):
            continue
    if len(found) == 1:
        return dict(found[0], operation_id=row['pending']['id'], binding=row['binding'],
                    run_id=row['run_id'], revision=row['revision'])


def debited_shelf(state, payment, view):
    """Require a fresh post-debit shelf and the exact series gain on a surviving item."""
    reading = view.get('shop_reading')
    balance = payment['gold'] - payment['price']
    if (view.get('handler') != 'shop' or view.get('scene') != 'shop' or view.get('shop_state') != 'shop'
            or not _digest(view.get('frame')) or not isinstance(reading, dict)
            or reading.get('source') != 'maa' or reading.get('same_frame') is not True
            or reading.get('status') != 'observed' or reading.get('state') != 'shop'
            or any(type(value) is not int or value != balance for value in (view.get('gold'), reading.get('balance')))
            or not isinstance(reading.get('items'), list)):
        return False
    old = state['last_before']['shop_reading']['items']
    current = reading['items']
    if any(not isinstance(item, dict) or item.get('catalog_id') == payment['catalog_id'] for item in current):
        return False
    target = next(item for item in old if item.get('slot') == payment['slot'])
    count = target.get('current_stacks')
    if type(count) is not int or count < 0 or count + payment['bonus'] > 30:
        return False
    for item in old:
        if (item.get('slot') == payment['slot'] or item.get('kind') != 'relic'
                or (item.get('relic') or {}).get('mark') != payment['mark']
                or item.get('current_stacks') != count or item.get('identity_source') != 'static_icon'
                or item.get('verified') is not True or type(item.get('catalog_id')) is not int):
            continue
        matches = [other for other in current if other.get('catalog_id') == item['catalog_id']]
        if (len(matches) == 1 and matches[0].get('verified') is True
                and all(matches[0].get(k) == item.get(k) for k in ('kind', 'price', 'catalog_name', 'identity_source'))
                and (matches[0].get('relic') or {}).get('mark') == payment['mark']
                and matches[0].get('current_stacks') == count + payment['bonus']):
            return True
    return False


def recheck_payment(store, binding, pending, initial, seen):
    payment = pending_payment(store.state, pending)
    if not payment or not binding or binding != store.binding:
        raise BatchStopped('screen_old_run_resume_unknown')
    proof = initial.get('closed_shop_receipt')
    if proof is None:
        if all(paid_receipt_matches(view, payment) for view in (initial, seen)):
            return None
    elif (isinstance(proof, dict) and proof.get('binding') == binding and proof.get('run_id') == store.run_id
          and proof.get('operation_id') == pending['id'] and proof.get('revision') == store.revision
          and proof.get('source') == pending['before']['frame'] and _digest(proof.get('sha256'))
          and _digest(proof.get('receipt_frame')) and isinstance(proof.get('reading'), dict)
          and paid_receipt_matches(observed_fields(proof['reading']), payment)
          and all(debited_shelf(store.state, payment, view) for view in (initial, seen))):
        return proof
    raise BatchStopped('screen_old_run_resume_unknown')
