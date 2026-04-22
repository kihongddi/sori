from news.summarizer import process_channel_message

samples = [
    "삼성전자, 1분기 역대 최대 실적 경신으로 증권가 목표주가 상향 조정 잇따라.",
    "삼성전자 1분기 최대 실적에도 불구하고 트럼프 변수로 코스피 상승폭 제한.",
    "삼성전자·SK하이닉스 채권혼합형 ETF, 자산운용사 간 경쟁 심화.",
    "코스피 상승 마감, 코스닥 하락 전환. 삼성전자 실적에도 지수 영향 미미.",
    "3월 한 달간 409개 상장사 밸류업 계획 공시, 고배당 세제 혜택 영향.",
]

for i, text in enumerate(samples, 1):
    print(f"── [{i}] 입력 ──────────────────────")
    print(text)
    print(f"── [{i}] 출력 ──────────────────────")
    result = process_channel_message(text)
    print(result)
    print()
