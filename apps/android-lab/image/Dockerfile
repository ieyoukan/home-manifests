FROM golang:1.26-alpine@sha256:d8fb4fff81351d1107e8cf6e1e542e556dcb78bb55e70631c65813e4a4e685dd AS rtc-build
WORKDIR /src
COPY rtc/go.mod rtc/go.sum ./
RUN go mod download
COPY rtc/*.go ./
RUN CGO_ENABLED=0 go build -trimpath -o /webrtc .

FROM budtmo/docker-android:emulator_14.0_v3.9.1-p3@sha256:777bdf6b514d9fc143bc21d8c53f87de8418d93d8c89178c8d936460a43d636a
LABEL org.opencontainers.image.source="https://github.com/ieyoukan/home-manifests"

USER root
# The matching NVIDIA driver and GLX modules come from the node via the NVIDIA runtime.
RUN apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
        xserver-xorg-core wmctrl && rm -rf /var/lib/apt/lists/*
RUN python3 -m pip install --no-cache-dir --target=/opt/android-lab/vendor 'Pillow==13.0.0' 'PyJWT[crypto]==2.10.1'
COPY . /opt/android-lab/
COPY xorg.conf /etc/X11/android-lab.conf
COPY --from=rtc-build /webrtc /opt/android-lab/webrtc
# The upstream device launcher removes the first passwd entry on each start.
# Keep passwd stable across the repeated device resets managed by this image.
RUN python3 - <<'PY'
import os
from pathlib import Path

launcher = Path(os.environ['APP_PATH']) / 'cli/src/device/emulator.py'
source = launcher.read_text()
command = "sudo sed -i '1d' /etc/passwd"
assert command in source
# The upstream host mode assumes Xvfb and forces headless ANGLE. Xorg has native GLX.
host = 'if self.gpu == ENV.EMULATOR_GPU_HOST:'
assert source.count(host) == 1
source = source.replace(host, 'if self.gpu == ENV.EMULATOR_GPU_HOST and os.getenv("LAB_NVIDIA_XORG") != "1":')
launcher.write_text(source.replace(command, 'true'))
PY
ENV PYTHONPATH=/opt/android-lab/vendor \
    USER_BEHAVIOR_ANALYTICS=false
USER 1300:1301
ENTRYPOINT []
CMD ["python3", "/opt/android-lab/start.py"]
