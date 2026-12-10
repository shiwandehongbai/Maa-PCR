from types import SimpleNamespace

import pytest

from pcr_maa.labyrinth import screen_free_roles as free
from pcr_maa.labyrinth.batch import BatchStopped


class Characters:
    def __init__(self):
        self.cards = ['1001', '1002', '1003']
        self.selected = []
        self.required = 2
        self.thumb = .12
        self.party = 20
        self.untrusted = set()
        self.inputs = []

    def run(self, suffix, params, *, input=False):
        if input:
            self.inputs.append((suffix, params))
            if suffix == 'InviteOnce':
                self.party += len(params.get('expected_selected') or ())
            return None, {'native_ok': True}
        cards = []
        for index, key in enumerate(self.cards):
            trusted = index not in self.untrusted
            cards.append(dict(character_id=key if trusted else None, trusted=trusted,
                              selected=key in self.selected))
        return dict(stable=True, count=len(self.selected), required_count=self.required, filter='ALL',
                    cards=cards, party_count=self.party,
                    scrollbar=dict(visible=True, can_scroll=True, position=self.thumb)), {}


def setup_port(monkeypatch):
    ratings = {'1001': 2, '1002': 5, '1003': 4, '1004': 7, '100101': 8}
    optimizer = SimpleNamespace(profiles={key: SimpleNamespace(rating=value) for key, value in ratings.items()})
    monkeypatch.setattr(free, 'configured_optimizer', lambda strategy: optimizer)
    return SimpleNamespace(characters=Characters(), settings=None, progress={'owned_unit_ids': [100201]})


def read(port):
    return free.observe(port, SimpleNamespace(kind='free_role_reward'))


def test_recruit_verifies_selected_characters_and_separate_invitation(monkeypatch):
    port = setup_port(monkeypatch)
    view = read(port)
    first = free.choose(port, view, port.progress, None)
    assert first == {'type': 'free_role_toggle', 'unit_id': 100301}
    assert free.dispatch(port, first, view) == {'native_ok': True}
    assert port.characters.inputs == [('ToggleOnce', dict(mode='toggle', event_free=True,
                                                         role_id='1003', expected_selected=[], page='opening'))]
    port.characters.selected = ['1001']
    assert not free.reconcile(first, view, read(port))
    port.characters.selected = ['1003']
    next_view = read(port)
    assert free.reconcile(first, view, next_view)
    second = free.choose(port, next_view, port.progress, None)
    assert second == {'type': 'free_role_toggle', 'unit_id': 100101}
    free.dispatch(port, second, next_view)
    port.characters.selected = ['1001', '1003']
    ready = read(port)
    assert free.reconcile(second, next_view, ready)
    invite = free.choose(port, ready, port.progress, None)
    assert invite == {'type': 'free_role_invite', 'unit_ids': [100101, 100301]}
    assert not free.reconcile(invite, ready, {'scene': 'map'})
    assert not free.reconcile(invite, ready, {'scene': 'joined', 'added_unit_ids': [100101]})
    assert free.reconcile(invite, ready, {'scene': 'joined', 'added_unit_ids': [100101, 100301]})
    assert 'added_unit_ids' not in ready and 'owned_unit_ids' not in ready


def test_unknown_hidden_selection_must_be_recovered_from_verified_scroll(monkeypatch):
    port = setup_port(monkeypatch)
    port.characters.cards = ['1002', '1003']
    port.characters.selected = ['1003']
    view = read(port)
    swipe = free.choose(port, view, port.progress, None)
    assert swipe == {'type': 'free_role_scroll'}
    free.dispatch(port, swipe, view)
    assert not free.reconcile(swipe, view, read(port))
    port.characters.cards, port.characters.thumb = ['1002', '1004'], .27
    advanced = read(port)
    assert free.choose(port, advanced, port.progress, None) is None
    assert free.reconcile(swipe, view, advanced)
    port.progress['last_after'] = advanced
    assert read(port)['free_selected_unit_ids'] == [100301]
    assert free.choose(port, read(port), port.progress, None)['unit_id'] == 100401
    with pytest.raises(BatchStopped, match='free_role_action_unbound'):
        free.dispatch(port, {'type': 'free_role_toggle', 'unit_id': 100201}, read(port))


def test_new_picker_must_show_previous_choices_removed(monkeypatch):
    port = setup_port(monkeypatch)
    port.characters.required = 1
    port.characters.selected = ['1001']
    before = read(port)
    invite = free.choose(port, before, port.progress, None)
    port.characters.selected = []
    assert not free.reconcile(invite, before, read(port))
    port.characters.cards = ['1002', '1003']
    assert free.reconcile(invite, before, read(port))


def test_party_counter_confirms_the_next_picker_when_a_portrait_is_unreadable(monkeypatch):
    port = setup_port(monkeypatch)
    port.characters.required = 1
    port.characters.selected = ['1001']
    before = read(port)
    invite = free.choose(port, before, port.progress, None)
    assert invite['type'] == 'free_role_invite' and invite['unit_ids'] == [100101]
    # The invitation is applied (party +1) and the next picker still has an
    # unreadable portrait, so the physical-removal rule cannot confirm it.
    port.characters.party += 1
    port.characters.selected = []
    port.characters.cards = ['1002', '1003']
    port.characters.untrusted = {1}
    after = read(port)
    assert after['all_cards_identified'] is False
    assert free.reconcile(invite, before, after) is True


def test_unchanged_party_counter_still_rejects_the_next_picker(monkeypatch):
    port = setup_port(monkeypatch)
    port.characters.required = 1
    port.characters.selected = ['1001']
    before = read(port)
    invite = free.choose(port, before, port.progress, None)
    port.characters.selected = []
    port.characters.cards = ['1002', '1003']
    port.characters.untrusted = {1}
    after = read(port)
    assert after['all_cards_identified'] is False
    assert free.reconcile(invite, before, after) is False


def test_six_digit_character_key_survives_native_recheck(monkeypatch):
    port = setup_port(monkeypatch)
    port.characters.cards = ['100101', '1002']
    view = read(port)
    action = free.choose(port, view, port.progress, None)
    free.dispatch(port, action, view)
    assert action['unit_id'] == 100101 and port.characters.inputs[-1][1]['role_id'] == '100101'
    port.characters.selected = ['100101']
    assert free.reconcile(action, view, read(port))
    port.characters.cards = ['1001', '100101']
    assert read(port) is None
