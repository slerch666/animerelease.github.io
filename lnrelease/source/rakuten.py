"""Rakuten Books (楽天ブックス) — Japanese anime Blu-ray / 4K UHD via the official API.

Uses the Rakuten Web Service "Books DVD/Blu-ray Search" API on the post-Feb-2026
domain (openapi.rakuten.co.jp), which needs THREE things:
  - RAKUTEN_APP_ID      (UUID application ID)        -> query `applicationId`
  - RAKUTEN_ACCESS_KEY  (pk_... access key)          -> query `accessKey`
  - a Referer/Origin header matching a site registered as an "allowed website"
    on the Rakuten app (RAKUTEN_REFERER, default https://slerch666.github.io/).
With no credentials the source logs a warning and returns no rows (the scrape
wipe-guard then keeps any prior rows).

Coverage: the anime sub-genre of Rakuten Books' DVD/Blu-ray genre (discovered
at runtime via BooksGenre/Search, or pinned with RAKUTEN_GENRE_IDS), sorted by
release date newest-first and paged back to RAKUTEN_START (default 2026-10-01).
Only Blu-ray and 4K UHD discs are kept; DVD-only listings are skipped. Rows
older than the fetched window are carried forward from the previous run so the
history never falls off the 100-page API cap.

Display language: titles stay Japanese. The English series name comes from
AniList (cached in anilist.csv); CDJapan product pages (by catalog number,
time-budgeted per run, cached in cdjapan.csv) add the English product title,
English-subtitle status and disc playback region "where necessary" — i.e. only
for discs the Rakuten caption doesn't already mark as having English subs.
"""
from __future__ import annotations

import datetime
import os
import time
import warnings

import requests

import jpmeta
from session import HEADERS, Session, limiter, robots_allowed
from utils import EPOCH, Info, Series

NAME = 'Rakuten Books'

API = 'https://openapi.rakuten.co.jp/services/api'
DVD_SEARCH = f'{API}/BooksDVD/Search/20170404'
GENRE_SEARCH = f'{API}/BooksGenre/Search/20121128'
DVD_ROOT_GENRE = '003'
ANILIST = 'https://graphql.anilist.co'

HITS = 30          # API max per page
MAX_PAGES = 100    # API max page number

APP_ID = os.getenv('RAKUTEN_APP_ID', '')
ACCESS_KEY = os.getenv('RAKUTEN_ACCESS_KEY', '')
REFERER = os.getenv('RAKUTEN_REFERER', 'https://slerch666.github.io/')
GENRE_IDS = [g for g in os.getenv('RAKUTEN_GENRE_IDS', '').replace(',', ' ').split() if g]
START = datetime.date.fromisoformat(os.getenv('RAKUTEN_START', '2026-10-01'))
# per-run time budgets for the slow enrichment lookups (results are cached)
CDJAPAN_SECONDS = int(os.getenv('CDJAPAN_SECONDS', '900'))
ANILIST_SECONDS = int(os.getenv('ANILIST_SECONDS', '600'))
CDJAPAN_RETRY_DAYS = 14

ANILIST_QUERY = '''query ($s: String) {
  Page(perPage: 5) { media(search: $s, type: ANIME) {
    id title { english romaji native } synonyms } }
}'''


# ------------------------------------------------------------------ API access

def _api_get(session: Session, url: str, params: dict) -> dict | None:
    """GET a Rakuten endpoint. Bypasses Session.get so credentials in the query
    string never end up in warning text / public Actions logs."""
    query = {'applicationId': APP_ID, 'accessKey': ACCESS_KEY,
             'format': 'json', 'formatVersion': 2, **params}
    headers = {'Referer': REFERER, 'Origin': REFERER.rstrip('/'), **HEADERS}
    for attempt in range(4):
        try:
            with limiter('openapi.rakuten.co.jp'):
                resp = requests.get(url, params=query, headers=headers, timeout=30)
        except requests.RequestException as e:
            warnings.warn(f'{NAME}: request failed ({type(e).__name__})', RuntimeWarning)
            return None
        if resp.status_code == 429:
            time.sleep(5 * (attempt + 1))
            continue
        if resp.status_code != 200:
            try:
                err = resp.json()
            except ValueError:
                err = resp.text[:200]
            warnings.warn(f'{NAME}: HTTP {resp.status_code} from {url.rsplit("/api/", 1)[-1]}: {err}',
                          RuntimeWarning)
            return None
        try:
            return resp.json()
        except ValueError:
            warnings.warn(f'{NAME}: bad JSON', RuntimeWarning)
            return None
    warnings.warn(f'{NAME}: rate limited (429) repeatedly', RuntimeWarning)
    return None


