"""Python-generated labyrinth nodes register their OCR evidence at build time."""
from types import SimpleNamespace as NS

import pytest

from pcr_maa import ocr_texts
from pcr_maa.labyrinth import (character_recognition, game_session, links, profile, recruit,
                               relics, rewards, roster, scene, session, shop_execution)


@pytest.fixture(autouse=True)
def _clean_evidence():
    ocr_texts.clear_evidence()
    yield
    ocr_texts.clear_evidence()


def _keys(name):
    return [entry['ocrKey'] for entry in ocr_texts.evidence_for(name)]


class _Resource:
    def get_node_data(self, name):
        return {'name': name}

    def override_pipeline(self, payload):
        return True


def test_scene_evidence_is_rebuilt_after_clear():
    scene.scene_pipeline()
    assert _keys('LabySceneWord_WIN') == ['common.win']
    assert _keys('LabySceneWord_BOSS_TAB2') == ['labyrinth.team.boss_tab']
    assert ocr_texts.evidence_for('LabySceneWord_BOSS_TAB2')[0]['expected'] == '^队伍2$'
    assert _keys('LabyDataUpdateBody') == ['labyrinth.data_update.body']
    assert set(_keys('LabySceneBattleWords')) == {
        'common.win', 'common.lose', 'labyrinth.battle_defeat_title'}
    assert _keys('LabySceneBossMemberStrip') == ['labyrinth.team.boss_strip']
    # A session start clears evidence; the next build must register it again.
    ocr_texts.clear_evidence()
    scene.scene_pipeline()
    assert _keys('LabySceneWord_WIN') == ['common.win']


def test_session_and_game_session_evidence():
    session.title_pipeline(123456)
    assert _keys('LabyClientTitleStartLabel') == ['labyrinth.title.start']
    session.notice_pipeline()
    assert _keys('LabyClientNoticeTitle') == ['labyrinth.notice.title']
    game_session.game_session_pipeline(123456)
    assert _keys('LabyClientTitlePlayerId') == ['labyrinth.title.player_id_any']
    assert _keys('LabyClientDataDownloadConfirmLabel') == ['common.confirm']
    assert _keys('LabyClientAdventureLabel') == ['home.tab.adventure']
    assert _keys('LabyClientMainMenuProfileLabel') == ['labyrinth.profile.title']


def test_template_guards_register_their_params():
    fire = links._offer(0, (links.Word('火属性的随机印记', links.NAME_ROIS[0], .95),),
                        (links.Word('火属性的随机印记×3', links.QUANTITY_ROIS[0], .95),),
                        (links.Word('选择', links.BUTTON_ROIS[0], .95),), remaining=2)
    dark = links._offer(1, (links.Word('暗属性的随机印记', links.NAME_ROIS[1], .95),),
                        (links.Word('暗属性的随机印记×1', links.QUANTITY_ROIS[1], .95),),
                        (links.Word('选择', links.BUTTON_ROIS[1], .95),), remaining=2)
    light = links._offer(2, (links.Word('光属性的随机印记', links.NAME_ROIS[2], .95),),
                         (links.Word('光属性的随机印记×2', links.QUANTITY_ROIS[2], .95),),
                         (links.Word('选择', links.BUTTON_ROIS[2], .95),), remaining=2)
    links.selection_override((fire, dark, light), 0)
    assert ocr_texts.evidence_for('LabyLinkRemaining') == [{
        'ocrKey': 'labyrinth.offer.remaining_exact', 'language': 'zh-Hans',
        'expected': '^还剩\\s*2\\s*次$'}]
    assert ocr_texts.evidence_for('LabyLinkGuardQuantity0')[0]['expected'] == (
        '^火属性的随机印记[×?？xX*]?3$')


def test_owned_and_recruit_guards_register_at_each_call():
    with rewards.joined_guard(NS(resource=_Resource()), NS(words=({'text': '比莉斯塔(超负荷)'},))):
        pass
    assert _keys('LabyRoleRewardJoinedMessage') == ['labyrinth.joined.message']
    with recruit.pair_guard(NS(resource=_Resource()),
            recruit.RecruitPair(('坦克型', '治疗型'), 1101, (11011, 11012))):
        pass
    assert ocr_texts.evidence_for('LabyRecruitClass0') == [{
        'ocrKey': 'labyrinth.recruit.class_guard', 'language': 'zh-Hans',
        'expected': '^坦克型职能的$'}]


def test_table_builders_register_their_nodes():
    roster.roster_pipeline()
    assert _keys('LabyRosterTitle') == ['labyrinth.roster.title']
    assert _keys('LabyRosterAll') == ['common.filter_all']
    profile.profile_pipeline()
    assert _keys('LabyClientProfileGenerate') == ['labyrinth.profile.generate']
    shop_execution.shop_pipeline()
    assert _keys('LabyShopRead_Buy1') == ['common.buy']
    assert _keys('LabyShopRead_QuoteBalance') == ['labyrinth.shop.balance_or_currency']
    relics.relic_pipeline()
    assert _keys('LabyRelicTitle') == ['labyrinth.offer.title']
    assert _keys('LabyRelicButton2') == ['labyrinth.select']
    character_recognition.character_pipeline('T')
    assert _keys('TopeningFilterALL') == ['common.filter_all']
    assert _keys('TBossTabLabel2') == ['labyrinth.team.boss_tab']


def test_resolved_owner_node_keeps_normalized_maa_schema():
    from pcr_maa import native
    resource = native.load_resource(cpu_only=True)
    tasker = NS(resource=resource)
    node = scene._resolved_owner_node(tasker, 'LabyNormalChallengeButton', alias='LabySceneActionControl')
    assert node['recognition']['type'] == 'OCR'
    assert node['recognition']['param']['expected'] == ['^挑战$']
    assert _keys('LabySceneActionControl') == ['common.challenge']
    compact = scene._resolved_owner_node(tasker, 'LabyCompactChallengeMap')
    assert compact['recognition']['param']['expected'] == ['^地图$']
    assert _keys('LabyCompactChallengeMap') == ['labyrinth.compact_map']


def test_resolved_owner_node_rejects_unresolved_placeholder():
    class Resource:
        def get_node_data(self, name):
            return {'recognition': {'type': 'OCR', 'param': {'expected': ['(?!)']}}}

    with pytest.raises(ocr_texts.OcrTextError, match='ocr_placeholder_without_key'):
        scene._resolved_owner_node(NS(resource=Resource()), 'LabyNormalChallengeButton')
