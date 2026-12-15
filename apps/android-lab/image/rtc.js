'use strict';

class DeviceViewer {
  constructor(post) {
    this.post = post;
    this.panel = document.getElementById('device');
    this.video = document.getElementById('screen');
    this.vnc = document.getElementById('vnc');
    this.status = document.getElementById('connection-status');
    this.transport = document.getElementById('transport');
    this.retry = document.getElementById('reconnect');
    this.navigation = [...document.querySelectorAll('[data-android-key]')];
    this.webcam = new WebcamSource();
    this.viewport = document.getElementById('viewport');
    this.crop = document.getElementById('crop');
    this.focusButton = document.getElementById('focus');
    this.crop.onclick = () => {
      this.desktop = !this.desktop;
      this.layout();
    };
    this.focusButton.onclick = () => this.focus(!this.panel.classList.contains('focus'));
    document.addEventListener('keydown', event => {
      if (event.key === 'Escape') this.focus(false);
    });
    document.getElementById('controls').onclick = () => {
      this.focus(false);
      document.querySelector('aside').scrollIntoView({block:'start'});
    };
    this.video.addEventListener('resize', () => this.layout());
    new ResizeObserver(() => this.layout()).observe(this.viewport.parentElement);
    this.mode = 'webrtc';
    this.lease = 0;
    this.moveFrame = 0;
    this.video.addEventListener('pointerdown', event => this.pointerDown(event));
    this.video.addEventListener('pointermove', event => this.pointerMove(event));
    this.video.addEventListener('pointerup', event => this.pointerUp(event));
    for (const type of ['pointercancel', 'lostpointercapture', 'blur']) {
      this.video.addEventListener(type, () => this.releaseInput());
    }
    this.video.addEventListener('contextmenu', event => event.preventDefault());
    this.video.addEventListener('wheel', event => this.wheel(event), {passive: false});
    this.video.addEventListener('keydown', event => this.key(event, true));
    this.video.addEventListener('keyup', event => this.key(event, false));
    this.video.addEventListener('playing', () => this.playing());
    for (const button of this.navigation) {
      button.addEventListener('click', () => this.send({type: 'navigate', key: button.dataset.androidKey}));
    }
    this.transport.addEventListener('click', () => {
      this.mode = this.mode === 'webrtc' ? 'vnc' : 'webrtc';
      this.connect();
    });
    this.retry.addEventListener('click', () => this.connect());
    window.addEventListener('pagehide', () => this.close());
  }

  update(lease, enabled, webcamEnabled = false) {
    this.webcamEnabled = webcamEnabled;
    this.webcam.button.hidden = !lease || !webcamEnabled;
    if (!lease) {
      if (this.lease) {
        this.close();
        this.panel.hidden = true;
        this.mode = 'webrtc';
      }
      this.lease = 0;
      return;
    }
    this.enabled = enabled;
    const changed = this.lease !== lease;
    this.lease = lease;
    this.panel.hidden = false;
    if (changed && (this.mode === 'webrtc' || this.vnc.hidden)) this.connect();
  }

  focus(value) {
    this.panel.classList.toggle('focus', value);
    this.focusButton.textContent = value ? '元に戻す' : '拡大';
  }

  layout() {
    const box = this.window;
    const video = this.video;
    const stage = this.viewport.parentElement;
    const valid = box && !video.hidden && box.width > 0 && box.height > 0 &&
      box.x >= 0 && box.y >= 0 && box.x + box.width <= video.videoWidth && box.y + box.height <= video.videoHeight;
    this.crop.hidden = !valid;
    this.crop.textContent = this.desktop ? '端末のみ表示' : 'デスクトップ全体';
    if (!valid || this.desktop) {
      this.viewport.style.cssText = video.style.cssText = '';
      return;
    }
    // Clip the full video so point() still uses the original X11 coordinates.
    const scale = Math.min(stage.clientWidth / box.width, stage.clientHeight / box.height);
    const width = box.width * scale, height = box.height * scale;
    Object.assign(this.viewport.style, {
      width: width + 'px', height: height + 'px', left: (stage.clientWidth - width) / 2 + 'px',
      top: (stage.clientHeight - height) / 2 + 'px',
    });
    Object.assign(video.style, {
      width: video.videoWidth * scale + 'px', height: video.videoHeight * scale + 'px',
      left: -box.x * scale + 'px', top: -box.y * scale + 'px',
    });
  }

