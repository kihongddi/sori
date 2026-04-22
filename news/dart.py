# dart.py
# DART(전자공시시스템)에서 최신 공시를 가져오는 파일
# 수주, 계약, 실적 공시 = 급등의 직접 원인!
#
# DART 오픈API: opendart.fss.or.kr
# 하루 10,000번 무료 호출 가능

import requests
from datetime import datetime, timedelta
from config import DART_API_KEY

# DART API 기본 주소
DART_BASE_URL = "https://opendart.fss.or.kr/api"


def get_recent_disclosures(days: int = 1) -> list:
    """
    최근 N일간의 중요 공시 목록을 가져오는 함수예요.
    기본값은 오늘 하루치 공시입니다.

    매개변수:
        days (int): 며칠치 공시를 가져올지 (기본값: 1)

    반환값:
        list: 공시 정보 딕셔너리들의 리스트
    """

    # 날짜 범위 계산 (오늘부터 N일 전까지)
    end_date = datetime.now().strftime("%Y%m%d")        # 오늘 날짜 (예: 20260407)
    start_date = (datetime.now() - timedelta(days=days)).strftime("%Y%m%d")

    print(f"📡 DART 공시 수집 중... ({start_date} ~ {end_date})")

    try:
        # DART API 호출
        response = requests.get(
            f"{DART_BASE_URL}/list.json",
            params={
                "crtfc_key": DART_API_KEY,   # API 키
                "bgn_de": start_date,         # 시작 날짜
                "end_de": end_date,           # 끝 날짜
                "page_no": 1,                 # 1페이지
                "page_count": 40,             # 40개씩 가져오기
            },
            timeout=10  # 10초 안에 응답 없으면 포기
        )

        # 응답이 정상인지 확인 (200 = 성공)
        response.raise_for_status()
        data = response.json()

        # API 결과 상태 확인
        if data.get("status") != "000":
            print(f"⚠️ DART API 오류: {data.get('message', '알 수 없는 오류')}")
            return []

        # 공시 목록 꺼내기
        disclosures = data.get("list", [])

        # 상장 기업만 필터링
        # corp_cls: Y = 코스피, K = 코스닥, N = 코넥스, E = 기타(비상장)
        # E(비상장)는 제외하고 Y, K, N만 남김
        disclosures = [
            item for item in disclosures
            if item.get("corp_cls", "E") in ("Y", "K", "N")
        ]
        print(f"✅ DART 공시 {len(disclosures)}건 수집 완료 (상장사만)")

        # 필요한 정보만 골라서 깔끔하게 정리
        result = []
        for item in disclosures:
            result.append({
                "source": "DART",                              # 출처
                "title": item.get("report_nm", ""),           # 공시 제목
                "company": item.get("corp_name", ""),         # 회사 이름
                "date": item.get("rcept_dt", ""),             # 공시 날짜
                "time": item.get("rcept_no", "")[:14],        # 공시 접수번호(시간 포함)
                "url": f"https://dart.fss.or.kr/dsaf001/main.do?rcpNo={item.get('rcept_no', '')}",
                "importance": _calc_dart_importance(item),    # 중요도 점수 (아래 함수)
                "raw": item                                    # 원본 데이터 (나중에 필요할 수 있어서 보관)
            })

        return result

    except requests.exceptions.Timeout:
        print("❌ DART API 응답 시간 초과 (10초)")
        return []
    except requests.exceptions.ConnectionError:
        print("❌ DART API 연결 실패 (인터넷 확인)")
        return []
    except Exception as e:
        print(f"❌ DART 수집 오류: {e}")
        return []


def _calc_dart_importance(item: dict) -> int:
    """
    공시 하나의 중요도 점수를 계산하는 내부 함수예요.
    설계 문서 A-3의 점수 체계를 따릅니다 (임시 버전).

    점수 체계:
    - 뉴스 유형: 공시 = 35점 (고정)
    - 시장 영향력: 공시 유형으로 판단
    - 시의성: 오늘 공시면 높은 점수
    - 출처 신뢰도: DART = 15점 (고정)
    """
    score = 0

    # 공시라서 뉴스 유형 점수는 항상 35점
    score += 35

    # 출처 신뢰도: DART는 항상 15점
    score += 15

    # 시장 영향력: 공시 제목 키워드로 판단
    report_name = item.get("report_nm", "")

    # 급등 트리거 공시들 (중요도 높음 = 30점)
    high_importance_keywords = [
        "수주", "계약", "실적", "흑자", "영업이익",
        "매출", "신규사업", "합병", "인수", "분할"
    ]
    # 보통 중요도 공시들 (20점)
    mid_importance_keywords = [
        "증자", "감자", "배당", "주식", "임원",
        "대표이사", "사업보고서", "분기보고서"
    ]

    if any(kw in report_name for kw in high_importance_keywords):
        score += 30
    elif any(kw in report_name for kw in mid_importance_keywords):
        score += 20
    else:
        score += 10  # 기타 공시

    # 시의성: 오늘 날짜면 높은 점수
    today = datetime.now().strftime("%Y%m%d")
    if item.get("rcept_dt", "") == today:
        score += 20
    else:
        score += 10

    return score
