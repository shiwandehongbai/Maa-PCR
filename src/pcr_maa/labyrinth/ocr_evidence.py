"""Runtime OCR evidence registration for Python-generated labyrinth nodes.

The catalog is immutable for a process, so it is loaded once here. Every
helper swallows registration errors: diagnostics must never affect a business
flow (matching, input or settlement).
"""
from .. import ocr_texts

_CATALOG = None


def _catalog():
    global _CATALOG
    if _CATALOG is None:
        _CATALOG = ocr_texts.load_catalog()
    return _CATALOG


def remember(name, key, params=None):
    """Register one node/key pair for the current session; never raises."""
    if not key:
        return
    try:
        ocr_texts.remember_evidence(name, key, params=params, catalog=_catalog())
    except Exception:
        return


def remember_many(name, entries):
    """Register several (key, params) pairs for one node name."""
    for entry in entries:
        if isinstance(entry, tuple):
            if len(entry) == 2:
                key, params = entry
            elif len(entry) == 3:
                _, key, params = entry
            else:
                continue
        else:
            key, params = entry, None
        remember(name, key, params)
