"""Unit tests for the central OCR text catalog (phase 1 mechanism)."""
import json
from types import SimpleNamespace

import pytest

from pcr_maa import native, ocr_texts
from pcr_maa.ocr_texts import OcrTextError

PLACEHOLDER = ocr_texts.PLACEHOLDER_EXPECTED


def write_config(tmp_path, **overrides):
    document = {
        'schemaVersion': 1,
        'languages': ['zh-Hans'],
        'shared': {},
        'texts': {},
        'templates': {},
        'roiOverrides': {},
    }
    document.update(overrides)
    path = tmp_path / 'ocr-texts.json'
    path.write_text(json.dumps(document, ensure_ascii=False), encoding='utf-8')
    return path


def sample_catalog(tmp_path):
    return write_config(
        tmp_path,
        languages=['zh-Hans', 'zh-Hant'],
        shared={'common.next': '^NEXT$', 'common.win': '(?i)^WIN!?$', 'common.generic': '^\\d{1,3}$'},
        texts={
            'common.confirm': {'zh-Hans': '^确认$', 'zh-Hant': '^確認$'},
            'home.tab.adventure': {'zh-Hans': '^冒险$', 'zh-Hant': '^冒險$'},
        },
        templates={
            'guide.stage_label': {
                'zh-Hans': '^红焰深域\\s*{area}\\s*[-－—]\\s*{level}$',
                'zh-Hant': '^紅焰深域\\s*{area}\\s*[-－—]\\s*{level}$',
            },
            'link.quantity': {
                'zh-Hans': '^{name}\\s*[×x]\\s*\\d+$',
                'zh-Hant': '^{name}\\s*[×x]\\s*\\d+$',
            },
        },
    )


def test_shipped_catalog_skeleton_is_valid():
    catalog = ocr_texts.load_catalog()
    assert catalog.schema_version == 1
    assert catalog.languages == ('zh-Hans',)
    assert catalog.keys()  # populated by the pipeline migration
    assert 'common.confirm' in catalog.keys()
    assert {'common.next', 'common.win'} <= set(catalog.shared)
    assert dict(catalog.roi_overrides) == {}
    assert ocr_texts.session_language(channel='cn-bilibili') == 'zh-Hans'
    assert ocr_texts.session_language() == 'zh-Hans'  # only one declared language
    evidence = ocr_texts.load_catalog(native.ROOT / 'assets/ocr-texts/ocr-texts.json')
    assert evidence.path.name == 'ocr-texts.json'


@pytest.mark.parametrize(
    ('overrides', 'code'),
    [
        ({'schemaVersion': 2}, 'ocr_text_schema_version'),
        ({'languages': []}, 'ocr_text_languages_invalid'),
        ({'languages': ['zh-Hans', 'zh-Hans']}, 'ocr_text_language_duplicate'),
        ({'languages': ['bad lang']}, 'ocr_text_language_invalid'),
        ({'shared': []}, 'ocr_text_shared_not_object'),
        ({'texts': {'Confirm': {'zh-Hans': '^确认$'}}}, 'ocr_text_invalid_key'),
        ({'languages': ['zh-Hans', 'zh-Hant'], 'texts': {'common.confirm': {'zh-Hans': '^确认$'}}},
         'ocr_text_missing_language'),
        ({'texts': {'common.confirm': {'ja-JP': '^確認$'}}}, 'ocr_text_unknown_language'),
        ({'shared': {'common.confirm': '^确认($'}}, 'ocr_text_pattern_invalid'),
        ({'texts': {'common.confirm': {'zh-Hans': '^{name}$'}}}, 'ocr_text_placeholder_in_static_text'),
        ({'templates': {'guide.stage': {'zh-Hans': '^红焰深域$'}}}, 'ocr_text_template_without_placeholder'),
        ({'languages': ['zh-Hans', 'zh-Hant'],
          'templates': {'guide.stage': {'zh-Hans': '^红焰深域\\s*{area}$', 'zh-Hant': '^紅焰深域\\s*{level}$'}}},
         'ocr_text_template_placeholder_mismatch'),
        ({'roiOverrides': {'Node': {'zh-Hans': [1, 2, 3, 4]}}}, 'ocr_text_roi_overrides_reserved_empty'),
    ],
)
def test_schema_rejections(tmp_path, overrides, code):
    path = write_config(tmp_path, **overrides)
    with pytest.raises(OcrTextError, match=code):
        ocr_texts.load_catalog(path)


