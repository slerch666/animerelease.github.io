"""Unit tests for HMV Japan BD/UHD scraper and Maaya Sakamoto tracker."""
import datetime

import jpmeta
import maaya
import pages
import source.hmv as hmv
from utils import Format, Release


SAMPLE_LISTING = '''
<ul class="resultList">
  <li class="list">
    <p class="itemCategory"><span class="greenItemWide">Blu-ray Disc</span></p>
    <h3 class="title">
      <a href="/artist_%E3%82%AC%E3%83%B3%E3%83%80%E3%83%A0_000000000548285/item_gundam-4k_17335809">機動戦士ガンダム 閃光のハサウェイ キルケーの魔女 (4K ULTRA HD Blu-ray)</a>
    </h3>
    <div>価格 (税込) ： ￥8,000</div>
    <div>発売日 ： 2027年01月27日</div>
  </li>
  <li class="list">
    <p class="itemCategory"><span class="greenItemWide">Blu-ray Disc</span></p>
    <h3 class="title">
      <a href="/artist_x_1/item_bundle_17335810">【＠Loppi・HMV限定セット】機動戦士ガンダム Blu-ray＋アクリルプレート</a>
    </h3>
    <div>価格 (税込) ： ￥15,000</div>
    <div>発売日 ： 2027年01月27日</div>
  </li>
</ul>
'''

SAMPLE_DETAIL = '''
<html>
<head>
  <title>機動戦士ガンダム : ガンダム | HMV&amp;BOOKS online - BCQA-0021</title>
  <script type="application/ld+json">
    {"@type": "Product", "productID": "BCQA0021", "brand": {"@type": "Brand", "name": "バンダイナムコフィルムワークス"}}
  </script>
</head>
<body><p>音声：日本語 / 字幕：日本語・英語字幕</p></body>
</html>
'''


class TestHmvScraper:
    def test_parse_listing_and_filter_bundle(self):
        cards = hmv.parse_listing_page(SAMPLE_LISTING)
        assert len(cards) == 2
        assert cards[0]['sku'] == '17335809'
        assert cards[0]['price'] == '8000'
        assert cards[0]['date'] == datetime.date(2027, 1, 27)

        hmv_row = jpmeta.HmvRow('17335809', cards[0]['link'], '8000', 'BCQA-0021', 'バンダイナムコフィルムワークス', 'eng')
        cdj = {'BCQA-0021': jpmeta.CdjapanRow('BCQA-0021', '1', 'Mobile Suit Gundam Hathaway [4K UHD]', 'eng', 'Free', '2026-12-11', '4934569369109')}
        built = hmv.build_record(cards[0], hmv_row, cdj)
        assert built is not None
        series, inf = built
        assert series.origin == 'JP'
        assert inf.format == '4K UHD'
        assert inf.region == 'JP'
        assert inf.catalog == 'BCQA-0021'
        assert inf.upc == '4934569369109'
        assert inf.publisher == 'バンダイナムコフィルムワークス'

        # Store-exclusive Loppi/HMV acrylic bundle is skipped
        assert hmv.build_record(cards[1], None, {}) is None

    def test_parse_item_detail_and_catalog_normalization(self):
        cat, label, subs = hmv.parse_item_detail(SAMPLE_DETAIL)
        assert cat == 'BCQA-0021'
        assert label == 'バンダイナムコフィルムワークス'
        assert subs == 'eng'
        assert hmv.normalize_catalog('ONXD2043') == 'ONXD-2043'
        assert hmv.normalize_catalog('VTXL-64') == 'VTXL-64'

    def test_pages_jp_extras_uses_hmv_price(self):
        rel = Release('gundam', 'https://www.hmv.co.jp/artist_x/item_gundam_17335809',
                      'バンダイナムコフィルムワークス', '機動戦士ガンダム', '',
                      Format.UHD, '4934569369109', 'BCQA-0021', 'JP', '',
                      datetime.date(2027, 1, 27))
        hmv_by_link = {rel.link: jpmeta.HmvRow('17335809', rel.link, '8000', 'BCQA-0021', 'バンダイ', 'eng')}
        extras = pages.jp_extras(rel, {}, {}, hmv_by_link)
        assert extras[:3] == [8000, 'JPY', 'eng']


class TestMaayaTracker:
    def test_normalize_media_format_and_rss(self):
        assert maaya.normalize_media_format('Blu-ray Disc', '坂本真綾30周年記念LIVE (Blu-ray)') == 'Blu-ray'
        assert maaya.normalize_media_format('CD', '『Fate/Grand Order』 主題歌ベストアルバム 余韻') == 'CD'
        assert maaya.normalize_media_format('DVD', '30周年記念LIVE (4DVD+書籍)') == 'DVD'
        assert maaya.normalize_media_format('アナログ', '少年アリス LP') == 'Vinyl'
        assert maaya.normalize_media_format('本', '坂本真綾エッセイ') == 'Book'

        rss = maaya.build_rss([
            {
                'sku': '17294928',
                'title': '坂本真綾30周年記念LIVE Route B',
                'format': 'Blu-ray',
                'date': '2026-12-09',
                'price': 7920,
                'catalog': 'VTXL-64',
                'hmvUrl': 'https://www.hmv.co.jp/artist_x/item_17294928',
                'cdjapanUrl': 'https://www.cdjapan.co.jp/product/VTXL-64',
                'firstSeen': '2026-12-11T20:00:00Z',
            }
        ], '2026-12-11T20:00:00Z')
        assert '<rss version="2.0"' in rss
        assert 'Maaya Sakamoto (坂本真綾) Releases' in rss
        assert 'VTXL-64' in rss
        assert 'maaya-hmv-17294928' in rss