def _items(payload: dict) -> list[dict]:
    items = payload.get('Items') or payload.get('items') or []
    # formatVersion=1 wraps each item as {"Item": {...}}
    return [i.get('Item', i) if isinstance(i, dict) else {} for i in items]


def anime_genres(session: Session) -> list[str]:
    """Rakuten Books genre IDs under DVD/Blu-ray whose name mentions アニメ."""
    if GENRE_IDS:
        return GENRE_IDS
    payload = _api_get(session, GENRE_SEARCH, {'booksGenreId': DVD_ROOT_GENRE})
    if not payload:
        return []
    found = []
    for child in payload.get('children') or []:
        c = child.get('child', child) if isinstance(child, dict) else {}
        if 'アニメ' in (c.get('booksGenreName') or ''):
            found.append(str(c.get('booksGenreId')))
    if not found:
        warnings.warn(f'{NAME}: no アニメ genre under {DVD_ROOT_GENRE}; set RAKUTEN_GENRE_IDS',
                      RuntimeWarning)
    else:
        print(f'{NAME}: anime genres {found}', flush=True)
    return found


def iter_items(session: Session, genre: str):
    """Newest-release-first pages until a whole page predates START."""
    for page in range(1, MAX_PAGES + 1):
        payload = _api_get(session, DVD_SEARCH, {
            'booksGenreId': genre, 'sort': '-releaseDate',
            'hits': HITS, 'page': page})
        if not payload:
            return
        items = _items(payload)
        if not items:
            return
        yield from items
        dates = [jpmeta.sales_date(i.get('salesDate', '')) for i in items]
        dated = [d for d in dates if d]
        if dated and max(dated) < START:
            return
        if page >= int(payload.get('pageCount') or MAX_PAGES):
            return


# ------------------------------------------------------------------ parsing

def parse_item(item: dict) -> tuple[Series, Info, jpmeta.RakutenRow] | None:
    raw = item.get('title') or ''
    fmt = jpmeta.disc_format(raw)
    if fmt not in ('Blu-ray', '4K UHD'):
        return None
    jan = ''.join(ch for ch in (item.get('jan') or '') if ch.isdigit())
    link = (item.get('itemUrl') or '').split('?')[0]
    if not link:
        return None
    date = jpmeta.sales_date(item.get('salesDate') or '')
    title = jpmeta.display_title(raw)
    base = jpmeta.series_title(raw) or title
    if not title:
        return None
    caption = item.get('itemCaption') or ''
    catalog = jpmeta.catalog_from(item.get('makerCode') or '', caption)
    label = (item.get('label') or '').strip() or NAME

    series = Series(None, base)
    series.origin = 'JP'
    if jpmeta.is_live_action(raw):
        series.category = 'live-action'
    elif '劇場版' in raw or '映画' in raw:
        series.category = 'movie'
    inf = Info(series.key, link, NAME, label, title, 0, fmt,
               jan if len(jan) in (12, 13) else '', catalog, 'JP',
               jpmeta.edition(raw), date or EPOCH)
    price = item.get('itemPrice')
    meta = jpmeta.RakutenRow(inf.upc or link, link,
                             str(int(price)) if isinstance(price, (int, float)) and price else '',
                             'eng' if jpmeta.eng_subs_hint(caption) else '', catalog)
    return series, inf, meta


def _prefer(a: tuple, b: tuple) -> tuple:
    """Rakuten lists bonus-goods variants (【楽天ブックス限定特典】…) under the
    same JAN as the plain disc; keep the plain listing."""
    ta, tb = a[1].link, b[1].link
    ba = jpmeta.BONUS.search(a[3])
    bb = jpmeta.BONUS.search(b[3])
    if bool(ba) != bool(bb):
        return b if ba else a
    return a if ta <= tb else b


# ------------------------------------------------------------------ enrichment

def enrich_cdjapan(session: Session, infos: list[Info], meta: dict[str, jpmeta.RakutenRow]) -> None:
    cache = jpmeta.load_cdjapan()
    today = datetime.date.today()

    def due(inf: Info) -> bool:
        row = cache.get(inf.catalog)
        if not row:
            return True
        if row.found == '1' and row.title_en:
            return False
        try:
            return (today - datetime.date.fromisoformat(row.checked)).days >= CDJAPAN_RETRY_DAYS
        except ValueError:
            return True

    def priority(inf: Info) -> tuple:
        # "where necessary": discs the Rakuten caption already marks as
        # English-subbed go last; otherwise nearest street date first
        m = meta.get(inf.upc or inf.link)
        near = abs((inf.date - today).days) if inf.date != EPOCH else 10**6
        return (bool(m and m.subs_hint), near, inf.catalog)

    todo = sorted((i for i in infos if i.catalog and due(i)), key=priority)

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
        else:
            row.found = '0'
        cache[inf.catalog] = row
    jpmeta.save_cdjapan(cache)
    print(f'{NAME}: CDJapan {fetched} fetched, {len(cache)} cached', flush=True)


