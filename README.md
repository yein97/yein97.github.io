# data 브랜치

신호 엔진(GitHub Actions)이 쓰는 상태 파일입니다. 직접 고치지 마세요.

- state.json: 모델 계좌·보유·대기 주문·알림 기록·화면 요약
- trades.json: 거래 기록 (최종안, 기본안)
- equity.json: 일별 평가액 (원)
- market.json: 기준가·최근 종가·정규장 거래량
- inbox/: 실제 체결 입력 (엔진이 반영하고 지움)
