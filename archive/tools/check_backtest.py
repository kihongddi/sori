#!/usr/bin/env python3
import sqlite3

db_path = r"C:\Users\k1203\OneDrive\Desktop\sori\data\backtest.db"
conn = sqlite3.connect(db_path)
c = conn.cursor()

# 컬럼 구조 확인
c.execute("PRAGMA table_info(recommendations)")
cols = c.fetchall()
print("recommendations 컬럼:")
for col in cols:
    print(f"  {col[1]} ({col[2]})")

# 전체 건수
c.execute("SELECT COUNT(*) FROM recommendations")
print(f"\n전체 추천 기록: {c.fetchone()[0]}건")

# 최근 20건 (모든 컬럼)
c.execute("SELECT * FROM recommendations ORDER BY rec_date DESC LIMIT 20")
rows = c.fetchall()
col_names = [c[1] for c in cols]
print(f"\n최근 {len(rows)}건:")
for r in rows:
    d = dict(zip(col_names, r))
    print(d)

# 날짜별 카운트
c.execute("SELECT rec_date, COUNT(*) FROM recommendations GROUP BY rec_date ORDER BY rec_date DESC LIMIT 14")
print("\n날짜별 추천 수:")
for r in c.fetchall():
    print(f"  {r[0]}: {r[1]}건")

conn.close()
