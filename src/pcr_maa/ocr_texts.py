"""Central OCR text catalog: load, validate, resolve and expand.

Design: docs/OCR_TEXT_CONFIG.md. This module is the only reader of
`assets/ocr-texts/ocr-texts.json`; pipeline nodes reference `ocrKey` plus
geometry and Python factories resolve keys through `text()` / `pattern()`.
"""
from __future__ import annotations

import copy
import json
import re
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path
from threading import RLock
from types import MappingProxyType
from typing import Any, Mapping

ROOT = Path(__file__).resolve().parents[2]
CONFIG_PATH = ROOT / "assets/ocr-texts/ocr-texts.json"
SCHEMA_VERSION = 1
# Never-match placeholder for language-dependent OCR nodes in the base bundle.
# Maa treats an OCR node with no `expected` as matching any recognized word, so
# the base JSON keeps a pattern that must be replaced before any task runs.
PLACEHOLDER_EXPECTED = "(?!)"
# Explicit raw-reading exemptions: OCR nodes that intentionally carry no
# `expected` because Python reads their raw words. A node may also declare
# `"ocrRaw": true` in the pipeline document.
RAW_OCR_NODES = frozenset({"OptionalSweepWords"})
# Channel prefix -> client language. Full channel validation uses
# labyrinth.servers.SERVERS lazily to avoid a cycle at import time.
CHANNEL_LANGUAGE_PREFIXES = (("cn-", "zh-Hans"),)

_TOP_KEYS = frozenset({"schemaVersion", "languages", "shared", "texts", "templates", "roiOverrides"})
_KEY_RE = re.compile(r"[a-z][a-z0-9_]*(?:\.[a-z][a-z0-9_]*)+")
_LANG_RE = re.compile(r"[A-Za-z]{2,3}(?:-[A-Za-z0-9]{2,8})*")
_PLACEHOLDER_RE = re.compile(r"\{([a-z][a-z0-9_]*)\}")
_SESSION: ContextVar[str | None] = ContextVar("ocr_text_session_language", default=None)
_EVIDENCE: dict[str, list[dict]] = {}
_EVIDENCE_LOCK = RLock()
_CATALOG_CACHE: dict[tuple[str, int, int], "Catalog"] = {}
_CATALOG_LOCK = RLock()


class OcrTextError(RuntimeError):
    """Invalid configuration, unresolved key/language or unsafe node expansion."""


@dataclass(frozen=True)
class Catalog:
    schema_version: int
    languages: tuple[str, ...]
    shared: Mapping[str, str]
    texts: Mapping[str, Mapping[str, str]]
    templates: Mapping[str, Mapping[str, str]]
    roi_overrides: Mapping[str, Any]
    path: Path

    def keys(self):
        return frozenset(self.shared) | frozenset(self.texts) | frozenset(self.templates)

def _error(code, **fields):
    detail = " ".join(f"{name}={value!r}" for name, value in fields.items() if value is not None)
    return OcrTextError(code + (": " + detail if detail else ""))


def _pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate key {key!r}")
        result[key] = value
    return result


def _check_pattern(value, *, where, static):
    if type(value) is not str or not value:
        raise _error("ocr_text_pattern_not_string", where=where)
    try:
        re.compile(value)
    except re.error as exc:
        raise _error("ocr_text_pattern_invalid", where=where, detail=str(exc)) from exc
    placeholders = _PLACEHOLDER_RE.findall(value)
    if static and placeholders:
        raise _error("ocr_text_placeholder_in_static_text", where=where,
                     placeholders=",".join(sorted(set(placeholders))))
    return frozenset(placeholders)


def _check_key(key, *, where):
    if type(key) is not str or _KEY_RE.fullmatch(key) is None:
        raise _error("ocr_text_invalid_key", key=key, where=where)


def _check_language_map(value, *, key, languages, where):
    if type(value) is not dict:
        raise _error("ocr_text_language_map_not_object", key=key, where=where)
    for language in value:
        if language not in languages:
            raise _error("ocr_text_unknown_language", key=key, language=language, where=where)
    return {language: pattern for language, pattern in value.items()}


