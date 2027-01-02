from copy import deepcopy
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
from pcr_maa.labyrinth.screen_event_gold import (
    arena_offer, attach_arena_ocr, attach_event_offer_ocr, direct_event_offer, direct_quote_matches)


FRAME = 'ab' * 32
TITLE = [281, 72, 718, 86]
CARDS = [[217, 144, 410, 417], [652, 144, 410, 417]]


def word(text, x, y, width):
    return dict(text=text, box=[x, y, width, 16])


def observed():
    # Transcribed text/positions from guild5-first-event-offer.png at 1280x720.
    words = [word('3,570', 994, 28, 57), word('发现了魔物们聚集的斗技场！', 456, 105, 360),
             word('向战斗格子（普通难度）的', 332, 479, 246), word('敌人发起挑战', 393, 506, 121),
             word('＋阿尔法金币×200', 368, 526, 181), word('与强敌战斗真是令人兴奋！', 685, 217, 269),
             word('向战斗格子（极难）的', 725, 480, 202), word('敌人发起挑战', 766, 505, 120),
             word('＋阿尔法金币', 739, 525, 126), word('×', 868, 524, 12), word('300', 882, 524, 33)]
    controls = [dict(choice_id=11051+i, slot=i, enabled_confidence=.8) for i in range(2)]
    actions = [dict(type='event_select', event_id=1105, choice_id=c['choice_id']) for c in controls]
    return words, dict(scene='event', frame=FRAME, event_id=1105, controls=controls, candidate_actions=actions)


class TestArenaOffer(unittest.TestCase):
    def test_two_cards_match_their_own_text_not_the_purse_or_catalogue(self):
        words, before = observed()
        attach_arena_ocr(before['controls'], words, TITLE, CARDS, FRAME, self.fail)
        for action, amount, kind in zip(before['candidate_actions'], (200, 300), ('normal_challenge', 'ex_challenge')):
            self.assertEqual(arena_offer(before, action), dict(event_id=1105, choice_id=action['choice_id'],
                             offer_frame=FRAME, amount=amount, challenge_kind=kind))
        words[-1]['text'] = '725'
        attach_arena_ocr(before['controls'], words, TITLE, CARDS, FRAME, self.fail)
        self.assertEqual(arena_offer(before, before['candidate_actions'][1])['amount'], 725)

    def test_arena_misread_last_digit_is_not_punctuation(self):
        words, before = observed()
        words[4]['text'] = '＋阿尔法金币×20O'
        attach_arena_ocr(before['controls'], words, TITLE, CARDS, FRAME, lambda rect: [])
        self.assertIsNone(arena_offer(before, before['candidate_actions'][0]))

    def test_ambiguous_amount_layout_and_missing_title(self):
        words, before = observed()
        # The missing amount crosses the left boundary of the right card.
        words[-1]['box'][0] = CARDS[1][0] - 1
        for bad in (words, words + [word('＋阿尔法金币×35', 802, 548, 75)]):
            view = deepcopy(before)
            retries = []
            def retry(rect):
                retries.append(rect)
                return []
            attach_arena_ocr(view['controls'], bad, TITLE, CARDS, FRAME, retry)
            self.assertEqual(retries, [CARDS[1]])
            self.assertIsNone(arena_offer(view, view['candidate_actions'][1]))
        words[1]['text'] = '另一个事件'
        attach_arena_ocr(before['controls'], words, TITLE, CARDS, FRAME, self.fail)
        self.assertIsNone(arena_offer(before, before['candidate_actions'][0]))

    def test_same_frame_scoped_read_rejects_other_choice_and_legacy_records(self):
        words, before = observed()
        selected = before['candidate_actions'][1]
        self.assertIsNone(arena_offer(before, selected))
        def scoped(rect):
            self.assertEqual(rect, CARDS[1])
            return words[-5:]
        attach_arena_ocr(before['controls'], words[:-3], TITLE, CARDS, FRAME, scoped)
        self.assertEqual(arena_offer(before, selected)['amount'], 300)
        self.assertIsNone(arena_offer(before, dict(selected, event_id=1117)))
        before['controls'][1]['enabled_confidence'] = 0
        self.assertIsNone(arena_offer(before, selected))
        before['controls'][1]['enabled_confidence'] = .8
        before['frame'] = 'ef' * 32
        self.assertIsNone(arena_offer(before, selected))


