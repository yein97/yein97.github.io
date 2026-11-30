"""감시용 cron 이 엔진을 띄울지 빠르게 판단 (표준 라이브러리만 사용 → 패키지 설치 전에 실행).

GITHUB_OUTPUT 에 run=true/false 를 쓴다. 휴장일 판단은 본 엔진(XNYS 달력)이 다시 한다.
장 시간이 아니어도, 최근 5시간 안에 알림 버튼·웹앱 입력(명령 토픽)이 있으면 엔진을 띄워 반영한다.
    python3 engine/precheck.py <event_name>
"""
import json
import os
import sys
import urllib.request
from datetime import datetime
from zoneinfo import ZoneInfo


def in_window(now: datetime) -> bool:
    et = now.astimezone(ZoneInfo('America/New_York'))
    m = et.hour * 60 + et.minute
    return et.weekday() < 5 and 2 * 60 <= m <= 20 * 60   # 02:00 ET 부터 띄워 03:25 시작을 기다림 (예약 지연 대비)


def pending_commands(topic: str, server: str = 'https://ntfy.sh') -> bool:
    if not topic:
        return False
    try:
        with urllib.request.urlopen(f'{server}/{topic}-cmd/json?poll=1&since=5h', timeout=15) as f:
            return any(json.loads(x).get('event') == 'message' for x in f.read().decode().splitlines() if x.strip())
    except Exception:  # noqa: BLE001 - 확인 실패면 장 시간 판단만
        return False


def should_run(event: str, now: datetime, topic: str = '') -> bool:
    if event != 'schedule':
        return True            # 수동 실행·다음 실행 넘기기·입력 반영은 항상
    return in_window(now) or pending_commands(topic)


if __name__ == '__main__':
    ok = should_run(sys.argv[1] if len(sys.argv) > 1 else 'schedule', datetime.now(ZoneInfo('UTC')), os.environ.get('NTFY_TOPIC', ''))
    print(f'run={"true" if ok else "false"}')
