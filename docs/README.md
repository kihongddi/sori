# SORI 작업 보고서

전체 시장 후보 작업은 `codex/full-market-candidates` 브랜치에 보관합니다. 실행 중인 원래 SORI에는 적용하지 않았습니다.

- **[SORI API 최종 배치안 — 113개 실호출 검사·기능별 주/대체 API](api-function-routing-2026-11-06.md)**
- **[한투·키움·토스 순위와 SORI 기능별 비교](broker-api-comparison-2026-11-06.md)**
- **[전체 시장 후보 수집 결과 — 먼저 보기](full-market-stage-2026-10-20.md)**
- **[V3 확정 비중·2위 조건과 과거 19:40 API 확인](score-rules-review-2026-11-05.md)**
- [저장 추천·기존 연구·저녁 실측 비교](score-pick-count-2026-11-04.md)
- **[급등·윗꼬리·5일선 비교와 확정한 기준](chase-filter-review-2026-11-05.md)**
- [합산 시장·수집 시각·수급 최신성·코드 다이어트](market-alignment-2026-10-30.md)
- [가격·거래량 보정과 차트 재사용](adjusted-history-2026-10-29.md)
- [체결강도·추천 후 오류 한 통·검사 결과](execution-strength-2026-10-21.md)
- [자료 일치 점검 결과 — D1/D2 답변 확정](data-consistency-stage-2026-10-20.md)

기존 일괄 정리 결과는 `codex/toss-api-migration` 브랜치에도 보관되어 있습니다.

## 2026-10-20 확정한 내용

- 추천 대상: 코스피·코스닥 기업 주식과 우선주 포함. ETF·ETN·펀드·스팩·리츠 제외.
- Astra 연결: `DM-ASTRA 연결작업` 대화에서 ChatGPT 로그인 Codex CLI → Astra 작성 → SORI DM 발송 성공 이력 확인. 정기 자동 연동은 아직 미구현.
- 운영 적용: 전 시장 후보·새 추천 기준·19:50 시간표·Astra까지 완성하고 검증한 뒤 한 번에 적용. 중간 버전으로 봇을 시작/재시작하지 않음.
- 과거 추천 기록 3건은 그대로 보관. 지금 추가 확인을 요구하지 않음.

- [10월 16일 수정 결과·미완료 항목·결정 질문](sori-update-2026-10-16.md)
- [전체 점검 장부와 확정된 방향](sori-audit.md)
- [개발 일지](../devlog.md)
- [후보 구성 검토](../candidate_pool_review.md)
- [토스 API 검토](../toss_api_review.md)
- [추천·성과 DB 검토 보고서](../backtest_db_review.md)
- [과거 후보 실험 보고서](../research/candidate_mix_results/report.md)
- [자료 출처 비교](../research/candidate_mix_results/easy_source_review.md)
- [추천 개수 비교](../research/candidate_mix_results/pick_count_review.md)

## 2026-10-20 업로드 범위

기존 수정 코드, 테스트, 연구 실행 코드와 검토 보고서를 보관합니다. `.env`, 인증정보, 원본 추천·체결 DB, 로그, 연구 원자료와 로컬 보관 자료는 포함하지 않습니다.

추천 시간은 현재 코드상 **15:00**입니다. **19:50 시간표와 Astra 자동 해설 연동은 아직 미완료**이며, GitHub 업로드가 운영 봇의 시작·재시작 또는 새 시간표 적용을 뜻하지 않습니다.

업로드 전 전체 pytest 391개와 `py -X utf8 main.py --test`를 통과했습니다. 과거 연구의 제한된 종목 범위 결과를 전체 시장 검증으로 해석하지 마세요.
