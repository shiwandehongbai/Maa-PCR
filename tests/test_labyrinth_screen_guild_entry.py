from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from pcr_maa import native
from pcr_maa.labyrinth import screen_guild_entry as guild
from pcr_maa.replay import SavedImages


ROOT = Path(__file__).resolve().parents[1]
FRAMES = ROOT / '.runtime/clan-nov28/lab-onsite/frames/normalized'

# Last native OCR from the second previous-page swipe of the November 28 run.
SCROLLED_WORDS = [
    ('黎明界迷宫', [80, 21, 140, 28]), ('请选择要同行的公会。', [515, 105, 252, 31]),
    ('难度变更', [1089, 76, 72, 23]),
    ('选择', [45, 545, 64, 36]), ('之星', [46, 469, 63, 35]), ('破晓', [48, 435, 62, 30]),
    ('联恋救济院', [365, 451, 148, 36]), ('选择', [405, 545, 65, 36]),
    ('（NIGHTMARE)', [694, 472, 206, 30]), ('王宫骑士团', [724, 432, 146, 35]),
    ('选择', [764, 545, 65, 36]), ('通关！', [1021, 407, 49, 19]),
    ('拉比林斯', [1098, 452, 119, 33]), ('选择', [1125, 545, 64, 36]),
]
SCROLL_BEFORE = dict(scene='guild', visible_guild_ids=[5, 6, 7],
                     controls={'5': [369, 545, 65, 36], '6': [729, 545, 65, 36], '7': [1089, 545, 65, 36]})

DEPARTURE_WORDS = [
    ('联恋救济院誓约×1', [454,353,187,26]), ('【联恋救济院】的选择印记×1', [465,225,284,22]),
    ('获得了以下道具。', [550,100,164,27]), ('出发奖励', [582,42,115,32]), ('关闭', [606,620,62,35]),
]


def test_king_guild_departure_reads_one_wrapped_mark_in_its_reward_row():
    # The OCR result can return the continuation before its first line.
    words = [('信仰骑士×1', [454, 353, 122, 28]), ('记×1', [454, 238, 58, 24]),
             ('【王宫骑士团（NIGHTMARE）】的选择印', [465, 215, 415, 19]), *DEPARTURE_WORDS[2:]]
    view = guild.classify(words, None)
    assert view['actual_guild_id'] == 4 and view['added_relic_ids'] == [40004]
    assert guild._action_box(dict(type='opening_departure_reward_close', guild_id=4), view)
    assert guild._action_box(dict(type='opening_departure_reward_close', guild_id=3), view) is None

    ascii_brackets = words.copy()
    ascii_brackets[2] = ('[王宫骑士团(NIGHTMARE)]的选择印', words[2][1])
    assert guild.classify(ascii_brackets, None) == view

    assert guild.classify(words + [DEPARTURE_WORDS[1]], None) is None
    assert guild.classify([words[0], ('记×2', words[1][1]), *words[2:]], None) is None
    assert guild.classify([words[0], ('记×1', [500, 238, 54, 22]), *words[2:]], None) is None
    assert guild.classify([DEPARTURE_WORDS[0], *words[1:]], None) is None


def test_departure_reward_names_the_actual_guild_and_closes_only_that_guild():
    view = guild.classify(DEPARTURE_WORDS, None)
    assert view['guild_id'] == view['actual_guild_id'] == 3 and view['departure_rewards'] == {'mark':1,'oath':1}
    assert view['added_relic_ids'] == [40003]
    confirm = dict(type='confirm_departure', guild_id=3, difficulty=2)
    assert guild.reconcile(confirm, {}, view) and not guild.reconcile(dict(confirm, guild_id=1), {}, view)
    close = dict(type='opening_departure_reward_close', guild_id=3)
    assert guild._action_box(close, view) == [606,620,62,35]
    assert guild._action_box(dict(close, guild_id=1), view) is None
    assert not guild.reconcile(close, view, view)


