"""Dedicated Maaya Sakamoto (坂本真綾) all-media release tracker.

Fetches Maaya Sakamoto's HMV&BOOKS online all-media catalog (CD, Blu-ray,
4K UHD, DVD, Vinyl, Books, etc., sorted newest-first), enriches recent/upcoming
releases with catalog numbers & labels via the shared `hmv.csv` cache, and
publishes:
  - maaya.json  (consumed by the Maaya tab in anime-shelf-pwa)
  - maaya.xml   (RSS 2.0 feed for instant phone / RSS-reader notifications)
"""
from __future__ import annotations

import datetime
import email.utils
import json
import os
import re
import time
import warnings
from pathlib import Path
from urllib.parse import quote_plus
from xml.sax.saxutils import escape as xml_escape

import jpmeta
import translate
from session import Session
from source.hmv import decode_hmv, parse_item_detail, parse_listing_page

MAAYA_ARTIST_URL = (
    'https://www.hmv.co.jp/artist_%E5%9D%82%E6%9C%AC%E7%9C%9F%E7%B6%BE_000000000073786'
    '/media_all/pagesize_3/sort_datedesc/'
)
MAAYA_JSON = Path('maaya.json')
MAAYA_RSS = Path('maaya.xml')
FEED_BASE = os.getenv('MAAYA_FEED_BASE', 'https://slerch666.github.io/animerelease.github.io')
DETAIL_SECONDS = int(os.getenv('MAAYA_DETAIL_SECONDS', '90'))
DETAIL_CUTOFF = datetime.date(2024, 1, 1)


def normalize_media_format(cat_label: str, raw_title: str) -> str:
    combined = jpmeta.nfkc(f'{cat_label} {raw_title}').lower()
    if re.search(r'4k\s*ultra\s*hd|ultra\s*hd\s*blu|4k\s*uhd|\buhd\b', combined):
        return '4K UHD'
    cat = jpmeta.nfkc(cat_label).lower()
    if 'blu-ray' in cat or 'ブルーレイ' in cat:
        return 'Blu-ray'
    if 'dvd' in cat:
        return 'DVD'
    if 'アナログ' in cat or 'lp' in cat or 'vinyl' in cat or 'レコード' in cat:
        return 'Vinyl'
    if '本' in cat or 'book' in cat or '雑誌' in cat or '書籍' in cat:
        return 'Book'
    if 'cd' in cat or 'マキシ' in cat or 'シングル' in cat or 'アルバム' in cat:
        return 'CD'
    if fmt := jpmeta.disc_format(raw_title):
        return fmt
    if re.search(r'\bcd\b|シングル|アルバム', combined):
        return 'CD'
    return 'Other'


def load_prior_first_seen() -> dict[str, str]:
    if not MAAYA_JSON.is_file():
        return {}
    try:
        data = json.loads(MAAYA_JSON.read_text(encoding='utf-8'))
        return {
            str(it['sku']): str(it['firstSeen'])
            for it in (data.get('items') or [])
            if isinstance(it, dict) and it.get('sku') and it.get('firstSeen')
        }
    except (ValueError, OSError):
        return {}


def build_rss(items: list[dict], updated_iso: str) -> str:
    now_rfc = email.utils.format_datetime(datetime.datetime.now(datetime.timezone.utc))
    lines = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<rss version="2.0" xmlns:atom="http://www.w3.org/2005/Atom">',
        '  <channel>',
        '    <title>Maaya Sakamoto (坂本真綾) Releases</title>',
        f'    <link>{xml_escape(FEED_BASE)}/maaya.xml</link>',
        f'    <atom:link href="{xml_escape(FEED_BASE)}/maaya.xml" rel="self" type="application/rss+xml" />',
        '    <description>New and upcoming CD, Blu-ray, DVD, Vinyl, and Book releases by Maaya Sakamoto (坂本真綾).</description>',
        '    <language>ja</language>',
        f'    <lastBuildDate>{now_rfc}</lastBuildDate>',
    ]
    for it in items[:40]:
        title = f"[{it['format']}] {it['title']}"
        if it.get('date'):
            title += f" ({it['date']})"
        desc_parts = [f"Format: {it['format']}"]
        if it.get('date'):
            desc_parts.append(f"Release Date: {it['date']}")
        if it.get('price'):
            desc_parts.append(f"Price: ¥{int(it['price']):,}")
        if it.get('catalog'):
            desc_parts.append(f"Catalog: {it['catalog']}")
        if it.get('cdjapanUrl'):
            desc_parts.append(f"CDJapan: {it['cdjapanUrl']}")
        desc = ' | '.join(desc_parts)
        try:
            dt = datetime.datetime.fromisoformat(it['firstSeen'].replace('Z', '+00:00'))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=datetime.timezone.utc)
            pub = email.utils.format_datetime(dt)
        except (ValueError, KeyError):
            pub = now_rfc
        lines.extend([
            '    <item>',
            f'      <title>{xml_escape(title)}</title>',
            f'      <link>{xml_escape(it.get("cdjapanUrl") or it["hmvUrl"])}</link>',
            f'      <guid isPermaLink="false">maaya-hmv-{xml_escape(it["sku"])}</guid>',
            f'      <pubDate>{pub}</pubDate>',
            f'      <description>{xml_escape(desc)}</description>',
            '    </item>',
        ])
    lines.extend(['  </channel>', '</rss>', ''])
    return '\n'.join(lines)


