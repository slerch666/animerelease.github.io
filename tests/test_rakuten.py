"""Unit tests for Japanese release tracking (jpmeta, source/rakuten, merge, pages)."""
import datetime

import jpmeta
import pages
import parse
import source.rakuten as rakuten
from utils import EPOCH, Book, Format, Release, Series, Table, region_market


class TestJpMetaParsing:
    def test_disc_format(self):
        assert jpmeta.disc_format('【Blu-ray】葬送のフリーレン Vol.1') == 'Blu-ray'
        assert jpmeta.disc_format('君たちはどう生きるか 4K Ultra HD Blu-ray') == '4K UHD'
        assert jpmeta.disc_format('【4K UHD】AKIRA') == '4K UHD'
        assert jpmeta.disc_format('葬送のフリーレン Vol.1【DVD】') == 'DVD'
        assert jpmeta.disc_format('サウンドトラック CD') == ''

    def test_edition_ignores_rakuten_bonus_bracket(self):
        assert jpmeta.edition('【楽天ブックス限定特典】葬送のフリーレン Vol.1【Blu-ray】') == ''
        assert jpmeta.edition('葬送のフリーレン Vol.1 (初回生産限定版)【Blu-ray】') == 'LE'
        assert jpmeta.edition('AKIRA 4K UHD (スチールブック仕様)') == 'SteelBook'

    def test_display_title_and_series_title(self):
        raw = '【楽天ブックス限定特典】葬送のフリーレン Vol.3 (初回生産限定版) (アクリルスタンド付き)【Blu-ray】'
        assert jpmeta.display_title(raw) == '葬送のフリーレン Vol.3 (初回生産限定版)'
        assert jpmeta.series_title(raw) == '葬送のフリーレン'
        assert jpmeta.volume(raw) == '3'

    def test_volume_variants(self):
        assert jpmeta.volume('ダンダダン 第2巻【Blu-ray】') == '2'
        assert jpmeta.volume('機動戦士ガンダム 上巻【Blu-ray】') == '1'
        assert jpmeta.volume('機動戦士ガンダム 下巻【Blu-ray】') == '3'
        assert jpmeta.volume('劇場版 鬼滅の刃【4K Ultra HD】') == ''

    def test_sales_date_variants(self):
        assert jpmeta.sales_date('2026年10月24日') == datetime.date(2026, 10, 24)
        assert jpmeta.sales_date('2026年10月24日頃') == datetime.date(2026, 10, 24)
        assert jpmeta.sales_date('2026年10月上旬') == datetime.date(2026, 10, 10)
        assert jpmeta.sales_date('2026年10月中旬') == datetime.date(2026, 10, 20)
        assert jpmeta.sales_date('2026年10月下旬') == datetime.date(2026, 10, 31)
        assert jpmeta.sales_date('2026年11月') == datetime.date(2026, 11, 30)
        assert jpmeta.sales_date('未定') is None

    def test_eng_subs_hint_and_catalog(self):
        assert jpmeta.eng_subs_hint('音声：日本語／字幕：日本語・英語字幕') is True
        assert jpmeta.eng_subs_hint('English subtitles included') is True
        assert jpmeta.eng_subs_hint('音声：日本語リニアPCM') is False
        assert jpmeta.catalog_from('ANZX-17121', '') == 'ANZX-17121'
        assert jpmeta.catalog_from('', '品番：BCXA-1920 収録時間120分') == 'BCXA-1920'

    def test_parse_cdjapan_html(self):
        sample = '''
        <h1><span itemprop="name">Shangri-la Frontier Vol.1 [Limited Release]</span></h1>
        <table class="prod-spec">
          <tr><th>Region</th><td>free</td></tr>
          <tr><th>Subtitles</th><td>English, Japanese</td></tr>
        </table>
        '''
        title, subs, reg = jpmeta.parse_cdjapan(sample)
        assert title == 'Shangri-la Frontier Vol.1 [Limited Release]'
        assert subs == 'eng'
        assert reg == 'Free'
        assert jpmeta.english_series(title) == 'Shangri-la Frontier'

        no_subs = '<h1><span itemprop="name">Frieren Vol.1</span></h1><tr><th>Subtitles</th><td>None</td></tr>'
        _, subs2, _ = jpmeta.parse_cdjapan(no_subs)
        assert subs2 == 'none'