def _validate(document, *, path):
    if type(document) is not dict:
        raise _error("ocr_text_config_not_object", path=path)
    unknown = sorted(set(document) - _TOP_KEYS)
    if unknown:
        raise _error("ocr_text_config_unknown_keys", keys=",".join(unknown), path=path)
    missing = sorted(_TOP_KEYS - set(document))
    if missing:
        raise _error("ocr_text_config_missing_keys", keys=",".join(missing), path=path)
    version = document["schemaVersion"]
    if type(version) is not int or version != SCHEMA_VERSION:
        raise _error("ocr_text_schema_version", value=version, path=path)
    languages = document["languages"]
    if type(languages) is not list or not languages:
        raise _error("ocr_text_languages_invalid", path=path)
    for language in languages:
        if type(language) is not str or _LANG_RE.fullmatch(language) is None:
            raise _error("ocr_text_language_invalid", language=language, path=path)
    if len(set(languages)) != len(languages):
        raise _error("ocr_text_language_duplicate", path=path)
    declared = frozenset(languages)

    shared = document["shared"]
    raw_texts = document["texts"]
    raw_templates = document["templates"]
    roi_overrides = document["roiOverrides"]
    if type(shared) is not dict:
        raise _error("ocr_text_shared_not_object", path=path)
    if type(raw_texts) is not dict:
        raise _error("ocr_text_texts_not_object", path=path)
    if type(raw_templates) is not dict:
        raise _error("ocr_text_templates_not_object", path=path)
    if type(roi_overrides) is not dict:
        raise _error("ocr_text_roi_overrides_not_object", path=path)
    if roi_overrides:
        raise _error("ocr_text_roi_overrides_reserved_empty", path=path)

    cleaned_shared = {}
    for key, value in shared.items():
        _check_key(key, where="shared")
        cleaned_shared[key] = value
        _check_pattern(value, where=f"shared.{key}", static=False)

    cleaned_texts = {}
    for key, mapping in raw_texts.items():
        _check_key(key, where="texts")
        checked = _check_language_map(mapping, key=key, languages=declared, where="texts")
        cleaned = {}
        for language, value in checked.items():
            _check_pattern(value, where=f"texts.{key}.{language}", static=True)
            cleaned[language] = value
        cleaned_texts[key] = cleaned

    cleaned_templates = {}
    for key, mapping in raw_templates.items():
        _check_key(key, where="templates")
        if key in cleaned_texts:
            raise _error("ocr_text_key_in_texts_and_templates", key=key)
        checked = _check_language_map(mapping, key=key, languages=declared, where="templates")
        cleaned = {}
        for language, value in checked.items():
            placeholders = _check_pattern(value, where=f"templates.{key}.{language}", static=False)
            if not placeholders:
                raise _error("ocr_text_template_without_placeholder", key=key, language=language)
            cleaned[language] = value
        cleaned_templates[key] = cleaned

    all_keys = set(cleaned_shared) | set(cleaned_texts) | set(cleaned_templates)
    for key in sorted(all_keys):
        effective = {}
        for language in languages:
            if key in cleaned_texts:
                value = cleaned_texts[key].get(language)
            elif key in cleaned_templates:
                value = cleaned_templates[key].get(language)
            else:
                value = None
            if value is None:
                value = cleaned_shared.get(key)
            if value is None:
                raise _error("ocr_text_missing_language", key=key, language=language)
            effective[language] = value
        sets = {language: frozenset(_PLACEHOLDER_RE.findall(value))
                for language, value in effective.items()}
        if len(set(sets.values())) != 1:
            raise _error("ocr_text_template_placeholder_mismatch", key=key)
        if key in cleaned_templates and not sets[languages[0]]:
            raise _error("ocr_text_template_without_placeholder", key=key)

    return Catalog(
        schema_version=version,
        languages=tuple(languages),
        shared=MappingProxyType(cleaned_shared),
        texts=MappingProxyType({key: MappingProxyType(value) for key, value in cleaned_texts.items()}),
        templates=MappingProxyType({key: MappingProxyType(value) for key, value in cleaned_templates.items()}),
        roi_overrides=MappingProxyType(copy.deepcopy(roi_overrides)),
        path=Path(path),
    )


