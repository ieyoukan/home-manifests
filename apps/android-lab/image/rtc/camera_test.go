package main

import (
	"errors"
	"os"
	"path/filepath"
	"testing"

	"github.com/pion/webrtc/v4"
)

func TestWebcamFrameIsClearedOnStopAndDisconnect(t *testing.T) {
	camera := &webcam{path: filepath.Join(t.TempDir(), "webcam.jpg")}
	frame := webrtc.DataChannelMessage{Data: []byte{0xff, 0xd8, 0xff, 0xff, 0xd9}}
	camera.receive(frame)
	if _, err := os.Stat(camera.path); err != nil {
		t.Fatal(err)
	}
	camera.receive(webrtc.DataChannelMessage{IsString: true, Data: []byte("stop")})
	if _, err := os.Stat(camera.path); !errors.Is(err, os.ErrNotExist) {
		t.Fatalf("live frame remained after stop: %v", err)
	}
	camera.close()
	camera.receive(frame)
	if _, err := os.Stat(camera.path); !errors.Is(err, os.ErrNotExist) {
		t.Fatalf("closed session accepted another frame: %v", err)
	}
}