class TestRakutenSource:
    def test_parse_item_bluray_and_skips_dvd(self):
        bd = {
            'title': '【Blu-ray】葬送のフリーレン Vol.1 (初回生産限定版)',
            'jan': '4988104138019',
            'itemUrl': 'https://books.rakuten.co.jp/rb/17654321/?rafcid=foo',
            'salesDate': '2026年10月21日',
            'makerCode': 'TBR-34001D',
            'label': '東宝',
            'itemPrice': 13200,
            'itemCaption': '英語字幕収録',
        }
        parsed = rakuten.parse_item(bd)
        assert parsed is not None
        series, inf, meta = parsed
        assert series.origin == 'JP'
        assert series.title == '葬送のフリーレン'
        assert series.key == '葬送のフリーレン'
        assert inf.format == 'Blu-ray'
        assert inf.region == 'JP'
        assert inf.edition == 'LE'
        assert inf.upc == '4988104138019'
        assert inf.catalog == 'TBR-34001D'
        assert inf.date == datetime.date(2026, 10, 21)
        assert inf.link == 'https://books.rakuten.co.jp/rb/17654321/'
        assert meta.price == '13200'
        assert meta.subs_hint == 'eng'

        dvd = {**bd, 'title': '【DVD】葬送のフリーレン Vol.1'}
        assert rakuten.parse_item(dvd) is None

    def test_parse_item_movie_and_live_action(self):
        movie = {
            'title': '劇場版 機動戦士ガンダムSEED FREEDOM【4K Ultra HD Blu-ray】',
            'jan': '4934569369109',
            'itemUrl': 'https://books.rakuten.co.jp/rb/17700001/',
            'salesDate': '2026年12月25日',
            'makerCode': 'BCQA-0021',
            'label': 'バンダイナムコフィルムワークス',
            'itemPrice': 11000,
            'itemCaption': '',
        }
        series, inf, _ = rakuten.parse_item(movie)
        assert series.category == 'movie'
        assert inf.format == '4K UHD'

        stage = {**movie, 'title': '舞台 鬼滅の刃【Blu-ray】'}
        series2, _, _ = rakuten.parse_item(stage)
        assert series2.category == 'live-action'

    def test_pick_anilist_matches_native_or_synonym(self):
        media = [
            {'id': 154587, 'title': {'english': "Frieren: Beyond Journey's End", 'romaji': 'Sousou no Frieren', 'native': '葬送のフリーレン'}, 'synonyms': []},
        ]
        hit = rakuten.pick_anilist('葬送のフリーレン', media)
        assert hit is not None and hit['id'] == 154587
        assert rakuten.pick_anilist('別のアニメ', media) is None


class TestRegionMarketAndPagesExtras:
    def test_jp_does_not_merge_with_na(self):
        assert region_market('JP') == 'JP'
        assert region_market('A') == 'NA'
        assert region_market('FREE') == 'FREE'

        books = Table.__new__(Table)
        set.__init__(books)
        d = datetime.date(2026, 10, 21)
        na = Book('akira', 'https://store.gkids.com/products/akira', 'GKIDS',
                  'AKIRA', '', '4K UHD', '826663222222', '', 'A', '', d)
        jp = Book('akira', 'https://books.rakuten.co.jp/rb/12345/', 'バンダイ',
                  'AKIRA', '', '4K UHD', '4934569368003', 'BCQA-0010', 'JP', '', d)
        books.add(na)
        books.add(jp)
        parse.merge_editions(books)
        assert len(books) == 2

    def test_jp_extras_and_english_series_name(self):
        rel_jp = Release('frieren', 'https://books.rakuten.co.jp/rb/1/', '東宝',
                         '葬送のフリーレン Vol.1', '1', Format.BLU_RAY,
                         '4988104138019', 'TBR-34001D', 'JP', 'LE',
                         datetime.date(2026, 10, 21))
        rel_us = Release('frieren', 'https://store.gkids.com/products/frieren', 'GKIDS',
                         'Frieren', '1', Format.BLU_RAY,
                         '826663111111', '', 'A', '',
                         datetime.date(2026, 10, 21))
        rak = {'4988104138019': jpmeta.RakutenRow('4988104138019', rel_jp.link, '13200', '', 'TBR-34001D')}
        cdj = {'TBR-34001D': jpmeta.CdjapanRow('TBR-34001D', '1', 'Frieren Vol.1 [Limited Release]', 'eng', 'Free', '2026-12-05')}
        ani = {'frieren': jpmeta.AnilistRow('frieren', '葬送のフリーレン', "Frieren: Beyond Journey's End", 'Sousou no Frieren', '154587', '2026-12-05')}

        assert pages.jp_extras(rel_us, rak, cdj) == []
        assert pages.jp_extras(rel_jp, rak, cdj) == [
            13200,
            'JPY',
            'eng',
            'Frieren Vol.1 [Limited Release]',
            'Free',
            'https://www.cdjapan.co.jp/product/TBR-34001D',
            '',
        ]
        assert pages.english_series_name('frieren', ani, cdj, [rel_jp]) == "Frieren: Beyond Journey's End"
        # Fallback to CDJapan series name when AniList has no English title
        assert pages.english_series_name('frieren', {}, cdj, [rel_jp]) == 'Frieren'
