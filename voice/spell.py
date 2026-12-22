"""Windows' own spell checker (offline, the one apps use), to tell ordinary words from unknown ones.

    known("either") -> True     known("Etha") -> False
"""
from __future__ import annotations

import ctypes
import threading
from ctypes import HRESULT, POINTER, c_ulong, c_wchar_p

import comtypes
from comtypes import GUID, COMMETHOD, IUnknown

_lock = threading.Lock()
_checker = None
_cache: dict[str, bool] = {}


class ISpellingError(IUnknown):
    _iid_ = GUID("{B7C82D61-FBE8-4B47-9B27-6C0D2E0DE0A3}")
    _methods_ = [
        COMMETHOD(["propget"], HRESULT, "StartIndex", (["out", "retval"], POINTER(c_ulong), "v")),
        COMMETHOD(["propget"], HRESULT, "Length", (["out", "retval"], POINTER(c_ulong), "v")),
        COMMETHOD(["propget"], HRESULT, "CorrectiveAction", (["out", "retval"], POINTER(ctypes.c_int), "v")),
        COMMETHOD(["propget"], HRESULT, "Replacement", (["out", "retval"], POINTER(c_wchar_p), "v")),
    ]


class IEnumSpellingError(IUnknown):
    _iid_ = GUID("{803E3BD4-2828-4410-8290-418D1D73C762}")
    _methods_ = [COMMETHOD([], HRESULT, "Next", (["out"], POINTER(POINTER(ISpellingError)), "value"))]


class ISpellChecker(IUnknown):
    _iid_ = GUID("{B6FD0B71-E2BC-4653-8D05-F197E412770B}")
    _methods_ = [
        COMMETHOD(["propget"], HRESULT, "LanguageTag", (["out", "retval"], POINTER(c_wchar_p), "v")),
        COMMETHOD([], HRESULT, "Check", (["in"], c_wchar_p, "text"), (["out", "retval"], POINTER(POINTER(IEnumSpellingError)), "v")),
    ]


class ISpellCheckerFactory(IUnknown):
    _iid_ = GUID("{8E018A9D-2415-4677-BF08-794EA61F94BB}")
    _methods_ = [
        COMMETHOD(["propget"], HRESULT, "SupportedLanguages", (["out", "retval"], POINTER(POINTER(IUnknown)), "v")),
        COMMETHOD([], HRESULT, "IsSupported", (["in"], c_wchar_p, "tag"), (["out", "retval"], POINTER(ctypes.c_int), "v")),
        COMMETHOD([], HRESULT, "CreateSpellChecker", (["in"], c_wchar_p, "tag"), (["out", "retval"], POINTER(POINTER(ISpellChecker)), "v")),
    ]


CLSID_SpellCheckerFactory = GUID("{7AB36653-1796-484B-BDFA-E74F1DB7C1DC}")


def _get():
    global _checker
    if _checker is None:
        comtypes.CoInitialize()
        factory = comtypes.CoCreateInstance(CLSID_SpellCheckerFactory, interface=ISpellCheckerFactory)
        for tag in ("en-US", "en-GB"):
            if factory.IsSupported(tag):
                _checker = factory.CreateSpellChecker(tag)
                break
    return _checker


def known(word: str) -> bool:
    """True if Windows' dictionary knows the word (or it can't be checked)."""
    w = word.strip()
    if not w:
        return True
    k = w.lower()
    if k in _cache:
        return _cache[k]
    try:
        with _lock:
            errors = _get().Check(k)
            ok = not bool(errors.Next())
    except Exception:
        ok = True
    _cache[k] = ok
    return ok
