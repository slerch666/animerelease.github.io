"""GKIDS Store — Shopify products.json scraper.

store.gkids.com is a keyless, paginated Shopify storefront carrying GKIDS Films
and select Anime Limited physical releases (4K UHD / Blu-ray / DVD) alongside
vinyl soundtracks and merch. Everything needed — format, edition, UPC/EAN (in
variant `sku`), region, release date (in `body_html`), and genre tags — lives
in the single `products.json` feed, so no per-product HTML fetches are needed.

Filtering & quirks (verified against the live feed):
  - Merch/vinyl/soundtracks/books/apparel are excluded (`product_type`,
    `Merch_*` tags, variant/title tokens without a disc format).
  - Format priority is variant title -> product title -> tags -> product_type.
    Title must beat `product_type` and tags because some listings carry wrong
    values (e.g. `Only Yesterday [Blu-ray + DVD]` has `product_type='DVD'`;
    `The Boy and the Heron Limited Edition Steelbook [Blu-ray + DVD]` has a
    stray `Product Type_4K UHD` tag).
  - Edition checks `product_type`/`title`/`variant_title` for SteelBook and
    `title`/`variant_title` for LE (ignoring tags and `product_type` for LE,
    because standard `EVANGELION:3.0+1.11 [Blu-ray]` has stray
    `product_type="Collector's Edition"` and `Grave of the Fireflies` has a
    stray `Product Type_Steelbook` tag).
  - Live-action / stage / documentary releases are tagged
    `Series.category = 'live-action'` from tags/title/curated keys (never raw
    `body_html`, to avoid false positives from bonus-feature descriptions).
"""
import datetime
import html
import re
import warnings

from session import Session
from utils import Info, Series, extract_release_date

NAME = 'GKIDS'

API = 'https://store.gkids.com/products.json'
PRODUCT = 'https://store.gkids.com/products/{}'
LIMIT = 250
MAX_PAGES = 10

EXCLUDED_PRODUCT_TYPES = {
    'merch', 'vinyl', 'book', 'books', 'apparel', 'music', 'soundtrack',
    'accessories', 'poster', 'print', 'clothing', 'gift card', 'gift cards',
}
EXCLUDED_TAGS = {
    'vinyl', 'soundtrack', 'book', 'books', 'artbook', 'apparel', 'merch', 'poster',
}
EXCLUDED_TEXT = re.compile(
    r'vinyl|soundtrack|\bost\b|image\s*album|\b2?lp\b|art\s*book|t-shirt|hoodie|poster|plush|apparel|\bmerch\b',
    re.I,
)
DISC_TOKEN = re.compile(r'4k\s*u?hd|4k\s*ultra\s*hd|\b4k\b|\buhd\b|blu[- ]?ray|\bdvd\b', re.I)

STEELBOOK = re.compile(r'steel\s*book', re.I)
LIMITED = re.compile(r'limited\s*edition|collector[\'’]?s\s*edition|deluxe\s*edition|ultimate\s*edition', re.I)
EDITION_TYPE = re.compile(r'steel\s*book|collector|limited|deluxe', re.I)
UPC_CODE = re.compile(r'^\d{12,13}$')

PREORDER_MARKER = re.compile(r'\s*[\(\[]\s*pre-?order\s*[\)\]]', re.I)
BRACKET_FORMAT = re.compile(
    r'\s*[\[\(]([^\]\)]*(?:blu[- ]?ray|dvd|4k\s*u?hd|4k\s*ultra\s*hd|uhd|digital)[^\]\)]*)[\]\)]',
    re.I,
)
COLLECTOR_IN_BRACKET = re.compile(r'collector[\'’]?s\s+edition', re.I)
LEADING_4K = re.compile(r'^4k\s+uhd\s+', re.I)