def load_catalog(path=None) -> Catalog:
    target = Path(path) if path is not None else CONFIG_PATH
    try:
        info = target.stat()
    except OSError as exc:
        raise _error("ocr_text_config_unreadable", path=target, detail=str(exc)) from exc
    cache_key = (str(target.resolve()), info.st_mtime_ns, info.st_size)
    with _CATALOG_LOCK:
        cached = _CATALOG_CACHE.get(cache_key)
    if cached is not None:
        return cached
    try:
        raw = target.read_text(encoding="utf-8")
    except OSError as exc:
        raise _error("ocr_text_config_unreadable", path=target, detail=str(exc)) from exc
    try:
        document = json.loads(raw, object_pairs_hook=_pairs)
    except (json.JSONDecodeError, ValueError) as exc:
        raise _error("ocr_text_config_invalid_json", path=target, detail=str(exc)) from exc
    catalog = _validate(document, path=target)
    with _CATALOG_LOCK:
        for old in [key for key in _CATALOG_CACHE if key[0] == cache_key[0] and key != cache_key]:
            del _CATALOG_CACHE[old]
        _CATALOG_CACHE[cache_key] = catalog
    return catalog


def language_for_channel(channel, *, catalog=None):
    """Bound client language for a game channel; unknown/unbound channels fail."""
    cat = catalog or load_catalog()
    if type(channel) is not str or not channel:
        raise _error("ocr_channel_invalid", channel=channel)
    try:
        from .labyrinth.servers import SERVERS
    except ImportError:  # pragma: no cover - package layout always provides it
        SERVERS = {}
    if channel not in SERVERS:
        raise _error("ocr_channel_unknown", channel=channel)
    language = next((lang for prefix, lang in CHANNEL_LANGUAGE_PREFIXES if channel.startswith(prefix)), None)
    if language is None:
        raise _error("ocr_channel_unbound", channel=channel)
    if language not in cat.languages:
        raise _error("ocr_channel_language_undeclared", channel=channel, language=language)
    return language


def channel_for_package(package, *, catalog=None):
    """Resolve the bound game channel from an Android package name."""
    cat = catalog or load_catalog()
    if type(package) is not str or not package:
        raise _error("ocr_package_invalid", package=package)
    try:
        from .labyrinth.servers import SERVERS
    except ImportError:  # pragma: no cover - package layout always provides it
        SERVERS = {}
    matches = [server.server_id for server in SERVERS.values() if server.package == package]
    if len(matches) != 1:
        raise _error("ocr_package_unknown", package=package)
    channel = matches[0]
    language_for_channel(channel, catalog=cat)
    return channel


def session_language(channel=None, *, language=None, catalog=None) -> str:
    cat = catalog or load_catalog()
    if language is not None:
        if type(language) is not str or language not in cat.languages:
            raise _error("ocr_language_unknown", language=language)
        if channel is not None and language_for_channel(channel, catalog=cat) != language:
            raise _error("ocr_language_channel_mismatch", channel=channel, language=language)
        return language
    if channel is not None:
        return language_for_channel(channel, catalog=cat)
    if len(cat.languages) == 1:
        return cat.languages[0]
    raise _error("ocr_language_required", languages=",".join(cat.languages))


def begin_session(channel=None, *, language=None, catalog=None):
    """Pin the session language in the current context; returns a reset token."""
    return _SESSION.set(session_language(channel, language=language, catalog=catalog))


def end_session(token):
    _SESSION.reset(token)


def current_language(*, catalog=None) -> str:
    cat = catalog or load_catalog()
    value = _SESSION.get()
    if value is not None:
        if value not in cat.languages:
            raise _error("ocr_language_unknown", language=value)
        return value
    if len(cat.languages) == 1:
        return cat.languages[0]
    raise _error("ocr_language_required", languages=",".join(cat.languages))