def test_complete_departure_mark_ignores_unrelated_text_but_rejects_two_complete_marks():
    extra_box = [454, 248, 126, 24]
    view = guild.classify(DEPARTURE_WORDS, None)
    assert guild.classify([*DEPARTURE_WORDS, ('获得奖励', extra_box)], None) == view
    assert guild.classify([*DEPARTURE_WORDS, (DEPARTURE_WORDS[1][0], extra_box)], None) is None
    assert guild.classify([*DEPARTURE_WORDS, ('【未知公会】的选择印记×1', extra_box)], None) is None


def test_complete_departure_mark_cannot_override_independent_wrapped_guild_evidence():
    words = [('【美食殿堂】的选择印记×1', DEPARTURE_WORDS[1][1]), *DEPARTURE_WORDS[2:]]
    assert guild.classify(words, None)['actual_guild_id'] == 1
    words.extend([('【王宫骑士团（NIGHTMARE）】的选择印', [465, 215, 415, 19]),
                  ('记×1', [454, 238, 58, 24])])
    assert guild.classify(words, None) is None


@pytest.mark.parametrize('index,replacement', [(0, '美食殿堂誓约×1'), (0,'联恋救济院誓约×2'),
                                               (1,'【联恋救济院】的选择印记'), (4,'出发')])
def test_incomplete_or_mixed_departure_rewards_are_never_acknowledged(index, replacement):
    words = DEPARTURE_WORDS.copy()
    words[index] = (replacement, words[index][1])
    assert guild.classify(words, None) is None


def test_other_guilds_keep_their_own_departure_rewards():
    words = [(text.replace('联恋救济院','美食殿堂'),box) for text,box in DEPARTURE_WORDS if '誓约' not in text]
    view = guild.classify(words, None)
    assert view['actual_guild_id'] == 1 and view['departure_rewards'] == {'mark':1}
    assert 'added_relic_ids' not in view
    assert guild._action_box(dict(type='opening_departure_reward_close', guild_id=1), view)


@pytest.mark.parametrize('reward,expected', [('拉比林斯权能×1', [40005]), ('拉比林斯之主×1', None),
                                             ('拉比林斯权能×2', None), ('咲恋救济院誓约×1', None),
                                             ('拉比林斯之王×1', None), ('', None)])
def test_departure_binds_the_actual_single_guild_relic(reward, expected):
    words = [(text.replace('联恋救济院', '拉比林斯'), box) for text, box in DEPARTURE_WORDS[1:]]
    if reward:
        words.append((reward, DEPARTURE_WORDS[0][1]))
    view = guild.classify(words, None)
    if expected is None:
        assert view is None
    else:
        assert view['added_relic_ids'] == expected and view['departure_relic_name'] == reward[:-2]


@pytest.mark.parametrize('label,confirmed_mark', [('苍蓝子夜×1', True), ('拉比林斯权能×1', False)])
def test_guild_seven_keeps_its_mark_without_guessing_missing_catalog_ids(label, confirmed_mark):
    words = [(text.replace('联恋救济院', '恶魔伪王国军'), box) for text, box in DEPARTURE_WORDS[1:]]
    view = guild.classify([*words, (label, DEPARTURE_WORDS[0][1])], None)
    if confirmed_mark:
        assert view['actual_guild_id'] == 7 and view['departure_rewards'] == {'mark':1}
        assert 'added_relic_ids' not in view
    else:
        assert view is None