def main() -> None:
    prior_seen = load_prior_first_seen()
    now_iso = datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0).isoformat().replace('+00:00', 'Z')
    today = datetime.date.today()

    with Session() as session:
        resp = session.get(MAAYA_ARTIST_URL)
        if resp is None or resp.status_code != 200:
            warnings.warn('Maaya Sakamoto: failed to fetch HMV artist catalog', RuntimeWarning)
            return
        cards = parse_listing_page(decode_hmv(resp.content))
        if not cards:
            warnings.warn('Maaya Sakamoto: 0 items parsed from HMV artist catalog', RuntimeWarning)
            return

        hmv_cache = jpmeta.load_hmv()
        deadline = time.monotonic() + DETAIL_SECONDS
        fetched = 0
        for c in cards:
            # Enrich recent/upcoming items with catalog & label
            is_recent = c['date'] is None or c['date'] >= DETAIL_CUTOFF
            row = hmv_cache.get(c['sku'])
            if is_recent and (not row or not row.checked) and time.monotonic() <= deadline:
                detail_resp = session.get(c['link'])
                fetched += 1
                row = row or jpmeta.HmvRow(c['sku'], c['link'], c['price'])
                row.link = c['link']
                if c['price']:
                    row.price = c['price']
                row.checked = today.isoformat()
                if detail_resp is not None and detail_resp.status_code == 200:
                    cat, label, subs = parse_item_detail(decode_hmv(detail_resp.content))
                    if cat:
                        row.catalog = cat
                    if label:
                        row.label = label
                    if subs:
                        row.subs_hint = subs
                hmv_cache[c['sku']] = row
        if fetched:
            jpmeta.save_hmv(hmv_cache)

    mt = translate.fill(c['raw_title'] for c in cards)
    items: list[dict] = []
    for c in cards:
        row = hmv_cache.get(c['sku'])
        catalog = row.catalog if row else ''
        label = (row.label if row and row.label else '') or 'Flying Dog'
        fmt = normalize_media_format(c['cat_label'], c['raw_title'])
        price_int = int(c['price']) if c['price'].isdigit() else None
        cdjapan_url = (
            jpmeta.CDJAPAN_PRODUCT.format(catalog)
            if catalog
            else f'https://www.cdjapan.co.jp/searches?q={quote_plus(c["raw_title"])}'
        )
        items.append({
            'id': f'hmv:{c["sku"]}',
            'sku': c['sku'],
            'title': c['raw_title'],
            'titleEn': translate.english(mt, c['raw_title']),
            'titleEnMT': True,
            'format': fmt,
            'edition': jpmeta.edition(c['raw_title']),
            'date': c['date'].isoformat() if c['date'] else '',
            'price': price_int,
            'currency': 'JPY' if price_int else '',
            'catalog': catalog,
            'label': label,
            'hmvUrl': c['link'],
            'cdjapanUrl': cdjapan_url,
            'firstSeen': prior_seen.get(c['sku'], now_iso),
        })

    # Sort newest release date first (undated at top since they're newly announced TBDs)
    items.sort(key=lambda x: (x['date'] != '', x['date']), reverse=True)

    payload = {
        'artist': '坂本真綾',
        'artistEn': 'Maaya Sakamoto',
        'updatedAt': now_iso,
        'rssUrl': f'{FEED_BASE}/maaya.xml',
        'items': items,
    }
    MAAYA_JSON.write_text(json.dumps(payload, ensure_ascii=False, separators=(',', ':')), encoding='utf-8')
    MAAYA_RSS.write_text(build_rss(items, now_iso), encoding='utf-8')
    print(f'maaya: {len(items)} items written ({fetched} details fetched)', flush=True)


if __name__ == '__main__':
    main()