def _effective(catalog, key, language):
    if type(key) is not str:
        raise _error("ocr_text_key_not_string", key=key, language=language)
    if key in catalog.texts:
        value = catalog.texts[key].get(language)
    elif key in catalog.templates:
        value = catalog.templates[key].get(language)
    else:
        value = None
    if value is None:
        value = catalog.shared.get(key)
    if value is None:
        raise _error("ocr_text_unknown_key", key=key, language=language)
    return value


def text(key, *, language=None, catalog=None) -> str:
    """Resolve one static OCR pattern; template keys are rejected here."""
    cat = catalog or load_catalog()
    lang = language if language is not None else current_language(catalog=cat)
    if type(lang) is not str or lang not in cat.languages:
        raise _error("ocr_language_unknown", language=lang, key=key)
    value = _effective(cat, key, lang)
    placeholders = _PLACEHOLDER_RE.findall(value)
    if placeholders:
        raise _error("ocr_template_requires_params", key=key, language=lang)
    return value


def pattern(key, params=None, *, language=None, catalog=None) -> str:
    """Resolve a static or template OCR pattern, escaping every parameter value."""
    cat = catalog or load_catalog()
    lang = language if language is not None else current_language(catalog=cat)
    if type(lang) is not str or lang not in cat.languages:
        raise _error("ocr_language_unknown", language=lang, key=key)
    value = _effective(cat, key, lang)
    placeholders = frozenset(_PLACEHOLDER_RE.findall(value))
    if placeholders:
        if params is None or not isinstance(params, Mapping):
            raise _error("ocr_template_params_required", key=key, language=lang,
                         placeholders=",".join(sorted(placeholders)))
        names = set(params)
        if type(names) is not set or any(type(name) is not str for name in names):
            raise _error("ocr_template_params_invalid", key=key, language=lang)
        missing = sorted(placeholders - names)
        extra = sorted(names - placeholders)
        if missing or extra:
            raise _error("ocr_template_params_mismatch", key=key, language=lang,
                         missing=",".join(missing), extra=",".join(extra))
        escaped = {}
        for name in placeholders:
            raw = params[name]
            if type(raw) is int:
                raw = str(raw)
            if type(raw) is not str:
                raise _error("ocr_template_param_type", key=key, language=lang, param=name)
            escaped[name] = re.escape(raw)
        rendered = _PLACEHOLDER_RE.sub(lambda match: escaped[match.group(1)], value)
        try:
            re.compile(rendered)
        except re.error as exc:
            raise _error("ocr_text_pattern_invalid", key=key, language=lang, detail=str(exc)) from exc
        return rendered
    if params:
        raise _error("ocr_text_unexpected_params", key=key, language=lang)
    return value


resolve = pattern


def plain(key, *, language=None, catalog=None) -> str:
    """Resolve one anchored, metacharacter-free static key to its literal text."""
    value = text(key, language=language, catalog=catalog)
    if (not value.startswith("^") or not value.endswith("$")
            or re.search(r"[.^$*+?{}\[\]\\|()]", value[1:-1])):
        raise _error("ocr_raw_literal_not_plain", key=key, pattern=value)
    return value[1:-1]


def matches(key, raw, *, params=None, language=None, catalog=None) -> bool:
    """True when `raw` OCR text matches the key's pattern as a regex search."""
    if type(raw) is not str:
        return False
    return re.search(pattern(key, params, language=language, catalog=catalog), raw) is not None


def fullmatches(key, raw, *, params=None, language=None, catalog=None) -> bool:
    """True when the whole `raw` OCR text matches the key's pattern."""
    if type(raw) is not str:
        return False
    return re.fullmatch(pattern(key, params, language=language, catalog=catalog), raw) is not None


def evidence(key, params=None, *, language=None, catalog=None):
    """Diagnostic evidence: the key, language and resolved expectation."""
    cat = catalog or load_catalog()
    lang = language if language is not None else current_language(catalog=cat)
    return {"ocrKey": key, "language": lang, "expected": pattern(key, params, language=lang, catalog=cat)}


