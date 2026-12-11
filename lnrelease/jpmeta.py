"""Japanese-release helpers shared by the Rakuten source, parse.py and pages.py.

Japanese discs carry data the NA pipeline schema (info.csv / books.csv) has no
column for: yen price, English-subtitle status, the English series name, the
CDJapan English product title / playback region, and an international buy link.
Rather than widen the core CSV schemas (which every NA scraper shares), that
data lives in three small sidecar caches committed alongside info.csv:

  rakuten.csv  jan,link,price,subs_hint,catalog      (rewritten every Rakuten run)
  cdjapan.csv  catalog,found,title_en,subs,disc_region,checked  (append/refresh cache)
  anilist.csv  serieskey,query,english,romaji,anilist_id,checked (append cache)

pages.py joins them onto data.json rows by JAN (falling back to store link).
"""
from __future__ import annotations

import csv
import datetime
import html
import re
import unicodedata
from dataclasses import dataclass, fields
from pathlib import Path

from utils import Book, Info, Series, clean_str

RAKUTEN_CSV = Path('rakuten.csv')
HMV_CSV = Path('hmv.csv')
CDJAPAN_CSV = Path('cdjapan.csv')
ANILIST_CSV = Path('anilist.csv')

CDJAPAN_PRODUCT = 'https://www.cdjapan.co.jp/product/{}'

# ---------------------------------------------------------------- title parsing

# 【…】 lenticular brackets: Rakuten uses them for format (【Blu-ray】), store
# bonuses (【楽天ブックス限定特典】) and misc flags — never part of the work title.
LENTICULAR = re.compile(r'[【\[［][^】\]］]*[】\]］]')
# trailing / inline parentheticals: editions (初回生産限定版), bonus goods
# (アクリルスタンド付き), packaging notes. Both ASCII and full-width parens.
PARENS = re.compile(r'\s*[\(（][^\)）]*[\)）]')
EDITION_WORDS = re.compile(
    r'(?:初回|完全|期間|数量)?(?:生産)?限定(?:版|盤|生産)?|特装(?:限定)?版|通常版|豪華版|'
    r'スペシャル(?:・)?エディション|コレクターズ(?:・)?エディション|デラックス(?:・)?エディション|'
    r'スチールブック(?:仕様)?|steel\s*book|special\s*edition|limited\s*edition|'
    r'blu-?ray\s*box|dvd\s*box|ブルーレイ\s*box|box\s*set|\bbox\b|ボックス',
    flags=re.IGNORECASE)
FORMAT_WORDS = re.compile(
    r'4k\s*ultra\s*hd(?:\s*blu-?ray)?|ultra\s*hd\s*blu-?ray|4k\s*uhd|\buhd\b|'
    r'blu-?ray|ブルーレイ|\bdvd\b|\bbd\b', flags=re.IGNORECASE)
VOLUME = re.compile(
    r'\s*(?:vol(?:ume)?\.?\s*(?P<a>\d+(?:\.\d+)?)'
    r'|第\s*(?P<b>\d+)\s*巻'
    r'|(?P<c>\d+)\s*巻'
    r'|(?P<d>上|中|下)巻)', flags=re.IGNORECASE)
TRAILING_NUMBER = re.compile(r'(?<=[^\d\s])\s+(?P<n>\d{1,2})$')
LIVE_ACTION = re.compile(
    r'ライブ|LIVE|イベント|舞台|ミュージカル|朗読劇|実写|コンサート|ステージ|'
    r'声優|ラジオ|\bradio\b', flags=re.IGNORECASE)
LIMITED = re.compile(r'限定|limited', flags=re.IGNORECASE)
STEELBOOK = re.compile(r'スチールブック|steel\s*book', flags=re.IGNORECASE)
BONUS = re.compile(r'特典|限定特典|先着|楽天ブックス')
CATALOG_IN_TEXT = re.compile(r'\b([A-Z]{2,6}-\d{3,6}[A-Z]?)\b')
ENG_SUBS_HINT = re.compile(
    r'英語字幕|字幕[^。\n]{0,30}英語|英語[^。\n]{0,10}字幕|english\s+subtitles?|'
    r'subtitles?[^.\n]{0,30}english', flags=re.IGNORECASE)


def nfkc(s: str) -> str:
    return unicodedata.normalize('NFKC', s or '')


def disc_format(title: str) -> str:
    """'4K UHD' / 'Blu-ray' / 'DVD' / '' from a Rakuten product title."""
    t = nfkc(title).lower()
    if re.search(r'4k\s*ultra\s*hd|ultra\s*hd\s*blu|4k\s*uhd|\buhd\b|【4k', t):
        return '4K UHD'
    if re.search(r'blu-?ray|ブルーレイ|\bbd\b', t):
        return 'Blu-ray'
    if re.search(r'\bdvd\b', t):
        return 'DVD'
    return ''