NUMERIC_RELEASE_DATE = re.compile(r'Release\s*Date\s*:?\s*(\d{1,2})/(\d{1,2})/(\d{2,4})\b', re.I)
PROSE_RELEASE_DATE = re.compile(
    r'Release\s*Date\s*:?\s*([A-Za-z]+\.?\s+(?:\d{1,2}(?:st|nd|rd|th)?,?\s+)?\d{4})\b',
    re.I,
)
SHIP_RELEASE_DATE = re.compile(
    r'(?:expected\s+to\s+ship|ships\s+(?:on\s+)?)\s*([A-Za-z]+\.?\s+(?:\d{1,2}(?:st|nd|rd|th)?,?\s+)?\d{4})\b',
    re.I,
)
REGION = re.compile(
    r'\bRegion\s*:?\s*(?:Region\s+)?(Free|All|A\s*[/+&]\s*B(?:\s*[/+&]\s*C)?|A\s*/\s*1|B\s*/\s*2|A|B|C|0|1|2)\b',
    re.I,
)

LIVE_ACTION_TAGS = {
    'genre_live action', 'live action', 'live-action', 'genre_documentary', 'documentary',
}
LIVE_ACTION_TITLE = re.compile(r'\blive\s+on\s+stage\b|\blive[- ]action\b', re.I)
LIVE_ACTION_KEYS = {'lindalindalinda'}


def body_text(body_html: str) -> str:
    text = re.sub(r'<[^>]+>', ' ', body_html or '')
    return re.sub(r'\s+', ' ', html.unescape(text)).strip()


def normalize_format(s: str) -> str:
    s = (s or '').strip().lower()
    if re.search(r'4k\s*u?hd|4k\s*ultra\s*hd|\b4k\b|\buhd\b', s):
        return '4K UHD'
    if re.search(r'blu[- ]?ray', s):
        return 'Blu-ray'
    if re.search(r'\bdvd\b', s):
        return 'DVD'
    return ''


def is_excluded(product: dict, variant: dict | None = None) -> bool:
    product_type = (product.get('product_type') or '').strip().lower()
    if product_type in EXCLUDED_PRODUCT_TYPES:
        return True

    tags = product.get('tags') or []
    for tag in tags:
        tl = (tag or '').strip().lower()
        if tl.startswith('merch_') or tl in EXCLUDED_TAGS:
            return True

    if variant:
        vtitle = (variant.get('title') or '').strip()
        if vtitle and vtitle.lower() != 'default title':
            if EXCLUDED_TEXT.search(vtitle) and not DISC_TOKEN.search(vtitle):
                return True

    title = product.get('title') or ''
    if EXCLUDED_TEXT.search(title) and not DISC_TOKEN.search(title):
        return True

    return False


def disc_format(variant_title: str, title: str, tags: list[str], product_type: str) -> str:
    vt = (variant_title or '').strip()
    if vt and vt.lower() != 'default title':
        if fmt := normalize_format(vt):
            return fmt

    if fmt := normalize_format(title):
        return fmt

    # Check widest format across tags first so Product Type_Blu-ray/DVD -> Blu-ray
    tag_formats = {normalize_format(t) for t in (tags or ())}
    for fmt in ('4K UHD', 'Blu-ray', 'DVD'):
        if fmt in tag_formats:
            return fmt

    if fmt := normalize_format(product_type):
        return fmt
    if EDITION_TYPE.search(product_type or ''):
        return 'Blu-ray'
    return ''


def edition(product_type: str, title: str, variant_title: str = '') -> str:
    # Do NOT inspect Shopify tags (stray Product Type_Steelbook on standard Ghibli discs).
    # Do NOT inspect product_type for LE (stray Collector's Edition on standard Evangelion).
    if STEELBOOK.search(f'{product_type} {title} {variant_title}'):
        return 'SteelBook'
    if LIMITED.search(f'{title} {variant_title}'):
        return 'LE'
    return ''


def publisher(vendor: str) -> str:
    v = (vendor or '').strip()
    if not v or v.lower() in ('gkids', 'gkids films'):
        return NAME
    return v


def clean_title(raw: str) -> str:
    t = html.unescape(raw or '').replace('’', "'").strip()
    t = PREORDER_MARKER.sub('', t)

    def _replace_bracket(match: re.Match[str]) -> str:
        inner = match.group(1)
        if COLLECTOR_IN_BRACKET.search(inner):
            return " Collector's Edition"
        return ''

    t = BRACKET_FORMAT.sub(_replace_bracket, t)
    t = LEADING_4K.sub('', t)
    t = re.sub(r'\s+', ' ', t).strip(' \t-–—')
    return t


