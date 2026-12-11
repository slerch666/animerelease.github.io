import translate


class FakeResp:
    status_code = 200

    def __init__(self, d):
        self.d = d

    def json(self):
        return self.d


class FakeSession:
    def __init__(self, out):
        self.out = out

    def get(self, url, **kw):
        return FakeResp(self.out)


def test_translate_one_ok():
    s = FakeSession({'responseStatus': 200, 'quotaFinished': False,
                     'responseData': {'translatedText': 'Frieren Vol. 1'}})
    assert translate.translate_one(s, '葬送のフリーレン Vol.1') == 'Frieren Vol. 1'


def test_translate_one_quota_and_garbage():
    s = FakeSession({'responseStatus': 200, 'quotaFinished': True, 'responseData': {}})
    assert translate.translate_one(s, 'あ') is None
    s = FakeSession({'responseStatus': 200, 'responseData': {'translatedText': 'あい'}})
    assert translate.translate_one(s, 'あ') == ''


def test_english_lookup():
    rows = {'あ': translate.TranslationRow('あ', 'A', 'x')}
    assert translate.english(rows, 'あ') == 'A'
    assert translate.english(rows, 'い') == ''