def edition(title: str) -> str:
    if STEELBOOK.search(title or ''):
        return 'SteelBook'
    # bonus-goods brackets (【楽天ブックス限定特典】) say "限定" about the
    # freebie, not the disc, so look only outside 【…】
    if LIMITED.search(LENTICULAR.sub(' ', nfkc(title))):
        return 'LE'
    return ''


def display_title(raw: str) -> str:
    """Japanese display title: drop 【…】 store/format brackets and bonus-goods
    parentheticals, keep edition parentheticals (初回生産限定版) readable."""
    t = nfkc(raw)
    t = LENTICULAR.sub(' ', t)

    def keep_edition(m: re.Match[str]) -> str:
        inner = m.group(0)
        if BONUS.search(inner) or not EDITION_WORDS.search(inner):
            return ''
        return inner
    t = PARENS.sub(keep_edition, t)
    t = re.sub(r'\s+', ' ', t).strip(' ・-–—:：')
    return t


def volume(raw: str) -> str:
    t = PARENS.sub('', LENTICULAR.sub(' ', nfkc(raw))).strip()
    if m := VOLUME.search(t):
        if d := m.group('d'):
            return {'上': '1', '中': '2', '下': '3'}[d]
        return m.group('a') or m.group('b') or m.group('c') or ''
    if m := TRAILING_NUMBER.search(t):
        return m.group('n')
    return ''


def series_title(raw: str) -> str:
    """Japanese series base title (no format/edition/volume), used for the
    series key and as the AniList search query."""
    t = nfkc(raw)
    t = LENTICULAR.sub(' ', t)
    t = PARENS.sub(' ', t)
    t = VOLUME.sub(' ', t)
    t = EDITION_WORDS.sub(' ', t)
    t = FORMAT_WORDS.sub(' ', t)
    t = re.sub(r'\s+', ' ', t).strip()
    t = TRAILING_NUMBER.sub('', t)
    t = re.sub(r'[\s・\-–—:：/＋+&]+$', '', t).strip()
    return t


def is_live_action(raw: str) -> bool:
    return bool(LIVE_ACTION.search(nfkc(raw)))