def release_date(text: str) -> datetime.date | None:
    if not text:
        return None
    if match := NUMERIC_RELEASE_DATE.search(text):
        month, day, year = int(match.group(1)), int(match.group(2)), int(match.group(3))
        if year < 100:
            year += 2000
        try:
            return datetime.date(year, month, day)
        except ValueError:
            return None
    if match := PROSE_RELEASE_DATE.search(text):
        return extract_release_date(match.group(1))
    if match := SHIP_RELEASE_DATE.search(text):
        return extract_release_date(match.group(1))
    return None


def region(text: str) -> str:
    if match := REGION.search(text or ''):
        r = re.sub(r'\s+', '', match.group(1)).upper().replace('+', '/').replace('&', '/')
        if r in ('FREE', 'ALL', '0'):
            return 'FREE'
        if r in ('A/1', 'A', '1'):
            return 'A'
        if r in ('B/2', 'B', '2'):
            return 'B'
        return r
    return 'A'  # GKIDS Store is NA / Region A


def is_live_action(title: str, tags: list[str], series_key: str) -> bool:
    for tag in (tags or ()):
        if (tag or '').strip().lower() in LIVE_ACTION_TAGS:
            return True
    if LIVE_ACTION_TITLE.search(title or ''):
        return True
    return series_key in LIVE_ACTION_KEYS


def parse_product(product: dict) -> list[tuple[Series, Info]]:
    product_type = (product.get('product_type') or '').strip()
    raw_title = product.get('title') or ''
    tags = product.get('tags') or []
    variants = product.get('variants') or [{}]

    if is_excluded(product):
        return []

    cleaned = clean_title(raw_title)
    if not cleaned:
        return []

    text = body_text(product.get('body_html', ''))
    link = PRODUCT.format(product.get('handle', ''))
    pub = publisher(product.get('vendor', ''))
    date = release_date(text)
    reg = region(text)

    series = Series(None, cleaned)
    if is_live_action(cleaned, tags, series.key):
        series.category = 'live-action'

    results_by_fmt: dict[str, tuple[Series, Info]] = {}
    for variant in variants:
        if is_excluded(product, variant):
            continue
        vtitle = (variant.get('title') or '').strip()
        fmt = disc_format(vtitle, raw_title, tags, product_type)
        if not fmt:
            continue

        sku = (variant.get('sku') or '').strip()
        if UPC_CODE.fullmatch(sku):
            upc, catalog = sku, ''
        else:
            upc, catalog = '', sku

        ed = edition(product_type, raw_title, vtitle)
        inf = Info(series.key, link, NAME, pub, cleaned, 0, fmt,
                   upc, catalog, reg, ed, date)

        # Info hashes on (link, format); if a format repeats across variants, prefer one with a UPC
        if fmt not in results_by_fmt or (not results_by_fmt[fmt][1].upc and upc):
            results_by_fmt[fmt] = (series, inf)

    return list(results_by_fmt.values())


def iter_products(session: Session):
    for page in range(1, MAX_PAGES + 1):
        resp = session.get(API, params={'limit': LIMIT, 'page': page})
        if resp is None or resp.status_code != 200:
            break
        try:
            products = resp.json().get('products', [])
        except ValueError as e:
            warnings.warn(f'{NAME}: bad JSON on page {page}: {e}', RuntimeWarning)
            break
        if not products:
            break
        yield from products
        if len(products) < LIMIT:
            break


def scrape_full(series: set[Series], info: set[Info]) -> tuple[set[Series], set[Info]]:
    fresh: set[Info] = set()
    by_key = {s.key: s for s in series}
    with Session() as session:
        for product in iter_products(session):
            try:
                parsed = parse_product(product)
            except Exception as e:
                warnings.warn(f'{NAME}: {product.get("handle")}: {e}', RuntimeWarning)
                continue
            for s, inf in parsed:
                if old := by_key.get(s.key):
                    if s.category and (s.category == 'live-action' or not old.category):
                        old.category = s.category
                else:
                    series.add(s)
                    by_key[s.key] = s
                fresh.add(inf)
    return series, fresh


def scrape(series: set[Series], info: set[Info]) -> tuple[set[Series], set[Info]]:
    return scrape_full(series, info)
