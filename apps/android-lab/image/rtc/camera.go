package main

import (
	"bytes"
	"errors"
	"log"
	"os"
	"sync"
	"time"

	"github.com/pion/webrtc/v4"
)

const maxCameraFrame = 48 * 1024

type webcam struct {
	path string

	mu     sync.Mutex
	closed bool
	last   time.Time
}

func (camera *webcam) attach(channel *webrtc.DataChannel) {
	channel.OnMessage(camera.receive)
	channel.OnClose(camera.close)
}

func (camera *webcam) receive(message webrtc.DataChannelMessage) {
	camera.mu.Lock()
	defer camera.mu.Unlock()
	if camera.closed {
		return
	}
	if message.IsString {
		if string(message.Data) == "stop" {
			camera.clear()
		}
		return
	}
	if len(message.Data) > maxCameraFrame || !bytes.HasPrefix(message.Data, []byte{0xff, 0xd8, 0xff}) ||
		!bytes.HasSuffix(message.Data, []byte{0xff, 0xd9}) || time.Since(camera.last) < 50*time.Millisecond {
		return
	}
	camera.last = time.Now()
	temporary := camera.path + ".next"
	if err := os.WriteFile(temporary, message.Data, 0o600); err != nil {
		log.Printf("Write camera frame: %v", err)
		return
	}
	if err := os.Rename(temporary, camera.path); err != nil {
		log.Printf("Publish camera frame: %v", err)
		_ = os.Remove(temporary)
	}
}

func (camera *webcam) close() {
	camera.mu.Lock()
	defer camera.mu.Unlock()
	camera.closed = true
	camera.clear()
}

func (camera *webcam) clear() {
	if err := os.Remove(camera.path); err != nil && !errors.Is(err, os.ErrNotExist) {
		log.Printf("Clear camera frame: %v", err)
	}
}
