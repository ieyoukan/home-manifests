#!/usr/bin/env python3
"""Upload an APK in retriable chunks and enqueue an Android Lab deployment."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import sys
import time
import urllib.error
import urllib.request
from urllib.parse import urlsplit


CHUNK_SIZE = 8 * 1024 * 1024


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, request, response, code, message, headers, new_url):
        # Access login redirects indicate missing service credentials.
        # Keep deployment credentials on the configured origin.
        return None


class Client:
    def __init__(self, url, token, access_id='', access_secret=''):
        self.url = url.rstrip('/')
        if urlsplit(self.url).scheme != 'https':
            raise ValueError('Android Lab URL must use HTTPS')
        self.headers = {'Authorization': 'Bearer ' + token}
        self.opener = urllib.request.build_opener(NoRedirect())
        if access_id and access_secret:
            self.headers.update({'CF-Access-Client-Id': access_id, 'CF-Access-Client-Secret': access_secret})

    def request(self, method, path, content=None, headers=None):
        for attempt in range(5):
            request = urllib.request.Request(self.url + path, data=content, method=method,
                                             headers={**self.headers, **(headers or {})})
            try:
                with self.opener.open(request, timeout=90) as response:
                    return json.load(response)
            except urllib.error.HTTPError as error:
                if error.code not in (429, 502, 503, 504) or attempt == 4:
                    detail = error.read(4096).decode(errors='replace')
                    raise RuntimeError(f'Android Lab returned HTTP {error.code}: {detail}') from error
            except (urllib.error.URLError, TimeoutError):
                if attempt == 4:
                    raise
            time.sleep(2 ** attempt)

    def upload(self, filename, camera=False):
        path = Path(filename)
        size = path.stat().st_size
        limit = CHUNK_SIZE if camera else 512 * 1024 * 1024
        if not 0 < size <= limit:
            raise ValueError(f'{path.name} must be between 1 and {limit} bytes')
        checksum = hashlib.sha256()
        with path.open('rb') as source:
            for chunk in iter(lambda: source.read(CHUNK_SIZE), b''):
                checksum.update(chunk)
        digest = checksum.hexdigest()
        with path.open('rb') as source:
            for index, chunk in enumerate(iter(lambda: source.read(CHUNK_SIZE), b'')):
                self.request('PUT', f'/api/uploads/{digest}/{index}', chunk,
                             {'Content-Type': 'application/octet-stream'})
        return {'sha256': digest, 'size': size, 'parts': (size + CHUNK_SIZE - 1) // CHUNK_SIZE}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('apk')
    parser.add_argument('--camera', help='PNG or JPEG camera fixture, up to 8 MiB')
    parser.add_argument('--url', default=os.getenv('ANDROID_LAB_URL', 'https://android.youkan.uk'))
    parser.add_argument('--commit', default=os.getenv('GITHUB_SHA'))
    parser.add_argument('--repository', default=os.getenv('GITHUB_REPOSITORY', ''))
    parser.add_argument('--run-url', default='')
    parser.add_argument('--request-key', default='')
    parser.add_argument('--wait', type=int, default=0, metavar='SECONDS', help='Optionally wait for completion')
    args = parser.parse_args()
    token = os.environ.get('ANDROID_LAB_DEPLOY_TOKEN')
    if not token or not args.commit:
        parser.error('ANDROID_LAB_DEPLOY_TOKEN and --commit (or GITHUB_SHA) are required')
    run_id = os.getenv('GITHUB_RUN_ID', '')
    run_attempt = os.getenv('GITHUB_RUN_ATTEMPT', '1')
    run_url = args.run_url or f"{os.getenv('GITHUB_SERVER_URL', 'https://github.com')}/{args.repository}/actions/runs/{run_id}"
    key = args.request_key or f'{args.repository}/{run_id}/{run_attempt}/{args.commit}'
    client = Client(args.url, token, os.getenv('CF_ACCESS_CLIENT_ID', ''), os.getenv('CF_ACCESS_CLIENT_SECRET', ''))
    payload = {'kind': 'deploy', 'apk': client.upload(args.apk), 'commit': args.commit,
               'repository': args.repository, 'run_url': run_url}
    if args.camera:
        payload['camera'] = client.upload(args.camera, camera=True)
    job = client.request('POST', '/api/jobs', json.dumps(payload).encode(),
                         {'Content-Type': 'application/json', 'Idempotency-Key': key})
    print(json.dumps(job))
    summary = os.getenv('GITHUB_STEP_SUMMARY')
    if summary:
        with open(summary, 'a') as output:
            output.write(f"Android Lab にデプロイを登録しました。\n\n[操作画面・デプロイ状況]({job['url']})\n\nコミット `{args.commit}`\n")
    deadline = time.monotonic() + args.wait
    while args.wait and time.monotonic() < deadline:
        result = client.request('GET', f"/api/jobs/{job['id']}")
        if result['status'] == 'succeeded':
            return
        if result['status'] == 'failed':
            raise RuntimeError(result['error'])
        time.sleep(5)
    if args.wait:
        raise TimeoutError('Deployment is still pending. Follow the job URL to check its status.')


if __name__ == '__main__':
    try:
        main()
    except (RuntimeError, ValueError, OSError) as error:
        print(str(error), file=sys.stderr)
        sys.exit(1)