@pytest.mark.private_replay
def test_departure_reward_on_the_stopped_guild_three_game():
    path = FRAMES / 'guild3-opening-after-departure.png'
    if not path.exists():
        pytest.skip('private CN guild three departure reward is unavailable')
    resource = native.load_resource(ROOT / 'assets/resource')
    controller = SavedImages([[native.read_image(path)]])
    tasker = native.bind(resource, controller)
    try:
        progress = dict(guild_id=3,pending_action=dict(type='confirm_departure', guild_id=3))
        port = SimpleNamespace(tasker=tasker, stop=lambda: False, progress=progress,
                               settings=SimpleNamespace(difficulty=2))
        view = guild.observe(port, SimpleNamespace(kind='unknown'))
        assert view['actual_guild_id'] == 3 and guild.reconcile(progress['pending_action'], {}, view)
        action = guild.choose(port, view, progress, None)
        assert action == dict(type='opening_departure_reward_close', guild_id=3)
        assert guild.dispatch(port, action, view)['native_ok'] and len(controller.clicks) == 1
        x, y = controller.clicks[0]
        assert 605 <= x <= 670 and 618 <= y <= 656
    finally:
        native.wait_job(tasker.post_stop(), seconds=10)


def test_second_swipe_reconciles_and_selects_the_centered_saren_card():
    observed = guild.classify(SCROLLED_WORDS, None, badge=2)
    assert observed['visible_guild_ids'] == [2, 3, 4, 5]
    action = dict(type='browse_guild', direction='previous', guild_id=3, difficulty=2)
    assert guild.reconcile(action, SCROLL_BEFORE, observed)
    assert guild.reconcile(action, SCROLL_BEFORE, dict(observed, visible_guild_ids=[5]))
    assert not guild.reconcile(dict(action, direction='next'), SCROLL_BEFORE, dict(observed, visible_guild_ids=[5]))
    assert not guild.reconcile(action, SCROLL_BEFORE, SCROLL_BEFORE)
    port = SimpleNamespace(progress={'guild_id': 3}, settings=SimpleNamespace(difficulty=2))
    selection = guild.choose(port, observed, port.progress, None)
    assert selection['type'] == 'select_guild'
    assert guild._action_box(selection, observed) == [405, 545, 65, 36]


def test_incomplete_or_cross_column_name_is_not_clickable():
    altered = [(('联恋' if text == '联恋救济院' else text), box) for text, box in SCROLLED_WORDS]
    altered.append(('救济院', [490, 475, 80, 29]))
    observed = guild.classify(altered, None, badge=2)
    assert 3 not in observed['visible_guild_ids']
    assert guild._action_box(dict(type='select_guild', guild_id=3, difficulty=2), observed) is None


@pytest.mark.parametrize('line,expected', [
    ('将消耗1张迷宫通行证，与联恋救济院一起出发。', 3),
    ('将消耗1张迷宫通行证，与咲恋救济院一起出发。', 3),
    ('将消耗2张迷宫通行证，与联恋救济院一起出发。', None),
    ('将消耗1张迷宫通行证，与联恋救济院和破晓之星一起出发。', None),
    ('将消耗1张迷宫通行证，与联恋一起出发。', None),
])
def test_guild_confirmation_requires_a_unique_full_name_and_one_ticket(line, expected):
    words = [('公会选择确认', [480, 32, 180, 41]), (line, [301, 120, 650, 31]),
             ('出发', [831, 595, 55, 32])]
    observed = guild.classify(words, None)
    assert (observed['quoted_guild_id'] if observed else None) == expected


@pytest.mark.private_replay
def test_real_stopped_second_swipe_frame_matches_the_existing_intent():
    path = ROOT / ('.runtime/clan-nov28/integration/lab/app/.runtime/player-logs/labyrinth/'
                   'a3e3a45b99c142f9854ab33b53df2099/image-d5bde00ef16045b1b47bff5c0b73d4e4.png')
    if not path.exists():
        pytest.skip('private CN original of the interrupted guild scroll is unavailable')
    resource = native.load_resource(ROOT / 'assets/resource')
    controller = SavedImages([[native.read_image(path)]])
    tasker = native.bind(resource, controller)
    try:
        view = guild.probe(SimpleNamespace(tasker=tasker, stop=lambda: False))
        assert view['visible_guild_ids'] == [2, 3, 4, 5] and view['difficulty'] == 2
        assert guild.reconcile(dict(type='browse_guild', direction='previous'), SCROLL_BEFORE, view)
        assert guild._action_box(dict(type='select_guild', guild_id=3, difficulty=2), view) == [405,545,65,36]
        assert not controller.clicks and not controller.swipes
    finally:
        native.wait_job(tasker.post_stop(), seconds=10)