def test_schema_rejects_unknown_and_missing_top_level_keys(tmp_path):
    path = write_config(tmp_path, extra=1)
    with pytest.raises(OcrTextError, match='ocr_text_config_unknown_keys'):
        ocr_texts.load_catalog(path)
    document = json.loads(path.read_text(encoding='utf-8'))
    del document['extra']
    del document['templates']
    path.write_text(json.dumps(document, ensure_ascii=False), encoding='utf-8')
    with pytest.raises(OcrTextError, match='ocr_text_config_missing_keys'):
        ocr_texts.load_catalog(path)


def test_unanchored_and_inline_flag_patterns_are_preserved(tmp_path):
    catalog = ocr_texts.load_catalog(write_config(
        tmp_path, languages=['zh-Hans'],
        texts={'preset.title': {'zh-Hans': '主线关卡'},
               'common.win': {'zh-Hans': '(?i)^WIN!?$'},
               'rewards.cost': {'zh-Hans': '宝石|购买|支付'}}))
    assert ocr_texts.text('preset.title', language='zh-Hans', catalog=catalog) == '主线关卡'
    assert ocr_texts.text('common.win', language='zh-Hans', catalog=catalog) == '(?i)^WIN!?$'
    assert ocr_texts.text('rewards.cost', language='zh-Hans', catalog=catalog) == '宝石|购买|支付'


def test_schema_rejects_duplicate_keys_and_bad_json(tmp_path):
    path = tmp_path / 'dup.json'
    path.write_text('{"schemaVersion": 1, "schemaVersion": 1}', encoding='utf-8')
    with pytest.raises(OcrTextError, match='ocr_text_config_invalid_json'):
        ocr_texts.load_catalog(path)
    path = tmp_path / 'broken.json'
    path.write_text('{', encoding='utf-8')
    with pytest.raises(OcrTextError, match='ocr_text_config_invalid_json'):
        ocr_texts.load_catalog(path)
    with pytest.raises(OcrTextError, match='ocr_text_config_unreadable'):
        ocr_texts.load_catalog(tmp_path / 'missing.json')


def test_texts_and_templates_cannot_share_a_key(tmp_path):
    path = write_config(tmp_path, languages=['zh-Hans'],
                        shared={'common.confirm': '^确认$'},
                        texts={'common.confirm': {'zh-Hans': '^确认$'}},
                        templates={'common.confirm': {'zh-Hans': '^{name}$'}})
    with pytest.raises(OcrTextError, match='ocr_text_key_in_texts_and_templates'):
        ocr_texts.load_catalog(path)


def test_resolution_priority_and_constraints(tmp_path):
    catalog = ocr_texts.load_catalog(sample_catalog(tmp_path))
    assert ocr_texts.text('common.confirm', language='zh-Hans', catalog=catalog) == '^确认$'
    assert ocr_texts.text('common.confirm', language='zh-Hant', catalog=catalog) == '^確認$'
    assert ocr_texts.text('common.next', language='zh-Hant', catalog=catalog) == '^NEXT$'
    assert ocr_texts.pattern('common.win', language='zh-Hans', catalog=catalog) == '(?i)^WIN!?$'
    assert ocr_texts.pattern('guide.stage_label', {'area': 8, 'level': '3'},
                             language='zh-Hans', catalog=catalog) == '^红焰深域\\s*8\\s*[-－—]\\s*3$'
    with pytest.raises(OcrTextError, match='ocr_template_requires_params'):
        ocr_texts.text('guide.stage_label', language='zh-Hans', catalog=catalog)
    with pytest.raises(OcrTextError, match='ocr_template_params_required'):
        ocr_texts.pattern('guide.stage_label', language='zh-Hans', catalog=catalog)
    with pytest.raises(OcrTextError, match='ocr_template_params_mismatch'):
        ocr_texts.pattern('guide.stage_label', {'area': 8}, language='zh-Hans', catalog=catalog)
    with pytest.raises(OcrTextError, match='ocr_template_params_mismatch'):
        ocr_texts.pattern('guide.stage_label', {'area': 8, 'level': 3, 'extra': 1},
                          language='zh-Hans', catalog=catalog)
    with pytest.raises(OcrTextError, match='ocr_template_param_type'):
        ocr_texts.pattern('guide.stage_label', {'area': [8], 'level': 3},
                          language='zh-Hans', catalog=catalog)
    with pytest.raises(OcrTextError, match='ocr_text_unexpected_params'):
        ocr_texts.pattern('common.confirm', {'area': 8}, language='zh-Hans', catalog=catalog)
    with pytest.raises(OcrTextError, match='ocr_text_unknown_key'):
        ocr_texts.text('common.missing', language='zh-Hans', catalog=catalog)
    with pytest.raises(OcrTextError, match='ocr_language_unknown'):
        ocr_texts.text('common.confirm', language='ja-JP', catalog=catalog)


