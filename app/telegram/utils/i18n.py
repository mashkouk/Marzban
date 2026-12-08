"""Minimal runtime translation layer for the Marzban Telegram bot.

Persian strings are used as translation keys: the source code keeps the
Persian text (so ``T("...")`` still reads naturally) and English is looked up
in :mod:`app.telegram.utils.i18n_en`.  The active language is kept per chat in
a small JSON file, so every admin can pick Persian or English independently.

The most recent choice is also stored as a global default (``*`` in the JSON
file); panel-triggered log reports use it when there is no chat context.
"""

import json
import os
import threading

from app.telegram.utils.i18n_en import TRANSLATIONS

DEFAULT_LANG = "fa"
LANGUAGES = {
    "fa": "🇮🇷 فارسی",
    "en": "🇬🇧 English",
}

LANG_FILE = os.getenv("TELEGRAM_LANG_FILE", "/var/lib/marzban/telegram_lang.json")

_local = threading.local()
_default = DEFAULT_LANG


def _load() -> dict:
    global _default
    try:
        with open(LANG_FILE, encoding="utf-8") as file:
            data = json.load(file)
        if isinstance(data, dict):
            stored_default = data.pop("*", DEFAULT_LANG)
            if stored_default in LANGUAGES:
                _default = stored_default
            return {str(key): value for key, value in data.items() if value in LANGUAGES}
    except (OSError, ValueError):
        pass
    return {}


_langs = _load()


def _save() -> None:
    try:
        directory = os.path.dirname(LANG_FILE)
        if directory:
            os.makedirs(directory, exist_ok=True)
        data = dict(_langs)
        data["*"] = _default
        temporary = LANG_FILE + ".tmp"
        with open(temporary, "w", encoding="utf-8") as file:
            json.dump(data, file, ensure_ascii=False)
        os.replace(temporary, LANG_FILE)
    except OSError:
        pass


def get_lang(chat_id=None) -> str:
    """Return the language of a chat, or of the current handler thread."""
    if chat_id is not None:
        return _langs.get(str(chat_id), _default)
    return getattr(_local, "lang", _default)


def get_default_lang() -> str:
    """Return the last language selected in the bot (used without a chat)."""
    return _default


def set_lang(lang: str, chat_id=None) -> None:
    """Store the language of a chat and use it for the current thread."""
    global _default
    if lang not in LANGUAGES:
        return
    if chat_id is not None:
        _langs[str(chat_id)] = lang
        _default = lang
        _save()
    _local.lang = lang


def set_current_lang(lang: str) -> None:
    if lang in LANGUAGES:
        _local.lang = lang


def T(text: str) -> str:
    """Translate a Persian string to the active language."""
    if get_lang() == DEFAULT_LANG:
        return text
    return TRANSLATIONS.get(text, text)
