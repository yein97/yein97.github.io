"""엔진을 띄울지 빠르게 판단 (표준 라이브러리만 사용 → 패키지 설치 전에 실행).

    python3 engine/precheck.py <event_name>   → engine 워크플로: 거래 시간(02:00~20:00 ET 평일)이면 run=true
    python3 engine/precheck.py cmdwatch       → cmd-watch 워크플로: 아직 반영 안 된 알림 버튼·웹앱 입력이 있고
                                                엔진이 돌고 있지 않으면 run=true (엔진이 돌고 있으면 1분 안에 알아서 반영)
GITHUB_OUTPUT 에 run=true/false 를 쓴다. 휴장일 판단은 본 엔진(XNYS 달력)이 다시 한다.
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


def should_run(event: str, now: datetime, topic: str = '') -> bool:
    if event != 'schedule':
        return True            # 수동 실행·다음 실행 넘기기·입력 반영은 항상
    return in_window(now)


def _get(url: str, token: str = '', accept: str = 'application/json') -> str:
    headers = {'Accept': accept, 'User-Agent': 'soxl-precheck'}
    if token:
        headers['Authorization'] = 'Bearer ' + token
    with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=15) as f:
        return f.read().decode()


def command_ids(topic: str, server: str = 'https://ntfy.sh') -> list:
    """명령 토픽에 남아 있는(12시간) 입력 id 목록"""
    out = []
    for line in _get(f'{server}/{topic}-cmd/json?poll=1&since=12h').splitlines():
        try:
            j = json.loads(line)
        except ValueError:
            continue
        if j.get('event') == 'message':
            out.append(j['id'])
    return out


def new_commands(ids: list, seen: set) -> list:
    return [i for i in ids if i not in seen]


def cmdwatch(topic: str, repo: str, token: str) -> bool:
    if not topic or not repo:
        return False
    ids = command_ids(topic)
    if not ids:
        return False
    state = json.loads(_get(f'https://api.github.com/repos/{repo}/contents/state.json?ref=data', token,
                            'application/vnd.github.raw+json'))
    if not new_commands(ids, set(state.get('cmd_seen') or [])):
        return False
    runs = json.loads(_get(f'https://api.github.com/repos/{repo}/actions/workflows/engine.yml/runs?per_page=5', token))
    busy = any(r.get('status') in ('in_progress', 'queued', 'waiting', 'pending') for r in runs.get('workflow_runs', []))
    return not busy


if __name__ == '__main__':
    ev = sys.argv[1] if len(sys.argv) > 1 else 'schedule'
    if ev == 'cmdwatch':
        try:
            ok = cmdwatch(os.environ.get('NTFY_TOPIC', ''), os.environ.get('GITHUB_REPOSITORY', ''), os.environ.get('GITHUB_TOKEN', ''))
        except Exception as e:  # noqa: BLE001 - 확인 실패면 이번엔 건너뜀
            print(f'확인 실패: {e}', file=sys.stderr)
            ok = False
    else:
        ok = should_run(ev, datetime.now(ZoneInfo('UTC')))
    print(f'run={"true" if ok else "false"}')
