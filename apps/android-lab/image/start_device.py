import json
import os
from pathlib import Path
import shlex
import time


if os.getenv('LAB_NVIDIA_XORG') == '1':
    import subprocess

    # The emulator must find a running display server and window manager on startup.
    deadline = time.monotonic() + 30
    while subprocess.run(['wmctrl', '-m'], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode:
        if time.monotonic() >= deadline:
            raise RuntimeError('NVIDIA Xorg or the window manager did not start')
        time.sleep(0.25)

if os.getenv('LAB_CAMERA_DEVICE'):
    deadline = time.monotonic() + 15
    while not Path('/tmp/android-lab-camera.ready').exists():
        if time.monotonic() >= deadline:
            raise RuntimeError('The virtual camera did not start')
        time.sleep(0.2)
    source = 'webcam0'
else:
    camera = Path('/var/lib/android-lab/camera.json')
    image = json.loads(camera.read_text())['path'] if camera.exists() else '/opt/android-lab/camera.png'
    source = f'imagefile:{image}'
arguments = shlex.split(os.getenv('EMULATOR_ADDITIONAL_ARGS', ''))
arguments.extend(['-no-snapshot', '-wipe-data', '-camera-back', source])
os.environ['EMULATOR_ADDITIONAL_ARGS'] = shlex.join(arguments)
os.execv('/usr/local/bin/docker-android', ['docker-android', 'start', 'device'])
