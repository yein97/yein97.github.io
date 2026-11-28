# Claude Code 전달 묶음

- `PROMPT_KO.md`: Claude Code에 붙여 넣을 작업 지시서
- `reference/`: 백테스트 기준 엔진(`scripts/bt7.py`, `bt3.py`), 따로 짠 확인용 구현(`scripts/verify_final.py`), 5분봉 데이터·거래량·기준 종가
- `expected/`: 앱 엔진이 반드시 맞춰야 할 재생 결과(`expected_results.json`)와 거래 목록(`expected_trades_final.csv`)

## 사용 방법
1. 이 폴더 전체를 앱 저장소의 `research/` 폴더에 넣는다.
2. Claude Code에서 `research/PROMPT_KO.md를 읽고 그대로 진행해줘`라고 요청한다. 또는 내용을 그대로 붙여 넣는다.

## 확인 명령
- 기준 엔진: `python3 reference/scripts/run_reference.py`
  - 최종안 +8,456,726원(26/31승)이 나와야 한다.
- 확인용 구현: `python3 reference/scripts/verify_final.py`
  - 같은 값이 나와야 한다.
- 필요한 것: Python 3, pandas, numpy
