"""Machine translation (MyMemory, free/keyless) of Japanese titles, cached.

translations.csv: jp,english,checked  (one row per distinct Japanese title).
Official English titles (CDJapan/AniList) are preferred by the callers; this is
only the fallback, shown in the UI with an "MT" marker.
"""
from __future__ import annotations

import datetime
import re
import warnings
from dataclasses import dataclass
from pathlib import Path

import jpmeta

TRANSLATIONS_CSV = Path('translations.csv')
API = 'https://api.mymemory.translated.net/get'
BUDGET_CHARS = 2400  # per run; anonymous quota is ~5000 chars/day
MAX_LEN = 400
_JP = re.compile(r'[\u3040-\u30ff\u3400-\u9fff]')


@dataclass
class TranslationRow:
    jp: str
    english: str = ''
    checked: str = ''


def has_japanese(s: str) -> bool:
    return bool(_JP.search(s or ''))


def load() -> dict[str, TranslationRow]:
    return jpmeta._load(TRANSLATIONS_CSV, TranslationRow)


def save(rows: dict[str, TranslationRow]) -> None:
    jpmeta._save(TRANSLATIONS_CSV, rows)


def translate_one(session, text: str) -> str | None:
    """English text, '' for 'no usable result', None when quota/network failed."""
    resp = session.get(API, params={'q': text, 'langpair': 'ja|en'})
    if resp is None or resp.status_code != 200:
        return None
    try:
        data = resp.json()
    except ValueError:
        return None
    if data.get('quotaFinished') or str(data.get('responseStatus')) != '200':
        return None
    out = (data.get('responseData') or {}).get('translatedText') or ''
    if not out or out.strip() == text.strip() or has_japanese(out) or 'MYMEMORY' in out.upper():
        return ''
    return out.strip()


def fill(texts, budget: int = BUDGET_CHARS, rows: dict | None = None) -> dict[str, TranslationRow]:
    """Translate not-yet-cached Japanese texts within a char budget; saves cache."""
    from session import Session
    rows = load() if rows is None else rows
    todo = [t for t in dict.fromkeys(texts)
            if t and t not in rows and has_japanese(t) and len(t) <= MAX_LEN]
    if not todo:
        return rows
    today = datetime.date.today().isoformat()
    used = done = 0
    try:
        with Session() as session:
            for t in todo:
                if used + len(t) > budget:
                    break
                out = translate_one(session, t)
                if out is None:
                    break  # quota or network trouble: retry next run
                rows[t] = TranslationRow(t, out, today)
                used += len(t)
                done += 1
    except Exception as exc:  # never break the pipeline for translation
        warnings.warn(f'translation failed: {exc}', RuntimeWarning)
    if done:
        save(rows)
    print(f'translate: {done} done, {len(todo) - done} pending')
    return rows


def english(rows: dict, text: str) -> str:
    r = rows.get(text)
    return r.english if r else ''
