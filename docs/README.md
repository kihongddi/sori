# SORI 작업 보고서

다른 컴퓨터에서는 GitHub의 `codex/toss-api-migration` 브랜치에서 이 문서를 열면 됩니다.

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
