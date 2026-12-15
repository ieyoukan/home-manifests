"""Import only labeled, same-repository Camereon previews from GitHub Releases."""

import hashlib
import json
from pathlib import Path
import re
import tempfile
import threading
import time
from urllib.error import HTTPError
from urllib.request import Request, urlopen


REPO = 'camereon-dev/camereon'
API = f'https://api.github.com/repos/{REPO}'
SITE = f'https://github.com/{REPO}'
CHUNK = 8 * 1024 * 1024


def api(path):
    with urlopen(Request(API + path, headers={'User-Agent': 'Android-Lab'}), timeout=15) as response:
        return json.load(response)


def eligible(pr):
    return (pr['state'] == 'open' and pr['base']['ref'] == 'main'
            and (pr['head']['repo'] or {}).get('full_name') == REPO
            and any(label['name'] == 'android-lab' for label in pr['labels'])
            and re.fullmatch('[0-9a-f]{40}', pr['head']['sha']) is not None)


def asset_for(release, number, sha):
    if (release['author']['login'] != 'github-actions[bot]' or release['draft']
            or not release['prerelease'] or release['target_commitish'] != sha
            or release['tag_name'] != f'pr-{number}'):
        return None
    matches = [a for a in release['assets']
               if re.fullmatch(rf'camereon-pr{number}-[0-9]+\.apk', a['name'])
               and a['uploader']['login'] == 'github-actions[bot]'
               and re.fullmatch('sha256:[0-9a-f]{64}', a.get('digest') or '')
               and 0 < a['size'] <= 512 * 1024 * 1024]
    return matches[0] if len(matches) == 1 else None


def download(root, url, limit, expected=None):
    digest = hashlib.sha256()
    size = parts = 0
    with tempfile.TemporaryDirectory(dir=root) as temp:
        with urlopen(Request(url, headers={'User-Agent': 'Android-Lab'}), timeout=45) as response:
            while data := response.read(CHUNK):
                size += len(data)
                if size > limit:
                    raise ValueError('Preview exceeds size limit')
                digest.update(data)
                (Path(temp) / str(parts)).write_bytes(data)
                parts += 1
        key = digest.hexdigest()
        if not size or expected and (size != limit or key != expected):
            raise ValueError('Preview digest or length mismatch')
        target = root / 'uploads' / key
        target.mkdir(exist_ok=True)
        for part in Path(temp).iterdir():
            part.replace(target / part.name)
        return {'size': size, 'sha256': key, 'parts': parts}


class Previews:
    def __init__(self, lab):
        self.lab = lab
        self.targets = {}
        self.wake = threading.Event()
        self.failure = False

    def request(self, number, sha):
        with self.lab.lock:
            if self.targets.get(number) != sha:
                return False
            seen = self.lab.setting('previews') or {}
            if self.lab.owner or self.lab.phase not in ('ready', 'error'):
                return False
            if seen.pop(number, None):
                self.lab.set_setting('previews', seen)
                self.wake.set()
            return True

    def poll(self):
        pulls = api('/pulls?state=open&base=main&sort=updated&direction=desc&per_page=100')
        targets = {str(pr['number']): pr['head']['sha'] for pr in pulls if eligible(pr)}
        lab = self.lab
        with lab.lock:
            self.targets = targets
            seen = lab.setting('previews') or {}
            retained = {n: sha for n, sha in seen.items() if n in targets}
            if retained != seen:
                lab.set_setting('previews', retained)
            if lab.owner or lab.phase not in ('ready', 'error') or lab.disconnect_pending:
                return
            if lab.db.execute("SELECT 1 FROM jobs WHERE status IN ('queued','running')").fetchone():
                return
        for number, sha in targets.items():
            if seen.get(number) == sha:
                continue
            try:
                release = api(f'/releases/tags/pr-{number}')
            except HTTPError as error:
                if error.code == 404:
                    continue
                raise
            asset = asset_for(release, number, sha)
            if not asset:
                continue
            apk = download(lab.root, f"{SITE}/releases/download/pr-{number}/{asset['name']}",
                           asset['size'], asset['digest'][7:])
            camera = download(lab.root, f'https://raw.githubusercontent.com/{REPO}/{sha}/assets/sample/parcel_ja.png', CHUNK)
            # The label, branch and reservation can all change during the download.
            current = api(f'/pulls/{number}')
            if not eligible(current) or current['head']['sha'] != sha:
                return
            with lab.lock:
                if lab.owner or lab.disconnect_pending or lab.phase not in ('ready', 'error'):
                    return
                if lab.db.execute("SELECT 1 FROM jobs WHERE status IN ('queued','running')").fetchone():
                    return
                lab.enqueue({'kind': 'deploy', 'apk': apk, 'camera': camera, 'commit': sha,
                             'repository': REPO, 'run_url': f'{SITE}/pull/{number}'},
                            f'preview-{number}-{sha}-{time.time_ns()}')
                seen = lab.setting('previews') or {}
                seen[number] = sha
                lab.set_setting('previews', seen)
            return

    def work(self):
        while self.lab.phase == 'starting':
            time.sleep(1)
        while True:
            self.wake.clear()
            try:
                self.poll()
                self.failure = False
            except Exception as error:
                self.failure = True
                print('Preview sync failed:', type(error).__name__, getattr(error, 'code', ''), flush=True)
            self.wake.wait(120 if not self.failure else 300)
