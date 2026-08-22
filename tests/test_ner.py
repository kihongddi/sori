from news.ner import _is_valid_company_span


def _span(text: str, name: str) -> tuple[int, int]:
    start = text.index(name)
    return start, start + len(name) - 1


def test_company_name_rejects_substring_inside_korean_word():
    for text, name in (
        ("남성형 탈모 치료제", "남성"),
        ("플레이 방식 개선", "레이"),
        ("레이도스와 함정 공동 설계", "레이"),
        ("한화생명 실적 발표", "한화"),
    ):
        start, end = _span(text, name)
        assert _is_valid_company_span(text, start, end) is False


def test_company_name_rejects_substring_inside_latin_token():
    for text, name in (("ESG 투자", "SG"), ("구글 TPU 공개", "TP")):
        start, end = _span(text, name)
        assert _is_valid_company_span(text, start, end) is False


def test_company_name_allows_korean_particles_and_punctuation():
    for text, name in (
        ("삼성전자가 반도체 투자를 늘렸다", "삼성전자"),
        ("라온시큐어도 강세", "라온시큐어"),
        ("NAVER는 실적을 발표했다", "NAVER"),
        ("삼성전자, 신규 투자 발표", "삼성전자"),
    ):
        start, end = _span(text, name)
        assert _is_valid_company_span(text, start, end) is True


def test_company_name_rejects_match_with_alphanumeric_prefix():
    text = "플레이 관련 뉴스"
    start, end = _span(text, "레이")
    assert _is_valid_company_span(text, start, end) is False