def _anilist_search(query: str) -> list[dict]:
    for attempt in range(3):
        try:
            with limiter('graphql.anilist.co'):
                resp = requests.post(ANILIST, json={'query': ANILIST_QUERY, 'variables': {'s': query}},
                                     headers={**HEADERS, 'Accept': 'application/json'}, timeout=30)
        except requests.RequestException:
            return []
        if resp.status_code == 429:
            time.sleep(int(resp.headers.get('Retry-After', '30')) + 1)
            continue
        if resp.status_code != 200:
            return []
        try:
            return resp.json()['data']['Page']['media'] or []
        except (ValueError, KeyError, TypeError):
            return []
    return []


def pick_anilist(query: str, media: list[dict]) -> dict | None:
    for m in media:
        t = m.get('title') or {}
        names = [t.get('native') or ''] + list(m.get('synonyms') or [])
        if any(jpmeta.same_series(query, n) for n in names if n):
            return m
    return None


def enrich_anilist(series: list[Series]) -> None:
    cache = jpmeta.load_anilist()
    deadline = time.monotonic() + ANILIST_SECONDS
    looked = 0
    for s in series:
        if s.key in cache or time.monotonic() > deadline:
            continue
        queries = [s.title]
        stripped = jpmeta.nfkc(s.title).replace('劇場版', '').strip(' 「」')
        if stripped and stripped != s.title:
            queries.append(stripped)
        row = jpmeta.AnilistRow(s.key, s.title, checked=datetime.date.today().isoformat())
        for q in queries:
            looked += 1
            if hit := pick_anilist(q, _anilist_search(q)):
                t = hit.get('title') or {}
                row.english = t.get('english') or ''
                row.romaji = t.get('romaji') or ''
                row.anilist_id = str(hit.get('id') or '')
                break
        cache[s.key] = row
    jpmeta.save_anilist(cache)
    print(f'{NAME}: AniList {looked} queries, {len(cache)} cached', flush=True)


# ------------------------------------------------------------------ entry point

def scrape_full(series: set[Series], info: set[Info]) -> tuple[set[Series], set[Info]]:
    if not (APP_ID and ACCESS_KEY):
        warnings.warn(f'{NAME}: RAKUTEN_APP_ID / RAKUTEN_ACCESS_KEY not set; skipping',
                      RuntimeWarning)
        return series, set(info)

    best: dict[str, tuple[Series, Info, jpmeta.RakutenRow, str]] = {}
    with Session() as session:
        for genre in anime_genres(session):
            for item in iter_items(session, genre):
                try:
                    parsed = parse_item(item)
                except Exception as e:  # one odd listing must not sink the run
                    warnings.warn(f'{NAME}: {item.get("itemUrl")}: {e}', RuntimeWarning)
                    continue
                if not parsed:
                    continue
                s, inf, meta = parsed
                key = inf.upc or inf.link
                cand = (s, inf, meta, item.get('title') or '')
                best[key] = _prefer(best[key], cand) if key in best else cand

        fresh: set[Info] = set()
        by_key = {s.key: s for s in series}
        meta_rows: dict[str, jpmeta.RakutenRow] = {}
        for s, inf, meta, _ in best.values():
            if inf.date != EPOCH and inf.date < START:
                continue
            if old := by_key.get(s.key):
                old.origin = old.origin or 'JP'
                if s.category == 'live-action':
                    old.category = s.category
            else:
                series.add(s)
                by_key[s.key] = s
            fresh.add(inf)
            meta_rows[meta.jan] = meta

        # carry forward prior rows older than this run's oldest fetched date
        if fresh:
            oldest = min((i.date for i in fresh if i.date != EPOCH), default=START)
            keys = {i.upc or i.link for i in fresh}
            prior_meta = jpmeta.load_rakuten()
            for inf in info:
                if inf.date != EPOCH and START <= inf.date < oldest and (inf.upc or inf.link) not in keys:
                    fresh.add(inf)
                    if m := prior_meta.get(inf.upc or inf.link):
                        meta_rows.setdefault(m.jan, m)
            jpmeta.save_rakuten(meta_rows)

            jp_series = [by_key[k] for k in sorted({i.serieskey for i in fresh}) if k in by_key]
            enrich_anilist(jp_series)
            enrich_cdjapan(session, sorted(fresh), meta_rows)

    return series, fresh


def scrape(series: set[Series], info: set[Info]) -> tuple[set[Series], set[Info]]:
    return scrape_full(series, info)