def test_template_parameters_are_regex_escaped(tmp_path):
    catalog = ocr_texts.load_catalog(sample_catalog(tmp_path))
    rendered = ocr_texts.pattern('link.quantity', {'name': '火.焰*'}, language='zh-Hans', catalog=catalog)
    assert rendered == '^火\\.焰\\*\\s*[×x]\\s*\\d+$'
    import re
    assert re.fullmatch(rendered, '火.焰*×3')
    assert not re.fullmatch(rendered, '火X焰*×3')


def test_evidence_records_key_language_and_pattern(tmp_path):
    catalog = ocr_texts.load_catalog(sample_catalog(tmp_path))
    assert ocr_texts.evidence('common.confirm', language='zh-Hans', catalog=catalog) == {
        'ocrKey': 'common.confirm', 'language': 'zh-Hans', 'expected': '^确认$'}
    assert ocr_texts.fullmatches('common.confirm', '确认', language='zh-Hans', catalog=catalog)
    assert not ocr_texts.fullmatches('common.confirm', '确认按钮', language='zh-Hans', catalog=catalog)
    assert not ocr_texts.matches('common.confirm', 123, language='zh-Hans', catalog=catalog)
    sub = ocr_texts.load_catalog(write_config(tmp_path, shared={'common.title': '主线关卡'}))
    assert ocr_texts.matches('common.title', '主线关卡1', catalog=sub)
    assert not ocr_texts.fullmatches('common.title', '主线关卡1', catalog=sub)


def test_session_language_from_channel_and_context(tmp_path, monkeypatch):
    catalog = ocr_texts.load_catalog(sample_catalog(tmp_path))
    assert ocr_texts.language_for_channel('cn-bilibili', catalog=catalog) == 'zh-Hans'
    assert ocr_texts.language_for_channel('cn-mumu', catalog=catalog) == 'zh-Hans'
    assert ocr_texts.channel_for_package('com.bilibili.priconne', catalog=catalog) == 'cn-bilibili'
    with pytest.raises(OcrTextError, match='ocr_package_unknown'):
        ocr_texts.channel_for_package('com.example.unknown', catalog=catalog)
    with pytest.raises(OcrTextError, match='ocr_channel_unknown'):
        ocr_texts.language_for_channel('tw-sonet', catalog=catalog)
    with pytest.raises(OcrTextError, match='ocr_language_required'):
        ocr_texts.session_language(catalog=catalog)
    assert ocr_texts.session_language(language='zh-Hant', catalog=catalog) == 'zh-Hant'
    with pytest.raises(OcrTextError, match='ocr_language_channel_mismatch'):
        ocr_texts.session_language('cn-bilibili', language='zh-Hant', catalog=catalog)
    token = ocr_texts.begin_session(language='zh-Hant', catalog=catalog)
    try:
        assert ocr_texts.current_language(catalog=catalog) == 'zh-Hant'
        assert ocr_texts.text('common.confirm', catalog=catalog) == '^確認$'
    finally:
        ocr_texts.end_session(token)


