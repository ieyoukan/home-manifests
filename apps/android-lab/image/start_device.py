import json
import os
from pathlib import Path
import shlex


camera = Path('/var/lib/android-lab/camera.json')
image = '/opt/android-lab/camera.png'
if camera.exists():
    image = json.loads(camera.read_text())['path']
arguments = shlex.split(os.getenv('EMULATOR_ADDITIONAL_ARGS', ''))
arguments.extend(['-no-snapshot', '-wipe-data', '-camera-back', f'imagefile:{image}'])
os.environ['EMULATOR_ADDITIONAL_ARGS'] = shlex.join(arguments)
os.execv('/usr/local/bin/docker-android', ['docker-android', 'start', 'device'])
