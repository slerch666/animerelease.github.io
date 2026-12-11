"""HMV&BOOKS online (www.hmv.co.jp) — Keyless Japanese anime Blu-ray & 4K UHD source.

Scrapes HMV Japan's server-rendered Shift_JIS (cp932) anime Blu-ray listings
(which include both Blu-ray and 4K Ultra HD Blu-ray):
  - Upcoming releases:  /outsoon/top/2_630/format/23/pagenum/{p}/?pagesize=3
  - Recent releases:    /justout/top/2_630/format/23/pagenum/{p}/?pagesize=3

Each listing card already carries the Japanese title, HMV SKU/URL, tax-included
yen price, and exact street date. A time-budgeted, cached per-item detail pass
(`hmv.csv`) adds the catalog number (`BCXA-1920`, `ONXD-2043`, ...) and label,
which then feeds into our existing AniList (English series name) and CDJapan
(JAN barcode, confirmed English subtitles, disc playback region, international
buy link) enrichment caches.
"""
from __future__ import annotations

import datetime
import html
import json
import os
import re
import time
import warnings
from urllib.parse import urljoin

import jpmeta
from session import Session, robots_allowed
from source.rakuten import enrich_anilist
from utils import EPOCH, Info, Series

NAME = 'HMV Japan'

BASE = 'https://www.hmv.co.jp'
OUTSOON_URL = f'{BASE}/outsoon/top/2_630/format/23/pagenum/{{page}}/?pagesize=3'
JUSTOUT_URL = f'{BASE}/justout/top/2_630/format/23/pagenum/{{page}}/?pagesize=3'
MAX_PAGES = 15

START = datetime.date.fromisoformat(os.getenv('HMV_START', '2026-10-01'))
DETAIL_SECONDS = int(os.getenv('HMV_DETAIL_SECONDS', '240'))
CDJAPAN_SECONDS = int(os.getenv('CDJAPAN_SECONDS', '600'))
CDJAPAN_RETRY_DAYS = 14

LI_CARD = re.compile(r'<li class="list[^"]*"[^>]*>(.*?)</li>', re.S)
TITLE_LINK = re.compile(r'<h3 class="title">\s*<a[^>]*href="([^"]+)"[^>]*>(.*?)</a>', re.S)
CATEGORY_TAG = re.compile(r'<p class="itemCategory">(.*?)</p>', re.S)
PRICE_RE = re.compile(r'価格.*?￥([\d,]+)', re.S)
ANY_PRICE_RE = re.compile(r'￥([\d,]+)')
DATE_RE = re.compile(r'発売日.*?(\d{4}年\d{1,2}月\d{1,2}日)', re.S)
ANY_DATE_RE = re.compile(r'(\d{4}年\d{1,2}月\d{1,2}日)')
SKU_FROM_URL = re.compile(r'_(\d+)(?:[#?].*)?$')
TAG_RE = re.compile(r'<[^>]+>')

# Store-exclusive goods bundles (acrylic stands, multi-volume simultaneous sets)
STORE_BUNDLE = re.compile(
    r'＠?Loppi[・･]?HMV限定セット|同時購入セット|全巻購入セット|アクリル(?:プレート|スタンド)付',
    re.I,
)

# Item detail page extractors
LD_JSON = re.compile(r'<script[^>]*type="application/ld\+json"[^>]*>(.*?)</script>', re.S | re.I)
TITLE_CATALOG = re.compile(r'\|\s*HMV&amp;BOOKS online\s*-\s*([A-Z0-9]{2,8}-[A-Z0-9]{2,8})', re.I)
PLAIN_CATALOG = re.compile(r'\b([A-Z]{2,6}-\d{3,6}[A-Z]?)\b')
COMPACT_CATALOG = re.compile(r'^([A-Z]{2,6})(\d{3,6}[A-Z]?)$')
LABEL_SPEC = re.compile(r'レーベル\s*</th>\s*<td[^>]*>(.*?)</td>|レーベル\s*</dt>\s*<dd[^>]*>(.*?)</dd>', re.S)


def decode_hmv(content: bytes) -> str:
    return content.decode('cp932', errors='ignore')


def _clean_html(s: str) -> str:
    return re.sub(r'\s+', ' ', html.unescape(TAG_RE.sub(' ', s or ''))).strip()


def normalize_catalog(code: str) -> str:
    c = jpmeta.nfkc(code).strip().upper()
    if '-' in c and re.fullmatch(r'[A-Z0-9]{2,8}-[A-Z0-9]{2,8}', c):
        return c
    if m := COMPACT_CATALOG.fullmatch(c):
        return f'{m.group(1)}-{m.group(2)}'
    return c if re.fullmatch(r'[A-Z0-9-]{4,16}', c) else ''


