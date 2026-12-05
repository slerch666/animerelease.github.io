"""GKIDS Store Shopify parsing (source/gkids.py).

Fixtures mirror the live store.gkids.com products.json feed:
  - Physical discs (4K UHD / Blu-ray / DVD) vs excluded merch/vinyl/books
  - Variant SKU carries 12-digit UPC / 13-digit EAN (or None / catalog string)
  - Multi-variant discs (e.g. Blu-ray + DVD) emit one Info row per format
  - Release date and Region parsed from body_html (including MM/DD/YY and ship lines)
  - Live-action / stage / documentary releases tagged `category='live-action'`
"""
import datetime

import source.gkids as g
from utils import EPOCH

BODY = ('<p>Synopsis about an animated world.</p>'
        '<div class="gkids_product-specs">'
        '<div><b>Run-time: </b>108 min</div>'
        '<div><b>Release Date: </b>February 23, 2027</div>'
        '<div><b>Region: </b>A/1</div>'
        '</div>')


def product(**over):
    p = {
        'handle': 'the-imaginary-4k-uhd-blu-ray',
        'title': 'The Imaginary [4K UHD + Blu-ray]',
        'vendor': 'GKIDS Films',
        'product_type': 'Blu-ray',
        'body_html': BODY,
        'tags': ['Genre_Anime', 'Product Type_Blu-ray/DVD'],
        'variants': [{'title': 'Default Title', 'sku': '826663269999'}],
    }
    p.update(over)
    return p


def parse(**over):
    rows = g.parse_product(product(**over))
    assert rows
    return rows


class TestCoreFields:
    def test_12_digit_upc_from_sku(self):
        [(s, inf)] = parse()
        assert inf.upc == '826663269999'
        assert inf.catalog == ''
        assert inf.source == g.NAME
        assert inf.publisher == 'GKIDS'
        assert s.key == 'theimaginary'

    def test_13_digit_ean_from_sku(self):
        [(_, inf)] = parse(
            vendor='Anime Limited',
            title='Her Blue Sky - Limited Edition - [4KUHD + Blu-ray + DVD]',
            variants=[{'title': 'Default Title', 'sku': '5037899094396'}],
        )
        assert inf.upc == '5037899094396'
        assert inf.catalog == ''
        assert inf.publisher == 'Anime Limited'
        assert inf.format == '4K UHD'
        assert inf.edition == 'LE'

    def test_non_numeric_sku_falls_back_to_catalog(self):
        [(_, inf)] = parse(variants=[{'title': 'Default Title', 'sku': 'GK-IMAG-01'}])
        assert inf.upc == ''
        assert inf.catalog == 'GK-IMAG-01'

    def test_none_sku_handled_cleanly(self):
        [(_, inf)] = parse(variants=[{'title': 'Default Title', 'sku': None}])
        assert inf.upc == ''
        assert inf.catalog == ''

    def test_vendor_normalization(self):
        [(_, a)] = parse(vendor='GKIDS Films')
        [(_, b)] = parse(vendor='GKIDS')
        [(_, c)] = parse(vendor='Anime Limited')
        assert a.publisher == 'GKIDS'
        assert b.publisher == 'GKIDS'
        assert c.publisher == 'Anime Limited'

    def test_title_cleaning_preserves_collectors_edition(self):
        [(_, inf)] = parse(title="CITY the Animation [Blu-ray Collector's Edition]")
        assert inf.title == "CITY the Animation Collector's Edition"
        assert inf.edition == 'LE'

    def test_title_cleaning_drops_preorder_and_leading_4k(self):
        [(_, a)] = parse(title='cocoon - One Summer of Girlhood [Blu-ray] (Pre-order)')
        [(_, b)] = parse(title='4K UHD Weathering With You')
        assert a.title == 'cocoon - One Summer of Girlhood'
        assert b.title == 'Weathering With You'


class TestFormatAndVariants:
    def test_4k_uhd_beats_bluray_and_dvd(self):
        [(_, inf)] = parse()
        assert inf.format == '4K UHD'

    def test_title_beats_wrong_product_type(self):
        # Live catalog quirk: Only Yesterday [Blu-ray + DVD] has product_type='DVD'
        [(_, inf)] = parse(
            title='Only Yesterday [Blu-ray + DVD]',
            product_type='DVD',
            tags=['Product Type_Blu-ray/DVD'],
            variants=[{'title': 'Blu-ray/DVD Combo', 'sku': '826663225297'}],
        )
        assert inf.format == 'Blu-ray'

    def test_title_beats_stray_4k_tag(self):
        # Live catalog quirk: Boy and the Heron Steelbook [Blu-ray + DVD] carries Product Type_4K UHD tag
        [(_, inf)] = parse(
            title='The Boy and the Heron Limited Edition Steelbook [Blu-ray + DVD]',
            product_type='Steelbook',
            tags=['Product Type_4K UHD', 'Product Type_Steelbook'],
            variants=[{'title': 'Steelbook', 'sku': '826663246599'}],
        )
        assert inf.format == 'Blu-ray'
        assert inf.edition == 'SteelBook'

    def test_empty_product_type_resolves_from_title(self):
        [(_, inf)] = parse(title='White Snake [Blu-ray + DVD]', product_type='')
        assert inf.format == 'Blu-ray'

    def test_multi_variant_lupin_emits_two_formats_and_upcs(self):
        rows = parse(
            title='Lupin III: The First [Blu-ray + DVD]',
            product_type='Blu-ray',
            variants=[
                {'title': 'Blu-ray/DVD Combo', 'sku': '826663213782'},
                {'title': 'DVD', 'sku': '826663213775'},
            ],
        )
        by_fmt = {inf.format: inf for _, inf in rows}
        assert set(by_fmt) == {'Blu-ray', 'DVD'}
        assert by_fmt['Blu-ray'].upc == '826663213782'
        assert by_fmt['DVD'].upc == '826663213775'