def test_channel_language_must_be_declared(tmp_path):
    path = write_config(tmp_path, languages=['zh-Hant'], shared={'common.next': '^NEXT$'})
    catalog = ocr_texts.load_catalog(path)
    with pytest.raises(OcrTextError, match='ocr_channel_language_undeclared'):
        ocr_texts.language_for_channel('cn-bilibili', catalog=catalog)


def test_expand_pipeline_nodes_keyed_templates_nested_and_neutral(tmp_path):
    catalog = ocr_texts.load_catalog(sample_catalog(tmp_path))
    nodes = {
        'PlainKeyed': {'recognition': 'OCR', 'roi': [0, 0, 10, 10], 'expected': PLACEHOLDER,
                       'ocrKey': 'common.confirm', 'threshold': 0.8},
        'TemplateKeyed': {'recognition': 'OCR', 'roi': [0, 0, 10, 10], 'expected': PLACEHOLDER,
                          'ocrKey': 'guide.stage_label', 'ocrParams': {'area': 8, 'level': 3}},
        'Neutral': {'recognition': 'OCR', 'roi': [0, 0, 10, 10], 'expected': '^\\d{1,3}$'},
        'OptionalSweepWords': {'recognition': 'OCR', 'roi': [0, 0, 10, 10], 'only_rec': True},
        'RawByFlag': {'recognition': 'OCR', 'roi': [0, 0, 10, 10], 'ocrRaw': True},
        'AndNode': {'recognition': 'And', 'all_of': [
            'PlainKeyed',
            {'recognition': 'OCR', 'roi': [1, 1, 2, 2], 'expected': PLACEHOLDER, 'ocrKey': 'common.next'},
            {'recognition': 'Or', 'any_of': [
                {'recognition': 'OCR', 'expected': PLACEHOLDER, 'ocrKey': 'common.win'},
                'Neutral',
            ]},
        ]},
        'OrNodeUnchanged': {'recognition': 'Or', 'any_of': ['PlainKeyed', 'Neutral']},
    }
    payload = ocr_texts.expand_pipeline_nodes(nodes, source='fixture.json', language='zh-Hans', catalog=catalog)
    assert payload['PlainKeyed'] == {'expected': '^确认$'}
    assert payload['TemplateKeyed'] == {'expected': '^红焰深域\\s*8\\s*[-－—]\\s*3$'}
    assert 'Neutral' not in payload
    assert 'OptionalSweepWords' not in payload
    assert 'RawByFlag' not in payload
    assert 'OrNodeUnchanged' not in payload
    tree = payload['AndNode']['all_of']
    assert tree[0] == 'PlainKeyed'
    assert tree[1] == {'recognition': 'OCR', 'roi': [1, 1, 2, 2], 'expected': '^NEXT$'}
    assert tree[2] == {'recognition': 'Or', 'any_of': [
        {'recognition': 'OCR', 'expected': '(?i)^WIN!?$'}, 'Neutral']}
    assert 'ocrKey' not in tree[1] and 'ocrKey' not in tree[2]['any_of'][0]
    # Input documents are never mutated.
    assert nodes['PlainKeyed']['expected'] == PLACEHOLDER
    assert nodes['AndNode']['all_of'][1]['expected'] == PLACEHOLDER


@pytest.mark.parametrize(
    ('nodes', 'code'),
    [
        ({'Missing': {'recognition': 'OCR', 'roi': [0, 0, 1, 1]}}, 'ocr_expected_missing'),
        ({'PlaceholderOnly': {'recognition': 'OCR', 'expected': PLACEHOLDER}}, 'ocr_placeholder_without_key'),
        ({'KeyAndConcrete': {'recognition': 'OCR', 'expected': '^确认$', 'ocrKey': 'common.confirm'}},
         'ocr_key_with_concrete_expected'),
        ({'UnknownKey': {'recognition': 'OCR', 'expected': PLACEHOLDER, 'ocrKey': 'common.nope'}},
         'ocr_text_unknown_key'),
        ({'NotOcr': {'recognition': 'DirectHit', 'ocrKey': 'common.confirm'}}, 'ocr_key_on_non_ocr'),
        ({'BadTree': {'recognition': 'And', 'all_of': [
            {'recognition': 'OCR', 'expected': PLACEHOLDER, 'ocrKey': 'guide.stage_label'}]}},
         'ocr_template_params_required'),
        ({'BadTree2': {'recognition': 'And', 'all_of': [
            {'recognition': 'OCR', 'roi': [0, 0, 1, 1]}]}}, 'ocr_expected_missing'),
    ],
)
def test_expand_pipeline_nodes_fail_closed(tmp_path, nodes, code):
    catalog = ocr_texts.load_catalog(sample_catalog(tmp_path))
    with pytest.raises(OcrTextError, match=code):
        ocr_texts.expand_pipeline_nodes(nodes, language='zh-Hans', catalog=catalog)