class TestGuildOffer(unittest.TestCase):
    def setUp(self):
        # R190 LabySceneObserved, received 2026-11-28 22:06:23.345: filtered words and boxes.
        self.frame = 'dd3e1cdb186513a5ecd8772559c34e1c03d1d393aa56f736e414b42d8048b6a3'
        self.words = [dict(text=text, box=box) for text, box in [
            ('这里是公会管理协会！请问要找什么样的伙伴？', [345, 103, 578, 28]),
            ('+阿尔法金币×200', [368, 521, 176, 23]), ('想要坦克型', [392, 204, 120, 25]),
            ('坦克型职能的', [392, 480, 124, 24]), ('成为伙伴！', [393, 228, 108, 25]),
            ('随机印记×2', [399, 503, 115, 21]), ('+阿尔法金币×200', [737, 520, 178, 25]),
            ('想要治疗型', [762, 203, 124, 29]), ('治疗型职能的', [762, 479, 127, 29]),
            ('成为伙伴！', [763, 229, 110, 25]), ('随机印记×2', [769, 503, 114, 22]),
            ('地图', [1100, 71, 44, 22])]]
        self.controls = [dict(slot=i, choice_id=11011+i, enabled_confidence=.59) for i in range(2)]
        self.actions = [dict(type='event_select', event_id=1101, choice_id=c['choice_id']) for c in self.controls]
        self.before = dict(scene='event', event_id=1101, frame=self.frame, controls=self.controls,
                           candidate_actions=self.actions)

    def test_captured_options_quote_imprints_and_currency(self):
        attach_event_offer_ocr(self.controls, self.words, TITLE, CARDS, self.frame, self.fail)
        for action, role in zip(self.actions, ('坦克型', '治疗型')):
            quote = direct_event_offer(self.before, action)
            self.assertEqual(quote, dict(event_id=1101, choice_id=action['choice_id'], offer_frame=self.frame,
                offer_description=f'想要{role}成为伙伴！{role}职能的随机印记×2+阿尔法金币×200',
                amount=200, role_type=role, imprint_count=2))
            self.assertTrue(direct_quote_matches(quote))
            for invalid in (dict(quote, amount=400), dict(quote, imprint_count=1), dict(quote, event_id=1105),
                            dict(quote, choice_id=11022), dict(quote, role_type='攻击型'),
                            dict(quote, offer_frame=''), dict(quote, imprint_count=True)):
                self.assertFalse(direct_quote_matches(invalid))

    def test_guild_misread_last_digit_is_not_punctuation(self):
        self.words[1]['text'] = '+阿尔法金币×20O'
        attach_event_offer_ocr(self.controls, self.words, TITLE, CARDS, self.frame, lambda rect: [])
        self.assertIsNone(direct_event_offer(self.before, self.actions[0]))

    def test_labels_and_other_cards_do_not_supply_missing_terms(self):
        self.controls[0]['label'] = '想要坦克型成为伙伴！'
        self.assertIsNone(direct_event_offer(self.before, self.actions[0]))
        self.words[1]['text'] = '+阿尔法金币×375'
        self.words[5]['text'] = '随机印记×4'
        attach_event_offer_ocr(self.controls, self.words, TITLE, CARDS, self.frame, self.fail)
        quote = direct_event_offer(self.before, self.actions[0])
        self.assertEqual((quote['amount'], quote['imprint_count']), (375, 4))
        self.controls[0]['slot'] = 1
        self.assertIsNone(direct_event_offer(self.before, self.actions[0]))
        self.controls[0]['slot'] = 0
        self.controls[0]['guild_offer_ocr'] = self.controls[1]['guild_offer_ocr']
        self.assertIsNone(direct_event_offer(self.before, self.actions[0]))


if __name__ == '__main__':
    unittest.main()