def parse_listing_page(html_text: str) -> list[dict]:
    """Extract product cards from an HMV outsoon/justout/media_all HTML page."""
    items: list[dict] = []
    seen_skus: set[str] = set()
    for m in LI_CARD.finditer(html_text):
        card = m.group(1)
        if '/item_' not in card:
            continue
        tm = TITLE_LINK.search(card)
        if not tm:
            continue
        href = tm.group(1).split('#')[0].split('?')[0]
        raw_title = _clean_html(tm.group(2))
        if not raw_title:
            continue
        sm = SKU_FROM_URL.search(href)
        sku = sm.group(1) if sm else ''
        if not sku or sku in seen_skus:
            continue
        seen_skus.add(sku)

        cm = CATEGORY_TAG.search(card)
        cat_label = _clean_html(cm.group(1)) if cm else ''

        pm = PRICE_RE.search(card) or ANY_PRICE_RE.search(card)
        price = pm.group(1).replace(',', '') if pm else ''

        dm = DATE_RE.search(card) or ANY_DATE_RE.search(card)
        date = jpmeta.sales_date(dm.group(1)) if dm else None

        items.append({
            'sku': sku,
            'link': urljoin(BASE, href),
            'raw_title': raw_title,
            'cat_label': cat_label,
            'price': price,
            'date': date,
        })
    return items


def parse_item_detail(html_text: str) -> tuple[str, str, str]:
    """Extract (catalog, label, subs_hint) from an HMV item detail page."""
    catalog = ''
    label = ''

    if m := TITLE_CATALOG.search(html_text):
        catalog = normalize_catalog(m.group(1))

    for jm in LD_JSON.finditer(html_text):
        try:
            data = json.loads(jm.group(1))
        except ValueError:
            continue
        if isinstance(data, list):
            data = next((d for d in data if isinstance(d, dict) and d.get('@type') == 'Product'), {})
        if not isinstance(data, dict) or data.get('@type') != 'Product':
            continue
        if not catalog and data.get('productID'):
            catalog = normalize_catalog(str(data['productID']))
        brand = data.get('brand')
        if isinstance(brand, dict) and brand.get('name'):
            label = str(brand['name']).strip()
        elif isinstance(brand, str) and brand.strip():
            label = brand.strip()

    if not label:
        if lm := LABEL_SPEC.search(html_text):
            label = _clean_html(lm.group(1) or lm.group(2) or '')

    if not catalog:
        # Look near カタログNo if title & ld+json didn't have it
        idx = html_text.find('カタログNo')
        if idx >= 0:
            if cm := PLAIN_CATALOG.search(html_text[idx:idx + 300]):
                catalog = normalize_catalog(cm.group(1))

    subs_hint = 'eng' if jpmeta.eng_subs_hint(html_text) else ''
    return catalog, label, subs_hint


def iter_listing(session: Session, template: str):
    for page in range(1, MAX_PAGES + 1):
        url = template.format(page=page)
        resp = session.get(url)
        if resp is None or resp.status_code != 200:
            break
        text = decode_hmv(resp.content)
        cards = parse_listing_page(text)
        if not cards:
            break
        yield from cards
        if len(cards) < 60:
            break


def enrich_hmv_details(session: Session, cards: list[dict], cache: dict[str, jpmeta.HmvRow]) -> None:
    today = datetime.date.today()
    todo = [c for c in cards if c['sku'] not in cache or not cache[c['sku']].checked]
    # Nearest release date first so upcoming discs get catalog/label fastest
    todo.sort(key=lambda c: abs((c['date'] - today).days) if c['date'] else 10**6)

    deadline = time.monotonic() + DETAIL_SECONDS
    fetched = 0
    for c in todo:
        if time.monotonic() > deadline:
            break
        resp = session.get(c['link'])
        fetched += 1
        row = cache.get(c['sku']) or jpmeta.HmvRow(c['sku'], c['link'], c['price'])
        row.link = c['link']
        if c['price']:
            row.price = c['price']
        row.checked = today.isoformat()
        if resp is not None and resp.status_code == 200:
            cat, label, subs = parse_item_detail(decode_hmv(resp.content))
            if cat:
                row.catalog = cat
            if label:
                row.label = label
            if subs:
                row.subs_hint = subs
        cache[c['sku']] = row
    jpmeta.save_hmv(cache)
    print(f'{NAME}: item details {fetched} fetched, {len(cache)} cached', flush=True)