def test_actual_pipeline_files_expand_to_real_expectations():
    catalog = ocr_texts.load_catalog()
    payload = ocr_texts.expand_pipeline_files(native.RESOURCE, catalog=catalog)
    assert payload
    assert 'OcrPlaceholderProbe' not in payload
    for name, update in payload.items():
        if 'expected' in update:
            assert update['expected'] != ocr_texts.PLACEHOLDER_EXPECTED, name
        for field in ('all_of', 'any_of'):
            for item in update.get(field, []):
                if isinstance(item, dict) and item.get('recognition') == 'OCR':
                    assert item.get('expected') != ocr_texts.PLACEHOLDER_EXPECTED, name


def test_install_json_overrides_skips_empty_payload(tmp_path):
    class Resource:
        def override_pipeline(self, payload):
            raise AssertionError('empty payload must not be sent to Maa')

    resource_dir = tmp_path / 'resource'
    (resource_dir / 'pipeline').mkdir(parents=True)
    (resource_dir / 'pipeline' / 'neutral.json').write_text(json.dumps({
        'Neutral': {'recognition': 'OCR', 'roi': [0, 0, 10, 10], 'expected': '^\\d{1,3}$'},
        'OptionalSweepWords': {'recognition': 'OCR', 'roi': [0, 0, 10, 10], 'only_rec': True},
    }), encoding='utf-8')
    assert ocr_texts.install_json_overrides(Resource(), resource_dir) == {}


def test_install_json_overrides_installs_and_fails_closed(tmp_path):
    resource_dir = tmp_path / 'resource'
    (resource_dir / 'pipeline').mkdir(parents=True)
    (resource_dir / 'pipeline' / 'fixture.json').write_text(json.dumps({
        'Confirm': {'recognition': 'OCR', 'roi': [0, 0, 10, 10],
                    'expected': PLACEHOLDER, 'ocrKey': 'common.confirm'},
    }), encoding='utf-8')
    catalog = ocr_texts.load_catalog(sample_catalog(tmp_path))
    seen = []

    class Resource:
        def override_pipeline(self, payload):
            seen.append(payload)
            return True

    payload = ocr_texts.install_json_overrides(Resource(), resource_dir, language='zh-Hans', catalog=catalog)
    assert payload == {'Confirm': {'expected': '^确认$'}}
    assert seen == [payload]

    class Rejecting:
        def override_pipeline(self, payload):
            return False

    with pytest.raises(OcrTextError, match='ocr_override_rejected'):
        ocr_texts.install_json_overrides(Rejecting(), resource_dir, language='zh-Hans', catalog=catalog)


def test_install_context_overrides_uses_context_and_skips_empty(tmp_path):
    class Context:
        def override_pipeline(self, payload):
            raise AssertionError('empty payload must not be sent to Maa')

    neutral_dir = tmp_path / 'neutral-resource'
    (neutral_dir / 'pipeline').mkdir(parents=True)
    (neutral_dir / 'pipeline' / 'neutral.json').write_text(json.dumps({
        'Neutral': {'recognition': 'OCR', 'roi': [0, 0, 10, 10], 'expected': '^\\d{1,3}$'},
    }), encoding='utf-8')
    assert ocr_texts.install_context_overrides(Context(), neutral_dir) == {}
    resource_dir = tmp_path / 'resource'
    (resource_dir / 'pipeline').mkdir(parents=True)
    (resource_dir / 'pipeline' / 'fixture.json').write_text(json.dumps({
        'Confirm': {'recognition': 'OCR', 'expected': PLACEHOLDER, 'ocrKey': 'common.confirm'},
    }), encoding='utf-8')
    catalog = ocr_texts.load_catalog(sample_catalog(tmp_path))
    seen = []

    class Accepting:
        def override_pipeline(self, payload):
            seen.append(payload)
            return True

    payload = ocr_texts.install_context_overrides(Accepting(), resource_dir, language='zh-Hans', catalog=catalog)
    assert payload == {'Confirm': {'expected': '^确认$'}}
    assert seen == [payload]
    with pytest.raises(OcrTextError, match='ocr_override_unavailable'):
        ocr_texts.install_context_overrides(SimpleNamespace(), resource_dir, language='zh-Hans', catalog=catalog)