def test_only_a_visible_aligned_guild_control_is_selected():
    words = [('黎明界迷宫', [80, 21, 140, 28]), ('请选择要同行的公会。', [515, 105, 252, 31]),
             ('难度变更', [1070, 71, 104, 25]), ('恶魔伪王国军', [302, 450, 135, 26]),
             ('伊丽莎白牧场', [665, 450, 130, 26]), ('选择', [347, 553, 40, 24])]
    image = np.zeros((720, 1280, 3), dtype=np.uint8)
    observed = guild.classify(words, image, badge=2)
    assert observed['visible_guild_ids'] == [7]
    port = SimpleNamespace(progress={'guild_id': 7}, settings=SimpleNamespace(difficulty=2))
    action = guild.choose(port, observed, port.progress, None)
    assert action['type'] == 'select_guild'
    assert guild._action_box(action, observed) == [347, 553, 40, 24]
    assert guild._action_box(action, dict(observed, difficulty=1)) is None
    assert not guild.reconcile(action, observed, observed)
    assert guild.reconcile(action, observed, dict(scene='opening', guild_id=7, actual_guild_id=7, opening_step='select'))
    assert not guild.reconcile(action, observed, dict(scene='opening', guild_id=7, opening_step='select'))
    assert not guild.reconcile(action, observed, dict(scene='opening', guild_id=8, opening_step='select'))
    assert guild.choose(port, dict(observed, difficulty=3), port.progress, None)['type'] == 'open_difficulty'
    assert guild.classify(words[1:], image) is None


def test_confirmation_requires_the_selected_guild_and_one_ticket():
    port = SimpleNamespace(progress={'guild_id': 7}, settings=SimpleNamespace(difficulty=2))
    action = dict(type='select_guild', guild_id=7, difficulty=2)
    quote = dict(scene='guild_confirmation', quoted_guild_id=7, ticket_price=1)
    assert guild.reconcile(action, {}, quote)
    assert not guild.reconcile(action, {}, dict(quote, ticket_price=2))
    assert guild.choose(port, quote, {}, None) is None
    assert guild.choose(port, quote, {'last_action': action}, None)['type'] == 'confirm_departure'
    assert guild.choose(port, dict(quote, quoted_guild_id=8), {'last_action': action}, None) is None


def test_an_unreadable_badge_after_a_change_requires_a_fresh_radio_check():
    port = SimpleNamespace(progress={'guild_id': 7}, settings=SimpleNamespace(difficulty=2))
    view = dict(scene='guild', difficulty=None, visible_guild_ids=[7],
                controls={'open_difficulty': [1089, 76, 72, 23]})
    changed = dict(type='apply_difficulty', difficulty=2)
    selected = dict(scene='difficulty', selected_level=2, controls={'cancel': [462,622,62,34]})
    assert guild.reconcile(changed, selected, view)
    assert guild.choose(port, view, {'last_action': changed}, None)['type'] == 'open_difficulty'
    keep = guild.choose(port, selected, {}, None)
    assert keep['type'] == 'keep_difficulty' and guild.reconcile(keep, selected, view)
    assert guild.choose(port, view, {'last_action': keep}, None)['type'] == 'select_guild'


@pytest.mark.private_replay
def test_each_click_yields_only_one_input_and_requires_the_observed_successor():
    page, modal = (FRAMES / name for name in ('guild-entry.png', 'difficulty.png'))
    if not page.is_file() or not modal.is_file():
        pytest.skip('private CN guild and difficulty frames are unavailable')
    resource = native.load_resource(ROOT / 'assets/resource')
    controller = SavedImages([[native.read_image(page)], [native.read_image(modal)]])
    tasker = native.bind(resource, controller)
    port = SimpleNamespace(tasker=tasker, stop=lambda: False, progress={'guild_id': 7},
                           settings=SimpleNamespace(difficulty=3))
    try:
        before = guild.probe(port)
        action = guild.choose(port, before, port.progress, None)
        assert action['type'] == 'open_difficulty'
        receipt = guild.dispatch(port, action, before)
        assert receipt['native_ok'] and len(controller.clicks) == 1 and not controller.swipes
        after = guild.probe(port)
        assert guild.reconcile(action, before, after)
        assert not guild.reconcile(action, before, before)
    finally:
        native.wait_job(tasker.post_stop(), seconds=10)


