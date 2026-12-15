package main

import (
	"context"
	"net"
	"strconv"
	"strings"
	"testing"
	"time"

	"github.com/pion/webrtc/v4"
)

func TestAnswerPublishesForwardedUDPAndAcceptsICE(t *testing.T) {
	for _, supported := range []bool{true, false} {
		t.Run(strconv.FormatBool(supported), func(t *testing.T) { checkAnswer(t, supported) })
	}
}

func checkAnswer(t *testing.T, supported bool) {
	socket, err := net.ListenUDP("udp4", &net.UDPAddr{IP: net.IPv4(127, 0, 0, 1)})
	if err != nil {
		t.Fatal(err)
	}
	defer socket.Close()

	port := socket.LocalAddr().(*net.UDPAddr).Port
	server, err := newAPI(socket, net.ParseIP("192.0.2.10"), net.ParseIP("198.51.100.20"))
	if err != nil {
		t.Fatal(err)
	}
	publisher, err := server.NewPeerConnection(webrtc.Configuration{})
	if err != nil {
		t.Fatal(err)
	}
	defer publisher.Close()

	settings := webrtc.SettingEngine{}
	settings.SetIncludeLoopbackCandidate(true)
	settings.SetNetworkTypes([]webrtc.NetworkType{webrtc.NetworkTypeUDP4})
	media := &webrtc.MediaEngine{}
	if err := media.RegisterDefaultCodecs(); err != nil {
		t.Fatal(err)
	}
	if supported {
		if err := media.RegisterHeaderExtension(webrtc.RTPHeaderExtensionCapability{URI: playoutURI}, webrtc.RTPCodecTypeVideo); err != nil {
			t.Fatal(err)
		}
	}
	client := webrtc.NewAPI(webrtc.WithSettingEngine(settings), webrtc.WithMediaEngine(media))
	viewer, err := client.NewPeerConnection(webrtc.Configuration{})
	if err != nil {
		t.Fatal(err)
	}
	defer viewer.Close()
	connected := make(chan struct{})
	viewer.OnConnectionStateChange(func(state webrtc.PeerConnectionState) {
		if state == webrtc.PeerConnectionStateConnected {
			close(connected)
		}
	})
	if _, err := viewer.AddTransceiverFromKind(webrtc.RTPCodecTypeVideo,
		webrtc.RTPTransceiverInit{Direction: webrtc.RTPTransceiverDirectionRecvonly}); err != nil {
		t.Fatal(err)
	}
	if _, err := viewer.CreateDataChannel("input", nil); err != nil {
		t.Fatal(err)
	}

	offer, err := viewer.CreateOffer(nil)
	if err != nil {
		t.Fatal(err)
	}
	gathered := webrtc.GatheringCompletePromise(viewer)
	if err := viewer.SetLocalDescription(offer); err != nil {
		t.Fatal(err)
	}
	ctx, cancel := context.WithTimeout(context.Background(), 8*time.Second)
	defer cancel()
	select {
	case <-gathered:
	case <-ctx.Done():
		t.Fatal("browser candidates were not gathered")
	}
	track, err := webrtc.NewTrackLocalStaticRTP(webrtc.RTPCodecCapability{
		MimeType: webrtc.MimeTypeVP8, ClockRate: 90000,
	}, "screen", "android")
	if err != nil {
		t.Fatal(err)
	}
	answer, err := gatherAnswer(ctx, publisher, track, viewer.LocalDescription().SDP)
	if err != nil {
		t.Fatal(err)
	}
	if (playoutID(publisher) != 0) != supported || strings.Contains(answer.SDP, playoutURI) != supported {
		t.Fatalf("unexpected playout hint negotiation: id=%d", playoutID(publisher))
	}
	for _, ip := range []string{"192.0.2.10", "198.51.100.20", "127.0.0.1"} {
		if !strings.Contains(answer.SDP, " "+ip+" "+strconv.Itoa(port)+" typ host") {
			t.Errorf("missing UDP candidate for %s:%d in %s", ip, port, answer.SDP)
		}
	}
	if err := viewer.SetRemoteDescription(*answer); err != nil {
		t.Fatal(err)
	}
	select {
	case <-connected:
	case <-ctx.Done():
		t.Fatal("ICE connection did not establish")
	}
}