class TestEdition:
    def test_steelbook_and_le(self):
        [(_, sb)] = parse(title='Promare Limited Edition Steelbook [Blu-ray + DVD]', product_type='Steelbook')
        [(_, le)] = parse(title="DAN DA DAN Season 2 Collector's Edition [Blu-ray]", product_type="Collector's Edition")
        assert sb.edition == 'SteelBook'
        assert le.edition == 'LE'

    def test_stray_steelbook_tag_ignored(self):
        # Grave of the Fireflies standard edition has a stray Product Type_Steelbook tag
        [(_, inf)] = parse(
            title='Grave of the Fireflies [Blu-ray + DVD]',
            product_type='Blu-ray',
            tags=['Product Type_Blu-ray/DVD', 'Product Type_Steelbook'],
        )
        assert inf.edition == ''

    def test_stray_collectors_product_type_ignored_on_standard_edition(self):
        # EVANGELION:3.0+1.11 standard Blu-ray has product_type="Collector's Edition"
        [(_, inf)] = parse(
            title='EVANGELION:3.0+1.11 THRICE UPON A TIME [Blu-ray]',
            product_type="Collector's Edition",
        )
        assert inf.edition == ''


class TestDatesAndRegions:
    def test_prose_mdy_date_and_region_a1(self):
        [(_, inf)] = parse()
        assert inf.date == datetime.date(2027, 2, 23)
        assert inf.region == 'A'

    def test_date_without_colon_and_ordinal(self):
        [(_, inf)] = parse(body_html='<p>Release Date July 2nd, 2024 ©khara</p>')
        assert inf.date == datetime.date(2024, 7, 2)

    def test_us_numeric_date_mm_dd_yy(self):
        [(_, inf1)] = parse(body_html='<p>Release Date: 12/15/26</p><p>Region: Region A</p>')
        [(_, inf2)] = parse(body_html='<p>Release Date: 2/1/27</p><p>Region: Region A+B (BD)</p>')
        assert inf1.date == datetime.date(2026, 12, 15)
        assert inf1.region == 'A'
        assert inf2.date == datetime.date(2027, 2, 1)
        assert inf2.region == 'A/B'

    def test_expected_to_ship_preorder_date(self):
        [(_, inf)] = parse(body_html='<p>Please note this item is a pre-order and is expected to ship December 15, 2026.</p>')
        assert inf.date == datetime.date(2026, 12, 15)

    def test_year_only_release_date_falls_back_to_epoch(self):
        [(_, inf)] = parse(body_html='<p>Release Date 2012 Audio Spanish Region A/1</p>')
        assert inf.date == EPOCH
        assert inf.region == 'A'

    def test_region_free_and_default_a(self):
        [(_, free)] = parse(body_html='<p>Region: Region Free</p>')
        [(_, default)] = parse(body_html='<p>No specs listed.</p>')
        assert free.region == 'FREE'
        assert default.region == 'A'


class TestFilteringAndLiveAction:
    def test_merch_vinyl_book_excluded(self):
        assert g.parse_product(product(title='Spirited Away: Soundtrack [2LP]', product_type='Merch', tags=['Merch_Soundtrack'])) == []
        assert g.parse_product(product(title='The Art of Ghibli', product_type='Book', tags=['Book'])) == []
        assert g.parse_product(product(title='Totoro Hoodie', product_type='Apparel', tags=[])) == []
        assert g.parse_product(product(title='No Format Item', product_type='Merch', tags=['Merch_Soundtrack'])) == []

    def test_live_action_tag_documentary_and_stage(self):
        [(s1, _)] = parse(title='LOVE & POP [Blu-ray]', tags=['Genre_Live Action', 'Genre_Drama'])
        [(s2, _)] = parse(title='Never-Ending Man: Hayao Miyazaki [Blu-ray + DVD]', tags=['Genre_Documentary'])
        [(s3, _)] = parse(title='SPIRITED AWAY: Live on Stage [Blu-ray]', tags=['Animation Studio_Studio Ghibli'])
        [(s4, _)] = parse(title="Linda Linda Linda Collector's Edition [4K UHD + Blu-ray]", tags=['Genre_Comedy'])
        assert s1.category == 'live-action'
        assert s2.category == 'live-action'
        assert s3.category == 'live-action'
        assert s4.category == 'live-action'

    def test_bonus_feature_documentary_in_body_does_not_tag_live_action(self):
        [(s, _)] = parse(
            title='Princess Mononoke [Blu-ray + DVD]',
            body_html='<p>Bonus Features: Behind-the-scenes documentary on live-action reference.</p>',
            tags=['Genre_Anime', 'Product Type_Blu-ray/DVD'],
        )
        assert s.category == ''