def remember_evidence(name, key, *, params=None, language=None, catalog=None):
    """Register the resolved expectation for a node name for failure diagnostics."""
    if type(name) is not str or not name:
        raise _error("ocr_evidence_node_invalid", node=name)
    entry = evidence(key, params, language=language, catalog=catalog)
    with _EVIDENCE_LOCK:
        entries = _EVIDENCE.setdefault(name, [])
        if entry not in entries:
            entries.append(entry)
    return entry


def evidence_for(name):
    """Evidence entries recorded for one node name (empty when unknown)."""
    with _EVIDENCE_LOCK:
        return copy.deepcopy(_EVIDENCE.get(name, []))


def all_evidence():
    """Snapshot of every recorded node evidence entry."""
    with _EVIDENCE_LOCK:
        return copy.deepcopy(_EVIDENCE)


def clear_evidence():
    """Drop every recorded evidence entry (tests/session boundaries)."""
    with _EVIDENCE_LOCK:
        _EVIDENCE.clear()


def _recognition_kind(node):
    value = node.get("recognition")
    if type(value) is str:
        return value
    if type(value) is dict:
        return value.get("type")
    return None


def _expand_tree(value, *, source, language, catalog, raw, node_name=None):
    if type(value) is list:
        changed = False
        items = []
        for index, item in enumerate(value):
            new_item, item_changed = _expand_tree(item, source=f"{source}[{index}]",
                                                  language=language, catalog=catalog, raw=raw,
                                                  node_name=node_name)
            items.append(new_item)
            changed |= item_changed
        return items, changed
    if type(value) is not dict:
        return value, False
    kind = _recognition_kind(value)
    if kind == "OCR":
        if "ocrKey" in value:
            key = value["ocrKey"]
            params = value.get("ocrParams")
            if params is not None and type(params) is not dict:
                raise _error("ocr_template_params_invalid", key=key, source=source)
            resolved = pattern(key, params, language=language, catalog=catalog)
            expected = value.get("expected")
            if expected not in (None, PLACEHOLDER_EXPECTED):
                raise _error("ocr_key_with_concrete_expected", key=key, source=source)
            if node_name:
                remember_evidence(node_name, key, params=params, language=language, catalog=catalog)
            new_value = copy.deepcopy(value)
            new_value["expected"] = resolved
            new_value.pop("ocrKey", None)
            new_value.pop("ocrParams", None)
            return new_value, True
        if raw:
            return value, False
        expected = value.get("expected")
        if expected is None:
            raise _error("ocr_expected_missing", source=source)
        if expected == PLACEHOLDER_EXPECTED:
            raise _error("ocr_placeholder_without_key", source=source)
        return value, False
    if kind in ("And", "Or"):
        changed = False
        new_value = dict(value)
        for field in ("all_of", "any_of"):
            if field in value:
                new_items, item_changed = _expand_tree(value[field], source=f"{source}.{field}",
                                                       language=language, catalog=catalog, raw=raw,
                                                       node_name=node_name)
                if item_changed:
                    new_value[field] = new_items
                    changed = True
        return (new_value if changed else value), changed
    if "ocrKey" in value:
        raise _error("ocr_key_on_non_ocr", key=value.get("ocrKey"), source=source)
    return value, False


