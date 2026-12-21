"""Keep Docker-Android's display configuration and supervise the control API."""

import configparser
import os
from pathlib import Path


config = configparser.RawConfigParser()
config.read([
    f"{os.environ['APP_PATH']}/mixins/configs/process/supervisord-screen.conf",
    f"{os.environ['APP_PATH']}/mixins/configs/process/supervisord-base.conf",
])
for section in ('program:appium', 'program:log_web_shared'):
    config.remove_section(section)
config['supervisord'] = {
    'nodaemon': 'true',
    'logfile': '/tmp/android-lab-supervisord.log',
    'pidfile': '/tmp/android-lab-supervisord.pid',
}
config['unix_http_server'] = {'file': '/tmp/android-lab-supervisor.sock', 'chmod': '0600'}
config['rpcinterface:supervisor'] = {
    'supervisor.rpcinterface_factory': 'supervisor.rpcinterface:make_main_rpcinterface',
}
config['supervisorctl'] = {'serverurl': 'unix:///tmp/android-lab-supervisor.sock'}
config['program:device'].update({
    'command': 'python3 /opt/android-lab/start_device.py',
    'autostart': 'false',
    'stopasgroup': 'true',
    'killasgroup': 'true',
    'stopwaitsecs': '30',
})
config['program:vnc_server'].update({'stopasgroup': 'true', 'killasgroup': 'true'})
config['program:control'] = {
    'command': 'python3 -u /opt/android-lab/server.py',
    'autostart': 'true',
    'autorestart': 'true',
    'priority': '10',
    'stdout_logfile': '/dev/fd/1',
    'stdout_logfile_maxbytes': '0',
    'redirect_stderr': 'true',
}
if os.getenv('LAB_NVIDIA_XORG') == '1':
    # Keep the display local to the pod. Do not switch the worker's virtual terminal.
    config['program:d_screen'].update({
        'command': ('sudo -n /usr/lib/xorg/Xorg :0 -config /etc/X11/android-lab.conf '
                    '-nolisten tcp -noreset -novtswitch -sharevts -logfile /tmp/Xorg.0.log'),
        'stopasgroup': 'true',
        'killasgroup': 'true',
    })
if os.getenv('WEBRTC_PORT'):
    config['program:webrtc'] = {
        'command': '/opt/android-lab/webrtc',
        'autostart': 'true',
        'autorestart': 'true',
        'priority': '8',
        'stopasgroup': 'true',
        'killasgroup': 'true',
        'stdout_logfile': '/dev/fd/1',
        'stdout_logfile_maxbytes': '0',
        'redirect_stderr': 'true',
    }
if os.getenv('LAB_CAMERA_DEVICE'):
    config['program:camera'] = {
        'command': 'python3 -u /opt/android-lab/camera_feed.py',
        'autostart': 'true',
        'autorestart': 'true',
        'priority': '7',
        'stopasgroup': 'true',
        'killasgroup': 'true',
        'stdout_logfile': '/dev/fd/1',
        'stdout_logfile_maxbytes': '0',
        'redirect_stderr': 'true',
    }
Path(os.environ['LOG_PATH']).mkdir(parents=True, exist_ok=True)
with open('/tmp/android-lab-supervisord.conf', 'w') as output:
    config.write(output)
os.execv('/usr/bin/supervisord', [
    'supervisord', '-c', '/tmp/android-lab-supervisord.conf',
])
