# Windows 작업 스케줄러 이중 보험 가이드

> 목표: 컴퓨터가 꺼져있어 07:00 브리핑을 놓쳐도, 켜는 순간 SORI가 자동으로 뜨고 boot catch-up이 발동된다.

---

## 현재 상황의 문제

`start_sori.vbs`만으로는 **윈도우 시작 프로그램 폼더에 넣어둬야** 실행된다.  
만약 그걸 잊어버리거나, 시작 프로그램이 늦게 뜨면 07:00 브리핑을 놓친다.  
또는 노트북을 07:30에 열었는데, 윈도우 시작 프로그램이 아직 안 떠서 catch-up이 안 된다.

**작업 스케줄러(Task Scheduler)**는 윈도우 자체의 "알람 시계" 같은 것이다.  
시간 기준 + 부팅 기준 이중으로 "반드시 실행"을 보장해준다.

---

## Q. 매일매일 실행해야 해요?

**아니다. 한 번 등록하면 끝이다.**  
작업 스케줄러는 Windows OS 자체의 "알람 시계" 기능이다. 오늘 `setup_windows_task.ps1`을 한 번만 실행하면, 앞으로 Windows가 켜져 있는 한 매일 06:50에 자동으로 SORI를 실행한다. 컴퓨터를 포맷하거나 작업을 직접 삭제하지 않는 한 영구적으로 유지된다.

---

## 방법 1 — 자동 스크립트 (추천)

### 1단계: PowerShell 관리자 권한 열기

- `Win + X` → `Windows PowerShell(관리자)` 클릭
- 또는 시작 메뉴에서 "PowerShell" 검색 → `관리자 권한으로 실행`

### 2단계: 스크립트 실행

```powershell
cd "C:\Users\k1203\OneDrive\Desktop\sori"
.\setup_windows_task.ps1
```

- "✅ SORI 작업 스케줄러 등록 완료"가 뜨면 성공

### 등록된 내용 확인

```powershell
schtasks /Query /TN SORI_Daily
schtasks /Query /TN SORI_Logon
```

---

## 방법 2 — 수동 등록 (스크립트가 안 될 때)

1. `Win + R` → `taskschd.msc` 입력 → 엔터
2. 왼쪽 "작업 스케줄러 라이브러리" 클릭
3. 오른쪽 "기본 작업 만들기" 클릭
4. 이름: `SORI_AutoStart` → 다음
5. 트리거: `매일` 선택 → 다음 → 시작 시간 `06:50:00` → 다음
6. 동작: `프로그램 시작` 선택 → 다음
7. 프로그램/스크립트: `wscript.exe`
8. 인수 추가: `"C:\Users\k1203\OneDrive\Desktop\sori\start_sori.vbs"`
9. 다음 → `속성 대화 상자 열기` 체크 → 완료
10. 속성 창에서:
    - `트리거` 탭 → `새로 만들기` → `작업에 로그온할 때` → 확인
    - `설정` 탭 → `예약된 시작 시간을 놓친 경우 가능한 한 빨리 작업 시작` 체크
    - `조건` 탭 → `컴퓨터가 AC 전원을 사용하는 경우에만 작업 시작` 체크 해제
    - 확인

---

## 이중 보험 원리

| 상황 | 작동하는 트리거 | 결과 |
|------|----------------|------|
| 밤에 컴퓨터 끈 채로 07:00 지남 | 없음 (봇 꺼짐) | — |
| 06:30에 컴퓨터 켬 | 로그온 트리거 | 봇 실행 → 07:00 정상 브리핑 |
| 06:50에 컴퓨터 켜져 있음 | 매일 06:50 트리거 | 봇 실행 (중복 방지는 vbs가 처리) |
| 07:10에 컴퓨터 켬 | 로그온 트리거 | 봇 실행 → boot_catchup이 07:00 브리핑 즉시 발송 |
| 12:30에 컴퓨터 켬 | 로그온 트리거 | 봇 실행 → 12:00 피드백 missed면 즉시 발송 |

**결론**: 컴퓨터를 언제 켜든, 장 시작 전(07:00) 이후 켜면 브리핑을 받는다.  
장 중(09:00~15:30)에 켜면 실시간 알림도 정상 수신.

---

## 삭제/비활성화

```powershell
# 삭제
Unregister-ScheduledTask -TaskName "SORI_AutoStart" -Confirm:$false

# 비활성화 (나중에 다시 켜고 싶을 때)
Disable-ScheduledTask -TaskName "SORI_AutoStart"

# 다시 활성화
Enable-ScheduledTask -TaskName "SORI_AutoStart"
```

---

## 문제 해결

**Q: 등록 후에도 안 켜져요**
- `taskschd.msc` → `SORI_AutoStart` 더블클릭 → "마지막 실행 결과" 확인
- `0x0` = 성공, `0x1` = 실패
- 실패면 `start_sori.vbs` 경로가 맞는지 확인

**Q: 노트북에서 배터리로 쓰는데 안 켜져요**
- `taskschd.msc` → `SORI_AutoStart` 속성 → `조건` 탭 → 전원 관련 체크 해제
- `setup_windows_task.ps1`은 이미 이 설정을 꺼둠

**Q: 중복 실행되요 (봇이 2개 떠요)**
- `start_sori.vbs` 낭부에 이미 중복 실행 방지 로직이 있음
- 만약 그래도 2개 뜨면 `taskkill /F /IM python.exe` 후 다시 시작
