"""감시용 cron 이 엔진을 띄울지 빠르게 판단 (표준 라이브러리만 사용 → 패키지 설치 전에 실행).

GITHUB_OUTPUT 에 run=true/false 를 쓴다. 휴장일 판단은 본 엔진(XNYS 달력)이 다시 한다.
    python3 engine/precheck.py <event_name>
"""
import sys
from datetime import datetime
from zoneinfo import ZoneInfo


def should_run(event: str, now: datetime) -> bool:
    if event != 'schedule':
        return True            # 수동 실행·다음 실행 넘기기·입력 반영은 항상
    et = now.astimezone(ZoneInfo('America/New_York'))
    m = et.hour * 60 + et.minute
    return et.weekday() < 5 and 3 * 60 <= m <= 20 * 60


if __name__ == '__main__':
    ok = should_run(sys.argv[1] if len(sys.argv) > 1 else 'schedule', datetime.now(ZoneInfo('UTC')))
    print(f'run={"true" if ok else "false"}')