@pytest.mark.private_replay
def test_r4_actual_label_miss_uses_the_badge_and_reaches_difficulty_once(tmp_path, monkeypatch):
    original = ROOT / ('.runtime/clan-nov28/integration/lab/app/.runtime/player-logs/labyrinth/'
                       '01e8254852f143a581ed781fe0bbd599/image-74a5254fc4cd4260a4850ae06de6ba5a.png')
    modal = FRAMES / 'difficulty.png'
    if not original.is_file() or not modal.is_file():
        pytest.skip('private November 28 original guild list or difficulty dialog missing')
    monkeypatch.setattr(native, 'RUNTIME', tmp_path / 'native')
    resource = native.load_resource(ROOT / 'assets/resource')
    controller = SavedImages([[native.read_image(original)], [native.read_image(modal)]])
    tasker = native.bind(resource, controller)
    port = SimpleNamespace(tasker=tasker, stop=lambda: False, progress={'guild_id':5},
                           settings=SimpleNamespace(difficulty=3))
    try:
        before = guild.probe(port)
        fresh = guild.probe(port)
        assert fresh['guild_read_id'] > 0 and fresh['guild_read_id'] != before['guild_read_id']
        assert before['scene'] == 'guild' and before['difficulty'] == 2 and before['visible_guild_ids'] == [1,2,3]
        action = guild.choose(port, before, port.progress, None)
        assert action['type'] == 'open_difficulty'
        left, top, w, h = guild._action_box(action, before)
        # ADB accepted the old (1139,97) on the caption; a manual click at
        # (1126.67,52) opened this exact dialog earlier on the same CN client.
        assert left <= 1126.67 < left+w and top <= 52 < top+h
        assert not (left <= 1139 < left+w and top <= 97 < top+h)
        assert not guild.reconcile(action, before, fresh)
        assert guild.dispatch(port, action, before)['native_ok']
        opened = guild.probe(port)
        assert opened['guild_read_id'] > 0 and guild.reconcile(action, before, opened)
        assert opened['selected_level'] == 2 and 3 in opened['levels']
        assert guild.choose(port, opened, port.progress, None)['type'] == 'pick_difficulty'
        assert len(controller.clicks) == 1 and not controller.swipes
        x, y = controller.clicks[0]
        assert left <= x <= left+w and top <= y <= top+h
    finally:
        native.stop_tasker(tasker)


@pytest.mark.private_replay
@pytest.mark.parametrize('filename,scene', [('guild-entry.png','guild'), ('difficulty.png','difficulty'),
                                          ('lab-home-stable.png', None)])
def test_guild_and_difficulty_on_current_cn_client(filename, scene):
    path = FRAMES / filename
    if not path.exists():
        pytest.skip(f'private CN frame {filename} is unavailable')
    resource = native.load_resource(ROOT / 'assets/resource')
    tasker = native.bind(resource, SavedImages([[native.read_image(path)]]))
    try:
        view = guild.probe(SimpleNamespace(tasker=tasker, stop=lambda: False))
        if scene is None:
            assert view is None
        elif scene == 'guild':
            assert view and view['scene'] == 'guild' and view['difficulty'] == 2
            assert view['visible_guild_ids'] == [7, 8, 9]
        else:
            assert view and view['scene'] == 'difficulty'
            assert view['selected_level'] == 2 and view['levels'] == [2, 3, 4, 5]
    finally:
        native.wait_job(tasker.post_stop(), seconds=10)