def expand_pipeline_nodes(nodes, *, source="<pipeline>", language=None, catalog=None):
    """Validate OCR leaves and build the override payload for keyed nodes."""
    if not isinstance(nodes, Mapping):
        raise _error("ocr_pipeline_not_object", source=source)
    cat = catalog or load_catalog()
    lang = language if language is not None else current_language(catalog=cat)
    if type(lang) is not str or lang not in cat.languages:
        raise _error("ocr_language_unknown", language=lang)
    payload = {}
    for name, node in nodes.items():
        if type(name) is not str or not name:
            raise _error("ocr_pipeline_node_name_invalid", source=source)
        if not isinstance(node, dict):
            raise _error("ocr_pipeline_node_not_object", node=name, source=source)
        raw = node.get("ocrRaw") is True or name in RAW_OCR_NODES
        kind = _recognition_kind(node)
        where = f"{source}:{name}"
        if kind == "OCR":
            if "ocrKey" in node:
                key = node["ocrKey"]
                params = node.get("ocrParams")
                if params is not None and type(params) is not dict:
                    raise _error("ocr_template_params_invalid", key=key, source=where)
                resolved = pattern(key, params, language=lang, catalog=cat)
                expected = node.get("expected")
                if expected not in (None, PLACEHOLDER_EXPECTED):
                    raise _error("ocr_key_with_concrete_expected", key=key, source=where)
                payload[name] = {"expected": resolved}
                remember_evidence(name, key, params=params, language=lang, catalog=cat)
                continue
            if raw:
                continue
            expected = node.get("expected")
            if expected is None:
                raise _error("ocr_expected_missing", source=where)
            if expected == PLACEHOLDER_EXPECTED:
                raise _error("ocr_placeholder_without_key", source=where)
            continue
        if kind in ("And", "Or"):
            changed_fields = {}
            for field in ("all_of", "any_of"):
                if field in node:
                    new_tree, changed = _expand_tree(node[field], source=f"{where}.{field}",
                                                     language=lang, catalog=cat, raw=raw,
                                                     node_name=name)
                    if changed:
                        changed_fields[field] = new_tree
            if changed_fields:
                payload[name] = changed_fields
            continue
        if "ocrKey" in node:
            raise _error("ocr_key_on_non_ocr", key=node.get("ocrKey"), source=where)
    return payload


def read_pipeline_file(path):
    try:
        raw = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise _error("ocr_pipeline_unreadable", path=path, detail=str(exc)) from exc
    try:
        return json.loads(raw, object_pairs_hook=_pairs)
    except (json.JSONDecodeError, ValueError) as exc:
        raise _error("ocr_pipeline_invalid_json", path=path, detail=str(exc)) from exc


_read_json = read_pipeline_file


def expand_pipeline_files(resource_dir, *, language=None, catalog=None):
    """Read `<resource_dir>/pipeline/*.json` and return the merge override payload."""
    cat = catalog or load_catalog()
    lang = language if language is not None else current_language(catalog=cat)
    if type(lang) is not str or lang not in cat.languages:
        raise _error("ocr_language_unknown", language=lang)
    pipeline_dir = Path(resource_dir) / "pipeline"
    if not pipeline_dir.is_dir():
        raise _error("ocr_pipeline_directory_missing", path=pipeline_dir)
    payload = {}
    seen = set()
    for path in sorted(pipeline_dir.glob("*.json")):
        document = read_pipeline_file(path)
        if not isinstance(document, dict):
            raise _error("ocr_pipeline_not_object", source=path.name)
        duplicate = seen.intersection(document)
        if duplicate:
            raise _error("ocr_pipeline_duplicate_node", node=sorted(duplicate)[0], path=path.name)
        seen.update(document)
        payload.update(expand_pipeline_nodes(document, source=path.name, language=lang, catalog=cat))
    return payload


def install_json_overrides(resource, resource_dir, *, language=None, catalog=None):
    """Expand the shipped pipeline files and install them on `resource`."""
    payload = expand_pipeline_files(resource_dir, language=language, catalog=catalog)
    if not payload:
        return payload
    if not resource.override_pipeline(payload):
        raise _error("ocr_override_rejected", nodes=",".join(sorted(payload)))
    return payload


def install_context_overrides(context, resource_dir, *, language=None, catalog=None):
    """Expand the shipped pipeline files and install them on an Agent Context."""
    payload = expand_pipeline_files(resource_dir, language=language, catalog=catalog)
    if not payload:
        return payload
    override = getattr(context, "override_pipeline", None)
    if not callable(override):
        raise _error("ocr_override_unavailable")
    if not override(payload):
        raise _error("ocr_override_rejected", nodes=",".join(sorted(payload)))
    return payload