def sales_date(s: str) -> datetime.date | None:
    """Rakuten salesDate: '2026年10月24日', '2026年10月24日頃', '2026年10月下旬',
    '2026年10月', '2026年冬'. Partial dates resolve to the end of their window so
    a pre-order never appears earlier than it can actually ship."""
    s = nfkc(s)
    if m := re.search(r'(\d{4})年(\d{1,2})月(\d{1,2})日', s):
        try:
            return datetime.date(int(m[1]), int(m[2]), int(m[3]))
        except ValueError:
            return None
    if m := re.search(r'(\d{4})年(\d{1,2})月(上旬|中旬|下旬|末)?', s):
        year, month = int(m[1]), int(m[2])
        if not 1 <= month <= 12:
            return None
        last = (datetime.date(year + month // 12, month % 12 + 1, 1) - datetime.timedelta(days=1)).day
        day = {'上旬': 10, '中旬': 20}.get(m[3] or '', last)
        return datetime.date(year, month, day)
    return None


def eng_subs_hint(text: str) -> bool:
    return bool(ENG_SUBS_HINT.search(nfkc(text)))


def catalog_from(maker_code: str, caption: str) -> str:
    code = nfkc(maker_code).strip().upper()
    if re.fullmatch(r'[A-Z0-9]{2,8}-[A-Z0-9]{2,8}', code):
        return code
    if m := CATALOG_IN_TEXT.search(nfkc(caption).upper()):
        return m.group(1)
    return code


# ---------------------------------------------------------------- JP parse step

def parse_jp(series: Series, info: dict[str, list[Info]], links=None) -> dict[str, list[Book]]:
    """Book rows for Japanese releases. The generic NA parser guesses volumes
    across English titles (diff_list/copy) which garbles Japanese names, so JP
    rows keep their Japanese display title and a directly parsed volume."""
    out: dict[str, list[Book]] = {}
    for fmt, lst in info.items():
        out[fmt] = [Book.from_info(series.key, inf, inf.title, volume(inf.title)) for inf in lst]
    return out


# parse.py dispatches publisher-style modules by calling `module.parse`
parse = parse_jp


# ---------------------------------------------------------------- sidecar caches

@dataclass
class RakutenRow:
    jan: str
    link: str
    price: str = ''
    subs_hint: str = ''
    catalog: str = ''


@dataclass
class HmvRow:
    sku: str
    link: str
    price: str = ''
    catalog: str = ''
    label: str = ''
    subs_hint: str = ''
    checked: str = ''


@dataclass
class CdjapanRow:
    catalog: str
    found: str = ''        # '1' found / '0' not on CDJapan
    title_en: str = ''
    subs: str = ''         # 'eng' / 'none' / '' unknown
    disc_region: str = ''  # 'Free' / 'A' / 'B' / '2' ...
    checked: str = ''      # ISO date of last fetch
    jan: str = ''          # 13-digit JAN/GTIN-13 from CDJapan


@dataclass
class AnilistRow:
    serieskey: str
    query: str = ''
    english: str = ''
    romaji: str = ''
    anilist_id: str = ''
    checked: str = ''


def _load(path: Path, cls) -> dict[str, object]:
    rows: dict[str, object] = {}
    if not path.is_file():
        return rows
    n = len(fields(cls))
    with open(path, encoding='utf-8', newline='') as f:
        for line in csv.reader(f):
            if not line or not line[0]:
                continue
            line = (line + [''] * n)[:n]
            rows[line[0]] = cls(*line)
    return rows


def _save(path: Path, rows) -> None:
    with open(path, 'w', encoding='utf-8', newline='') as f:
        w = csv.writer(f)
        for key in sorted(rows):
            r = rows[key]
            w.writerow([getattr(r, fl.name) for fl in fields(r)])


def load_rakuten() -> dict[str, RakutenRow]:
    return _load(RAKUTEN_CSV, RakutenRow)


def save_rakuten(rows: dict[str, RakutenRow]) -> None:
    _save(RAKUTEN_CSV, rows)


def load_hmv() -> dict[str, HmvRow]:
    return _load(HMV_CSV, HmvRow)


def save_hmv(rows: dict[str, HmvRow]) -> None:
    _save(HMV_CSV, rows)


def load_cdjapan() -> dict[str, CdjapanRow]:
    return _load(CDJAPAN_CSV, CdjapanRow)


def save_cdjapan(rows: dict[str, CdjapanRow]) -> None:
    _save(CDJAPAN_CSV, rows)


def load_anilist() -> dict[str, AnilistRow]:
    return _load(ANILIST_CSV, AnilistRow)


def save_anilist(rows: dict[str, AnilistRow]) -> None:
    _save(ANILIST_CSV, rows)


# ---------------------------------------------------------------- CDJapan page

CDJ_NAME = re.compile(r'<span itemprop="name">(.*?)</span>', re.S)
CDJ_JAN = re.compile(r'itemprop="gtin13"[^>]*?(?:content="(\d{12,13})"|>(\d{12,13})<)', re.S)
TAG = re.compile(r'<[^>]+>')
ENG_TITLE_NOISE = re.compile(
    r'\s*\[(?:[^\]]*(?:Limited|Regular|Edition|Release|w/|Bonus|Blu-ray|DVD|4K)[^\]]*)\]'
    r'|\s*\((?:[^)]*(?:Limited|Regular|Edition|Release|w/|Bonus|Blu-ray|DVD|4K)[^)]*)\)',
    re.I)
ENG_VOLUME = re.compile(r'\s*(?:Vol\.?|Volume)\s*\d+(?:\.\d+)?\b.*$', re.I)


def _text(fragment: str) -> str:
    return re.sub(r'\s+', ' ', html.unescape(TAG.sub(' ', fragment))).strip()


def _cell(html_text: str, label: str) -> str:
    pattern = r'<th>\s*' + re.escape(label) + r'\s*</th>\s*<td>(.*?)</td>'
    if m := re.search(pattern, html_text, re.S | re.I):
        return _text(m.group(1))
    return ''


def parse_cdjapan(html_text: str) -> tuple[str, str, str]:
    """(english product title, subs 'eng'/'none'/'', disc region) from a
    CDJapan product page."""
    title = ''
    if m := CDJ_NAME.search(html_text):
        title = _text(m.group(1))
    subs_text = _cell(html_text, 'Subtitles')
    if not subs_text:
        subs = ''
    elif re.search(r'english', subs_text, re.I):
        subs = 'eng'
    else:
        subs = 'none'
    region = _cell(html_text, 'Region')
    region = {'free': 'Free', 'all': 'Free', '0': 'Free'}.get(region.lower(), region.upper() if len(region) <= 3 else region)
    return title, subs, region


def parse_cdjapan_jan(html_text: str) -> str:
    if m := CDJ_JAN.search(html_text):
        return m.group(1) or m.group(2) or ''
    return ''


def english_series(cdj_title: str) -> str:
    """'Shangri-la Frontier Vol.1 [Limited Release]' -> 'Shangri-la Frontier'."""
    t = ENG_TITLE_NOISE.sub('', cdj_title or '')
    t = ENG_VOLUME.sub('', t)
    return re.sub(r'\s+', ' ', t).strip(' -:')


def same_series(a: str, b: str) -> bool:
    ca, cb = clean_str(nfkc(a)), clean_str(nfkc(b))
    return bool(ca and cb) and (ca == cb or ca.startswith(cb) or cb.startswith(ca))
