"""상태 파일 (data 브랜치): state.json, trades.json, equity.json, market.json, inbox/*.json"""
from __future__ import annotations

import json
import os
import secrets
import subprocess
import time


class DataDir:
    def __init__(self, path: str):
        self.path = path
        os.makedirs(os.path.join(path, 'inbox'), exist_ok=True)

    def load(self, name: str, default=None):
        p = os.path.join(self.path, name)
        if not os.path.exists(p):
            return default
        with open(p, encoding='utf-8') as f:
            return json.load(f)

    def save(self, name: str, obj) -> None:
        p = os.path.join(self.path, name)
        tmp = p + '.tmp'
        with open(tmp, 'w', encoding='utf-8') as f:
            json.dump(obj, f, ensure_ascii=False, separators=(',', ':'), sort_keys=False)
            f.write('\n')
        os.replace(tmp, p)

    def inbox(self) -> list:
        d = os.path.join(self.path, 'inbox')
        out = []
        for n in sorted(os.listdir(d)):
            if n.endswith('.json'):
                try:
                    with open(os.path.join(d, n), encoding='utf-8') as f:
                        out.append((os.path.join(d, n), json.load(f)))
                except (OSError, ValueError):
                    out.append((os.path.join(d, n), {'action': '?', 'error': '읽을 수 없는 파일'}))
        return out

    def add_command(self, cmd: dict, now: float = None) -> str:
        now = now or time.time()
        cmd = dict(cmd, id=cmd.get('id') or f'{int(now)}-{secrets.token_hex(3)}', at=now)
        p = os.path.join(self.path, 'inbox', f"{time.strftime('%Y%m%dT%H%M%S', time.gmtime(now))}-{cmd['id']}.json")
        with open(p, 'w', encoding='utf-8') as f:
            json.dump(cmd, f, ensure_ascii=False)
        return p


class Git:
    """data 브랜치 작업 폴더에서 pull / commit / push (GitHub Actions 의 GITHUB_TOKEN 사용)."""

    def __init__(self, path: str, log=print):
        self.path, self.log = path, log

    def _run(self, *args):
        return subprocess.run(['git', '-C', self.path, *args], capture_output=True, text=True)

    def pull(self) -> bool:
        r = self._run('pull', '--rebase', '--quiet')
        if r.returncode:
            self.log('git pull 실패: ' + (r.stderr or r.stdout).strip()[:200])
            self._run('rebase', '--abort')
        return r.returncode == 0

    def commit_push(self, message: str) -> bool:
        self._run('add', '-A')
        if self._run('diff', '--cached', '--quiet').returncode == 0:
            return False
        r = self._run('commit', '-q', '-m', message)
        if r.returncode:
            self.log('git commit 실패: ' + r.stderr.strip()[:200])
            return False
        for attempt in range(5):
            r = self._run('push', '-q')
            if r.returncode == 0:
                return True
            self.log(f'git push 재시도 {attempt + 1}: ' + r.stderr.strip()[:200])
            self.pull()
            time.sleep(2 * (attempt + 1))
        return False