  close() {
    this.focus(false);
    this.window = null;
    this.layout();
    this.webcam.setChannel(null);
    this.releaseInput();
    const peer = this.peer;
    this.peer = null;
    this.channel = null;
    clearTimeout(this.timer);
    if (peer) peer.close();
    this.video.srcObject = null;
    this.video.hidden = true;
    if (!this.vnc.hidden) this.vnc.src = 'about:blank';
    this.vnc.hidden = true;
    this.retry.hidden = true;
    this.setNavigation(false);
  }

  setNavigation(connected) {
    for (const button of this.navigation) button.disabled = !connected;
  }

  async connect() {
    this.close();
    this.transport.hidden = !this.enabled;
    if (!this.enabled || this.mode === 'vnc') {
      this.status.textContent = 'VNC で接続中';
      this.transport.textContent = 'WebRTC に切り替え';
      this.vnc.src = '/vnc/vnc.html?autoconnect=true&resize=scale';
      this.vnc.hidden = false;
      return;
    }

    this.status.textContent = 'WebRTC で接続中…';
    this.transport.textContent = 'VNC に切り替え';
    if (!window.RTCPeerConnection) {
      this.fail('このブラウザでは WebRTC を利用できません。');
      return;
    }
    let peer;
    try {
      peer = new RTCPeerConnection();
      this.peer = peer;
      this.channel = peer.createDataChannel('input');
      this.channel.onopen = () => this.playing();
      if (this.webcamEnabled) {
        const camera = peer.createDataChannel('camera', {ordered:true, maxRetransmits:0});
        this.webcam.setChannel(camera);
        camera.onopen = () => this.webcam.updateButton();
        camera.onclose = () => {
          if (this.webcam.channel === camera) this.webcam.setChannel(null);
        };
      }
      peer.addTransceiver('video', {direction: 'recvonly'});
      peer.ontrack = event => {
        if (this.peer !== peer) return;
        this.video.srcObject = new MediaStream([event.track]);
        this.video.hidden = false;
      };
      peer.onconnectionstatechange = () => {
        if (this.peer === peer && ['disconnected', 'failed'].includes(peer.connectionState)) {
          this.fail('WebRTC の接続が切れました。');
        }
      };
      this.timer = setTimeout(() => {
        if (this.peer === peer) this.fail('WebRTC で映像を受信できませんでした。');
      }, 12000);
      await peer.setLocalDescription(await peer.createOffer());
      await this.waitForCandidates(peer);
      if (this.peer !== peer) return;
      const answer = await this.post('/api/webrtc/offer', peer.localDescription.toJSON());
      if (this.peer === peer) {
        this.window = answer.window;
        await peer.setRemoteDescription(answer);
      }
    } catch {
      if (!peer || this.peer === peer) this.fail('WebRTC に接続できませんでした。');
    }
  }

  waitForCandidates(peer) {
    if (peer.iceGatheringState === 'complete') return Promise.resolve();
    return new Promise(resolve => {
      const done = () => {
        clearTimeout(timer);
        peer.removeEventListener('icegatheringstatechange', change);
        resolve();
      };
      const change = () => { if (peer.iceGatheringState === 'complete') done(); };
      const timer = setTimeout(done, 1800);
      peer.addEventListener('icegatheringstatechange', change);
    });
  }

