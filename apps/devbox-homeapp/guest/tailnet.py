#!/usr/bin/python3
import grp
import json
import os
from pathlib import Path
import re
import subprocess

PATH = Path('/var/lib/company-vpn-state/tailnet.json')


def cli(*args):
    return subprocess.run(('/usr/bin/tailscale', *args), timeout=12, text=True,
                          stdout=subprocess.PIPE, stderr=subprocess.DEVNULL).stdout


def status():
    return json.loads(cli('status', '--json') or '{}')


try:
    state = status()
    if state.get('BackendState') in ('NeedsLogin', 'NoState') and not state.get('AuthURL'):
        cli('up', '--timeout=6s', '--accept-routes=false', '--accept-dns=false', '--netfilter-mode=off')
        state = status()
    url = state.get('AuthURL', '')
    url = url if re.fullmatch(r'https://login\.tailscale\.com/a/[A-Za-z0-9_-]+', url or '') else ''
    tmp = PATH.with_suffix('.tmp')
    tmp.write_text(json.dumps({'state': state.get('BackendState', ''), 'url': url}))
    os.chown(tmp, 0, grp.getgrnam('homeapp-vpn').gr_gid)
    tmp.chmod(0o640)
    tmp.replace(PATH)
except (OSError, ValueError, subprocess.SubprocessError):
    pass
