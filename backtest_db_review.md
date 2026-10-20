# `data/backtest.db` 검토용 보기

> 원본 DB는 수정하지 않았습니다. 사람이 읽을 수 있도록 현재 구조만 옮긴 임시 문서입니다.

## 현재 상태

- 크기: 약 392KB
- DB 표: 2개
- `recommendations`: 189개 추천 기록
- `learning_reports`: 24개 과거 학습 보고서

## 전체 구조

```text
backtest.db
├─ recommendations    추천 종목과 다음 거래일 평가
└─ learning_reports   과거 누적 학습 보고서
```

## `recommendations` 표

### 추천 기본정보

- `id`: 내부 번호
- `rec_date`: 추천일
- `stock_code`, `stock_name`: 종목코드와 종목명
- `theme`: 당시 테마
- `bucket`: 메인 또는 위험 추천
- `entry_price`: 추천 진입 기준가
- `created_at`: 저장 시각

### 추천 당시 판단값

- `screen_score`: V2 선정 점수
- `catchup_gap`, `stock_diff`: 상승폭과 따라잡기 차이
- `trading_value`: 거래대금
- `rsi`, `volume_ratio`: RSI와 거래량 비율
- `inv_foreign`, `inv_inst`, `inv_indiv`: 외국인·기관·개인 수급
- `risk_warnings`: 위험 경고
- `trading_hours_json`: KRX·NXT 거래시간 정보
- `discipline_json`, `discipline_summary`: 추격 주의 등 설명
- `news_sentiment`, `news_reason`: 과거 뉴스 분석 자리

### 당시 목표값

- `target_pct_1`, `target_pct_2`: 목표 수익률
- `stop_loss_pct`: 손절 기준

### 다음 거래일 평가값

- `t1_open`, `t1_high`, `t1_low`, `t1_close`: 다음 거래일 가격
- `t1_return_pct`, `t1_max_pct`: 평가 수익률과 최고 수익률
- `t1_hit_target1`, `t1_hit_target2`, `t1_hit_stop`: 목표·손절 도달 여부
- `t1_marks_price`, `t1_marks_hhmm`, `t1_marks_method`: 성과 판정에 사용한 가격·시각·방식
- `t1_eval_window`: 평가 시간대
- `t1_window_volume`, `t1_sell_window_volume`: 평가구간 거래량
- `t1_low_hhmm`: 최저가 발생 시각
- `evaluated`, `evaluated_at`: 평가 완료 여부와 시각

## `learning_reports` 표

- `id`: 내부 번호
- `report_date`: 보고 기준일
- `total`, `wins`, `losses`: 추천·승·패 개수
- `avg_return`, `win_rate`: 평균 수익률과 승률
- `report_text`, `key_lessons`: 과거 보고서와 학습 문구
- `created_at`: 생성 시각

## 이번 파일에서 확인할 핵심

1. 실제 DM으로 발송된 모든 추천만 저장됐는지
2. V2 성과가 어떤 가격과 시간대를 기준으로 계산됐는지
3. `t1_open` 등 이름과 실제 저장 의미가 일치하는지
4. 뉴스 제거 후 남은 뉴스 칸이 불필요한지
5. 삭제된 월간·AI 학습 보고서의 과거 표가 아직 필요한지
6. 사용하지 않는 목표값·설명·거래량 칸이 있는지
7. V2 성과를 순수익률 기준으로 다시 계산할 수 있는지