  playing() {
    if (this.peer && !this.video.hidden && this.video.readyState >= HTMLMediaElement.HAVE_CURRENT_DATA &&
        this.channel?.readyState === 'open') {
      this.layout();
      clearTimeout(this.timer);
      this.status.textContent = 'WebRTC で接続済み';
      this.setNavigation(true);
    }
  }

  fail(message) {
    this.close();
    this.status.textContent = message;
    this.retry.hidden = false;
  }

  send(event) {
    if (this.channel?.readyState === 'open') this.channel.send(JSON.stringify(event));
  }

  point(event, clamp = false) {
    const {videoWidth: width, videoHeight: height} = this.video;
    if (!width || !height) return null;
    const box = this.video.getBoundingClientRect();
    const scale = Math.min(box.width / width, box.height / height);
    const x = Math.floor((event.clientX - box.left - (box.width - width * scale) / 2) / scale);
    const y = Math.floor((event.clientY - box.top - (box.height - height * scale) / 2) / scale);
    if (!clamp && (x < 0 || x >= width || y < 0 || y >= height)) return null;
    return {x: Math.max(0, Math.min(width - 1, x)), y: Math.max(0, Math.min(height - 1, y))};
  }

  pointerDown(event) {
    if (!event.isPrimary || this.pointer !== undefined || event.button < 0 || event.button > 2) return;
    const point = this.point(event);
    if (!point) return;
    event.preventDefault();
    this.video.focus({preventScroll: true});
    this.video.setPointerCapture(event.pointerId);
    this.pointer = event.pointerId;
    this.button = event.button + 1;
    this.send({type: 'button', ...point, button: this.button, down: true});
  }

  pointerMove(event) {
    const dragging = event.pointerId === this.pointer;
    if (!dragging && (event.pointerType !== 'mouse' || !event.isPrimary)) return;
    this.queuedMove = this.point(event, dragging);
    if (!this.moveFrame) {
      this.moveFrame = requestAnimationFrame(() => {
        this.moveFrame = 0;
        if (this.queuedMove) this.send({type: 'move', ...this.queuedMove});
      });
    }
  }

  pointerUp(event) {
    if (event.pointerId !== this.pointer) return;
    cancelAnimationFrame(this.moveFrame);
    this.moveFrame = 0;
    const point = this.point(event, true);
    if (point) this.send({type: 'button', ...point, button: this.button, down: false});
    this.pointer = undefined;
  }

  releaseInput() {
    cancelAnimationFrame(this.moveFrame);
    this.moveFrame = 0;
    this.pointer = undefined;
    this.send({type: 'release'});
  }

  wheel(event) {
    const point = this.point(event);
    if (!point) return;
    event.preventDefault();
    if (performance.now() - (this.lastWheel || 0) < 30) return;
    this.lastWheel = performance.now();
    const vertical = Math.abs(event.deltaY) >= Math.abs(event.deltaX);
    const button = vertical ? (event.deltaY < 0 ? 4 : 5) : (event.deltaX < 0 ? 6 : 7);
    this.send({type: 'wheel', ...point, button});
  }

  key(event, down) {
    if (event.key === 'Escape') {
      this.video.blur();
      return;
    }
    if (event.key === 'Tab' || event.isComposing) return;
    event.preventDefault();
    if (!event.repeat) this.send({type: 'key', key: event.key, code: event.code, down});
  }
}

class WebcamSource {
  constructor() {
    this.button = document.getElementById('webcam');
    this.status = document.getElementById('camera-status');
    this.generation = 0;
    this.button.onclick = () => {
      if (this.stream) {
        this.stop();
        this.status.textContent = 'Webカメラを停止しました。';
      } else {
        this.start();
      }
    };
  }

  setChannel(channel) {
    this.stop();
    this.channel = channel;
    this.updateButton();
  }

  updateButton() {
    this.button.disabled = this.blocked || this.pending || this.channel?.readyState !== 'open';
    this.button.setAttribute('aria-pressed', String(Boolean(this.stream)));
    this.button.textContent = this.stream ? 'Webカメラを停止' : 'Webカメラを使う';
  }