def test_expand_pipeline_files_rejects_bad_documents(tmp_path):
    resource_dir = tmp_path / 'resource'
    (resource_dir / 'pipeline').mkdir(parents=True)
    with pytest.raises(OcrTextError, match='ocr_pipeline_directory_missing'):
        ocr_texts.expand_pipeline_files(tmp_path / 'missing')
    path = resource_dir / 'pipeline' / 'bad.json'
    path.write_text('{', encoding='utf-8')
    with pytest.raises(OcrTextError, match='ocr_pipeline_invalid_json'):
        ocr_texts.expand_pipeline_files(resource_dir)
    path.write_text('[]', encoding='utf-8')
    with pytest.raises(OcrTextError, match='ocr_pipeline_not_object'):
        ocr_texts.expand_pipeline_files(resource_dir)
    path.write_text(json.dumps({'A': {'recognition': 'OCR', 'expected': PLACEHOLDER,
                                       'ocrKey': 'common.confirm'}}), encoding='utf-8')
    other = resource_dir / 'pipeline' / 'other.json'
    other.write_text(json.dumps({'A': {'recognition': 'OCR', 'expected': PLACEHOLDER,
                                        'ocrKey': 'common.confirm'}}), encoding='utf-8')
    catalog = ocr_texts.load_catalog(write_config(tmp_path, texts={'common.confirm': {'zh-Hans': '^确认$'}}))
    with pytest.raises(OcrTextError, match='ocr_pipeline_duplicate_node'):
        ocr_texts.expand_pipeline_files(resource_dir, catalog=catalog)


def test_punctuation_tolerance_is_wildcard_only_at_known_punctuation_positions():
    import re
    catalog = ocr_texts.load_catalog()
    def pattern(key):
        return ocr_texts.text(key, catalog=catalog)
    # Punctuation positions absorb a misread glyph; optional trailing marks may be absent.
    assert re.fullmatch(pattern('event.login_reward_notice'), '作为第3天的登录奖励。收到以下道具')
    assert re.fullmatch(pattern('event.login_reward_notice'), '作为第3天的登录奖励？收到以下道具!')
    assert re.fullmatch(pattern('clan_battle.inheritance.description'), '自动战斗。连结爆发立即发动模式和战斗速度！')
    assert re.fullmatch(pattern('labyrinth.filter.empty_notice'), '②未搜索到该角色？')
    assert re.fullmatch(pattern('common.win'), 'WIN1')
    # The surrounding Chinese anchors and full-message requirement still reject other texts.
    assert not re.fullmatch(pattern('labyrinth.filter.empty_notice'), '未搜索到该角色，加载中')
    assert not re.fullmatch(pattern('labyrinth.filter.empty_notice'), '！！未搜索到该角色。')
    assert not re.fullmatch(pattern('event.login_reward_notice'), '作为第3天的登录奖励收到以下道具，附加')
    # Semantic symbols, digit separators and capture-adjacent marks are not wildcarded.
    assert pattern('labyrinth.link.quantity') == '^[火暗光风水]属性的随机印记[×?？xX*]?[0-9]+$'
    assert pattern('labyrinth.link.quantity_capture') == '^([火暗光风水])属性的随机印记([×?？xX*]?)([0-9]+)$'
    assert not re.fullmatch(pattern('schedule_onekey.like_reward'), '获得了体力100')
    assert re.fullmatch(pattern('schedule_onekey.like_reward'), '获得了体力10。')
    assert pattern('labyrinth.move.summary').startswith('^将移动到(.+?)[。.！!]?')