def enrich_cdjapan_for_hmv(session: Session, infos: list[Info]) -> dict[str, jpmeta.CdjapanRow]:
    cache = jpmeta.load_cdjapan()
    today = datetime.date.today()

    def due(inf: Info) -> bool:
        row = cache.get(inf.catalog)
        if not row:
            return True
        if row.found == '1' and row.title_en and row.jan:
            return False
        try:
            return (today - datetime.date.fromisoformat(row.checked)).days >= CDJAPAN_RETRY_DAYS
        except ValueError:
            return True

    todo = sorted(
        (i for i in infos if i.catalog and due(i)),
        key=lambda i: (abs((i.date - today).days) if i.date != EPOCH else 10**6, i.catalog),
    )

    deadline = time.monotonic() + CDJAPAN_SECONDS
    fetched = 0
    seen: set[str] = set()
    for inf in todo:
        if time.monotonic() > deadline:
            break
        if inf.catalog in seen:
            continue
        seen.add(inf.catalog)
        url = jpmeta.CDJAPAN_PRODUCT.format(inf.catalog)
        if not robots_allowed(url):
            break
        resp = session.get(url)
        fetched += 1
        row = jpmeta.CdjapanRow(inf.catalog, checked=today.isoformat())
        if resp is not None and resp.status_code == 200 and 'itemprop="name"' in resp.text:
            row.found = '1'
            row.title_en, row.subs, row.disc_region = jpmeta.parse_cdjapan(resp.text)
            row.jan = jpmeta.parse_cdjapan_jan(resp.text)
        else:
            row.found = '0'
        cache[inf.catalog] = row
    jpmeta.save_cdjapan(cache)
    print(f'{NAME}: CDJapan {fetched} fetched, {len(cache)} cached', flush=True)
    return cache


def build_record(card: dict, hmv_row: jpmeta.HmvRow | None,
                 cdj_cache: dict[str, jpmeta.CdjapanRow]) -> tuple[Series, Info] | None:
    raw = card['raw_title']
    if STORE_BUNDLE.search(raw):
        return None
    date = card['date']
    if date and date < START:
        return None

    fmt = jpmeta.disc_format(raw)
    if not fmt:
        fmt = 'Blu-ray' if 'blu-ray' in (card.get('cat_label') or '').lower() else ''
    if fmt not in ('Blu-ray', '4K UHD'):
        return None

    title = jpmeta.display_title(raw)
    base = jpmeta.series_title(raw) or title
    if not title:
        return None

    catalog = hmv_row.catalog if hmv_row else ''
    label = (hmv_row.label if hmv_row and hmv_row.label else '') or NAME
    cdj = cdj_cache.get(catalog) if catalog else None
    jan = cdj.jan if cdj and cdj.found == '1' else ''

    series = Series(None, base)
    series.origin = 'JP'
    if jpmeta.is_live_action(raw):
        series.category = 'live-action'
    elif '劇場版' in raw or '映画' in raw:
        series.category = 'movie'

    inf = Info(series.key, card['link'], NAME, label, title, 0, fmt,
               jan if len(jan) in (12, 13) else '', catalog, 'JP',
               jpmeta.edition(raw), date or EPOCH)
    return series, inf


def scrape_full(series: set[Series], info: set[Info]) -> tuple[set[Series], set[Info]]:
    cards_by_sku: dict[str, dict] = {}
    with Session() as session:
        for template in (OUTSOON_URL, JUSTOUT_URL):
            for card in iter_listing(session, template):
                if STORE_BUNDLE.search(card['raw_title']):
                    continue
                if card['date'] and card['date'] < START:
                    continue
                cards_by_sku.setdefault(card['sku'], card)

        if not cards_by_sku:
            warnings.warn(f'{NAME}: 0 cards fetched from HMV listings', RuntimeWarning)
            return series, set()

        hmv_cache = jpmeta.load_hmv()
        # Keep listing prices/links fresh in hmv.csv even before detail fetch
        for sku, c in cards_by_sku.items():
            row = hmv_cache.get(sku) or jpmeta.HmvRow(sku, c['link'], c['price'])
            row.link = c['link']
            if c['price']:
                row.price = c['price']
            hmv_cache[sku] = row

        cards = list(cards_by_sku.values())
        enrich_hmv_details(session, cards, hmv_cache)

        cdj_cache = jpmeta.load_cdjapan()
        prelim_infos: list[Info] = []
        for c in cards:
            built = build_record(c, hmv_cache.get(c['sku']), cdj_cache)
            if built:
                prelim_infos.append(built[1])

        cdj_cache = enrich_cdjapan_for_hmv(session, prelim_infos)

        fresh: set[Info] = set()
        by_key = {s.key: s for s in series}
        for c in cards:
            built = build_record(c, hmv_cache.get(c['sku']), cdj_cache)
            if not built:
                continue
            s, inf = built
            if old := by_key.get(s.key):
                old.origin = old.origin or 'JP'
                if s.category == 'live-action' or (s.category and not old.category):
                    old.category = s.category
            else:
                series.add(s)
                by_key[s.key] = s
            fresh.add(inf)

        # Carry forward prior HMV rows older than this run's oldest fetched date
        if fresh:
            oldest = min((i.date for i in fresh if i.date != EPOCH), default=START)
            links_seen = {i.link for i in fresh}
            for inf in info:
                if inf.date != EPOCH and START <= inf.date < oldest and inf.link not in links_seen:
                    fresh.add(inf)

            jp_series = [by_key[k] for k in sorted({i.serieskey for i in fresh}) if k in by_key]
            enrich_anilist(jp_series)

    return series, fresh


def scrape(series: set[Series], info: set[Info]) -> tuple[set[Series], set[Info]]:
    return scrape_full(series, info)