  async start() {
    if (this.channel?.readyState !== 'open' || this.pending) return;
    if (!navigator.mediaDevices?.getUserMedia) {
      this.status.textContent = 'このブラウザでは Webカメラを利用できません。';
      return;
    }

    const generation = ++this.generation;
    this.pending = true;
    this.status.textContent = 'カメラの許可を待っています…';
    this.updateButton();
    try {
      const stream = await navigator.mediaDevices.getUserMedia({
        audio: false,
        video: {width: {ideal: 640}, height: {ideal: 480}, frameRate: {ideal: 15, max: 15}},
      });
      if (generation !== this.generation) {
        for (const track of stream.getTracks()) track.stop();
        return;
      }

      this.stream = stream;
      this.preview = document.createElement('video');
      this.preview.muted = true;
      this.preview.playsInline = true;
      this.preview.srcObject = stream;
      stream.getVideoTracks()[0].addEventListener('ended', () => {
        if (generation === this.generation) {
          this.stop();
          this.status.textContent = 'Webカメラの接続が切れました。';
        }
      });
      await this.preview.play();
      if (generation !== this.generation) return;

      this.status.textContent = 'Webカメラの映像を背面カメラに送信しています。';
      const canvas = document.createElement('canvas');
      canvas.width = 640;
      canvas.height = 480;
      const context = canvas.getContext('2d', {alpha: false});
      this.capture(generation, canvas, context);
    } catch (error) {
      if (generation !== this.generation) return;
      this.stop();
      this.status.textContent = error.name === 'NotAllowedError'
        ? 'ブラウザでカメラの使用を許可してください。'
        : 'Webカメラを開始できませんでした。';
    } finally {
      if (generation === this.generation) {
        this.pending = false;
        this.updateButton();
      }
    }
  }

  capture(generation, canvas, context) {
    if (generation !== this.generation) return;
    const preview = this.preview;
    const start = performance.now();
    const schedule = () => {
      if (generation === this.generation) {
        this.timer = setTimeout(() => this.capture(generation, canvas, context), Math.max(0, 67 - (performance.now() - start)));
      }
    };
    if (!preview.videoWidth || this.channel?.readyState !== 'open' || this.channel.bufferedAmount > 48 * 1024) {
      schedule();
      return;
    }

    const scale = Math.min(canvas.width / preview.videoWidth, canvas.height / preview.videoHeight);
    const width = preview.videoWidth * scale;
    const height = preview.videoHeight * scale;
    context.fillStyle = '#000';
    context.fillRect(0, 0, canvas.width, canvas.height);
    context.drawImage(preview, (canvas.width - width) / 2, (canvas.height - height) / 2, width, height);
    const send = (blob, quality) => {
      if (generation !== this.generation) return;
      if (blob && blob.size > 48 * 1024 && quality > 0.25) {
        const next = quality / 2;
        canvas.toBlob(frame => send(frame, next), 'image/jpeg', next);
        return;
      }
      if (blob && blob.size <= 48 * 1024 && this.channel?.readyState === 'open') {
        try { this.channel.send(blob); } catch { /* The next frame can retry. */ }
      }
      schedule();
    };
    canvas.toBlob(frame => send(frame, 0.72), 'image/jpeg', 0.72);
  }

  stop() {
    ++this.generation;
    clearTimeout(this.timer);
    const wasActive = this.stream || this.pending;
    for (const track of this.stream?.getTracks() || []) track.stop();
    if (this.preview) this.preview.srcObject = null;
    if (wasActive && this.channel?.readyState === 'open') {
      try { this.channel.send('stop'); } catch { /* The server also clears on disconnect. */ }
    }
    if (wasActive) this.status.textContent = '';
    this.stream = null;
    this.preview = null;
    this.pending = false;
    this.updateButton();
  }
}
