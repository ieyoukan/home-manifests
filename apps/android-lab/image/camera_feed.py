"""Feed one persistent V4L2 camera from the selected still or the active WebRTC camera."""

import json
import os
from pathlib import Path
import subprocess
import time

from PIL import Image, ImageOps


SIZE = (640, 480)
FRAMES_PER_SECOND = 12
ROOT = Path(os.getenv('LAB_DATA', '/var/lib/android-lab'))
PRESET = Path('/opt/android-lab/camera.png')
READY = Path('/tmp/android-lab-camera.ready')
WEBCAM_AGE_SECONDS = 1.5


def render(path, webcam=False):
    with Image.open(path) as image:
        if webcam and (image.format != 'JPEG' or image.width * image.height > SIZE[0] * SIZE[1]):
            raise ValueError('Invalid webcam frame')
        image = ImageOps.exif_transpose(image).convert('RGB')
        return ImageOps.pad(image, SIZE, method=Image.Resampling.BILINEAR).tobytes()


class Source:
    def __init__(self, config, webcam, default):
        self.config = config
        self.webcam = webcam
        self.default = render(default)
        self.still = self.default
        self.still_stamp = None
        self.webcam_stamp = None
        self.live = None

    def frame(self):
        try:
            still_stamp = self.config.stat().st_mtime_ns
            if still_stamp != self.still_stamp:
                self.still = render(Path(json.loads(self.config.read_text())['path']))
                self.still_stamp = still_stamp
        except (OSError, KeyError, ValueError, Image.DecompressionBombError):
            self.still = self.default
            self.still_stamp = None

        try:
            stamp = self.webcam.stat().st_mtime_ns
            if time.time_ns() - stamp > WEBCAM_AGE_SECONDS * 1_000_000_000:
                return self.still
            if stamp != self.webcam_stamp:
                self.live = render(self.webcam, webcam=True)
                self.webcam_stamp = stamp
            return self.live
        except (OSError, ValueError, Image.DecompressionBombError):
            return self.still


def main():
    READY.unlink(missing_ok=True)
    source = Source(ROOT / 'camera.json', Path(os.environ['LAB_WEBCAM_FRAME']), PRESET)
    process = subprocess.Popen(
        ['ffmpeg', '-nostdin', '-hide_banner', '-loglevel', 'error', '-filter_threads', '1',
         '-f', 'rawvideo', '-pixel_format', 'rgb24', '-video_size', f'{SIZE[0]}x{SIZE[1]}',
         '-framerate', str(FRAMES_PER_SECOND), '-i', 'pipe:0', '-threads', '1',
         '-c:v', 'rawvideo', '-pix_fmt', 'yuv420p', '-f', 'v4l2', os.environ['LAB_CAMERA_DEVICE']],
        stdin=subprocess.PIPE,
    )
    try:
        deadline = time.monotonic()
        count = 0
        while process.poll() is None:
            process.stdin.write(source.frame())
            count += 1
            if count == FRAMES_PER_SECOND:
                READY.touch()
            deadline = max(deadline + 1 / FRAMES_PER_SECOND, time.monotonic())
            time.sleep(max(0, deadline - time.monotonic()))
        raise RuntimeError(f'Camera producer exited with status {process.returncode}')
    finally:
        READY.unlink(missing_ok=True)
        if process.poll() is None:
            process.terminate()
        process.wait(timeout=4)


if __name__ == '__main__':
    main()
