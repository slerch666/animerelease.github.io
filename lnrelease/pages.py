import datetime
import json
from bisect import bisect_right
from operator import attrgetter
from pathlib import Path

import jpmeta
import translate
from scrape import SERIES
from utils import Format, Series, Table
from write import get_current, get_releases, write_page

HTML = Path('html.md')
YEAR = Path('year')
DATA = Path('data.json')


def jp_extras(x, rakuten: dict, cdjapan: dict, hmv_by_link: dict | None = None,
              mt: dict | None = None) -> list:
    """[11 price, 12 currency, 13 subs, 14 title_en, 15 disc_region, 16 alt_link,
    17 title_mt (machine translation, only when no official title_en)]
    for a Japanese release, or [] for everything else.

    subs: 'eng' (English subtitles) / 'none' (no English subs) / '' (unknown).
    alt_link: the CDJapan product page (ships internationally) when verified."""
    if x.region != 'JP':
        return []
    r = rakuten.get(x.upc) or rakuten.get(x.link)
    h = (hmv_by_link or {}).get(x.link)
    c = cdjapan.get(x.catalog) if x.catalog else None
    raw_price = (r.price if r and r.price.isdigit() else '') or (h.price if h and h.price.isdigit() else '')
    price = int(raw_price) if raw_price else None
    subs = (c.subs if c and c.subs else '') or (r.subs_hint if r else '') or (h.subs_hint if h else '')
    found = bool(c and c.found == '1')
    return [price, 'JPY' if price else '', subs,
            c.title_en if found else '', c.disc_region if found else '',
            jpmeta.CDJAPAN_PRODUCT.format(x.catalog) if found else '',
            '' if (found and c.title_en) else translate.english(mt or {}, x.name)]


def english_series_name(key: str, anilist: dict, cdjapan: dict, releases) -> str:
    """AniList English title, else a CDJapan-derived series name, else romaji."""
    a = anilist.get(key)
    if a and a.english:
        return a.english
    for x in releases:
        if x.serieskey == key and x.catalog and (c := cdjapan.get(x.catalog)) and c.title_en:
            return jpmeta.english_series(c.title_en)
    return a.romaji if a else ''


def main() -> None:
    releases = get_releases()
    current = get_current(releases)

    title = 'Anime Releases'
    scope = 'anime on Blu-ray, DVD & 4K UHD'
    # every release here is a physical disc, so there is no per-format page
    # split; html.md is the full non-JS calendar (the noscript target)
    write_page(current,
               HTML, f'# {title}',
               description=f'Full release calendar for {scope} — '
                           'every upcoming disc with date, title, '
                           'distributor, format and region, updated daily.')

    YEAR.mkdir(exist_ok=True)
    start = 0
    while start < len(releases):
        year = releases[start].date.year
        end_date = datetime.datetime(year, 12, 31).date()
        end = bisect_right(releases, end_date, key=attrgetter('date'), lo=start)
        write_page(releases[start:end], YEAR/f'{year}.md', f'# {year} {title}',
                   description=f'{year} release calendar for {scope} — '
                               f'every disc released in {year} with '
                               'date, title, distributor and format.')
        start = end

    releases.sort(key=lambda x: x.serieskey)
    table = {x.key: x for x in Table(SERIES, Series)}
    series = {x: i for i, x in enumerate(sorted({x.serieskey for x in releases}))}
    publishers = {x: i for i, x in enumerate(sorted({x.publisher for x in releases}))}
    formats = {x: i for i, x in enumerate(Format)}
    # data rows keep indices 0-7 (series, link, publisher, name, volume, format,
    # code, date) stable for the existing table script; the disc fields
    # (catalog, region, edition) are appended at 8-10. The code slot carries the
    # UPC when known, else the distributor catalog number.
    # Japanese releases append 11-16 (see jp_extras); series rows append the
    # English series name at index 4 when one is known.
    rakuten = jpmeta.load_rakuten()
    hmv_by_link = {row.link: row for row in jpmeta.load_hmv().values() if row.link}
    cdjapan = jpmeta.load_cdjapan()
    anilist = jpmeta.load_anilist()
    mt = translate.fill(x.name for x in releases
                        if x.region == 'JP' and not (
                            x.catalog and (c := cdjapan.get(x.catalog)) and c.found == '1' and c.title_en))

    def series_row(key: str) -> list:
        s = table[key]
        row = [key, s.title, s.origin or 'JP', s.category or 'TV']
        if english := english_series_name(key, anilist, cdjapan, releases):
            row.append(english)
        return row

    def data_row(x) -> list:
        row = [series[x.serieskey],
               x.link,
               publishers[x.publisher],
               x.name,
               x.volume,
               formats[x.format],
               x.upc or x.catalog,
               str(x.date),
               x.catalog,
               x.region,
               x.edition,
               ]
        if extras := jp_extras(x, rakuten, cdjapan, hmv_by_link, mt):
            row.extend(extras)
        return row

    jsn = {'series': [series_row(key) for key in series],
           'publishers': list(publishers),
           'data': [data_row(x) for x in releases]}
    with open(DATA, 'w') as file:
        json.dump(jsn, file, separators=(',', ':'))


if __name__ == '__main__':
    main()
