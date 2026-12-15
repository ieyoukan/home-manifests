package main

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"log"
	"net"
	"net/http"
	"os"
	"os/exec"
	"strconv"
	"strings"
	"sync"
	"time"

	"github.com/pion/rtp"
	"github.com/pion/webrtc/v4"
)

const (
	controlAddress = "127.0.0.1:8083"
	maxOfferSize   = 64 * 1024
	frameRate      = "36"
	playoutURI     = "http://www.webrtc.org/experiments/rtp-hdrext/playout-delay"
)

type offer struct {
	SDP     string  `json:"sdp"`
	Expires float64 `json:"expires"`
}

type session struct {
	cancel context.CancelFunc
	done   <-chan struct{}
}

type bridge struct {
	api     *webrtc.API
	mu      sync.Mutex
	current *session
}

func main() {
	port, err := strconv.Atoi(os.Getenv("WEBRTC_PORT"))
	if err != nil || port < 1 || port > 65535 {
		log.Fatal("WEBRTC_PORT must be a UDP port")
	}
	socket, err := net.ListenUDP("udp4", &net.UDPAddr{Port: port})
	if err != nil {
		log.Fatal(err)
	}
	defer socket.Close()

	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	publicIP := publicAddress(ctx, os.Getenv("WEBRTC_PUBLIC_HOST"))
	cancel()
	if os.Getenv("WEBRTC_PUBLIC_HOST") != "" && publicIP == nil {
		log.Print("Public WebRTC address could not be resolved; LAN candidates are available")
	}

	api, err := newAPI(socket, net.ParseIP(os.Getenv("WEBRTC_NODE_IP")), publicIP)
	if err != nil {
		log.Fatal(err)
	}
	server := &bridge{api: api}
	mux := http.NewServeMux()
	mux.HandleFunc("POST /offer", server.answer)
	mux.HandleFunc("POST /stop", server.stop)
	log.Printf("WebRTC listening on UDP %d", port)
	log.Fatal((&http.Server{
		Addr: controlAddress, Handler: mux,
		ReadHeaderTimeout: 2 * time.Second,
		ReadTimeout:       4 * time.Second,
		WriteTimeout:      6 * time.Second,
	}).ListenAndServe())
}

func publicAddress(ctx context.Context, host string) net.IP {
	if host == "" {
		return nil
	}
	if host == "auto" {
		request, err := http.NewRequestWithContext(ctx, http.MethodGet, "https://api.ipify.org", nil)
		if err != nil {
			return nil
		}
		response, err := http.DefaultClient.Do(request)
		if err != nil {
			return nil
		}
		defer response.Body.Close()
		if response.StatusCode != http.StatusOK {
			return nil
		}
		body, err := io.ReadAll(io.LimitReader(response.Body, 64))
		if err != nil {
			return nil
		}
		host = strings.TrimSpace(string(body))
	}
	addresses, err := net.DefaultResolver.LookupIP(ctx, "ip4", host)
	if err != nil || len(addresses) == 0 || !addresses[0].IsGlobalUnicast() || addresses[0].IsPrivate() {
		return nil
	}
	return addresses[0]
}

func newAPI(socket *net.UDPConn, advertised ...net.IP) (*webrtc.API, error) {
	settings := webrtc.SettingEngine{}
	settings.SetLite(true)
	settings.SetNetworkTypes([]webrtc.NetworkType{webrtc.NetworkTypeUDP4})
	settings.SetIncludeLoopbackCandidate(socket.LocalAddr().(*net.UDPAddr).IP.IsLoopback())
	settings.SetICEUDPMux(webrtc.NewICEUDPMux(nil, socket))
	var addresses []string
	for _, address := range advertised {
		if ip := address.To4(); ip != nil {
			addresses = append(addresses, ip.String())
		}
	}
	if len(addresses) != 0 {
		err := settings.SetICEAddressRewriteRules(webrtc.ICEAddressRewriteRule{
			External: addresses, AsCandidateType: webrtc.ICECandidateTypeHost,
			Mode: webrtc.ICEAddressRewriteAppend,
		})
		if err != nil {
			return nil, err
		}
	}
	media := &webrtc.MediaEngine{}
	if err := media.RegisterDefaultCodecs(); err != nil {
		return nil, err
	}
	if err := media.RegisterHeaderExtension(webrtc.RTPHeaderExtensionCapability{URI: playoutURI}, webrtc.RTPCodecTypeVideo); err != nil {
		return nil, err
	}
	return webrtc.NewAPI(webrtc.WithSettingEngine(settings), webrtc.WithMediaEngine(media)), nil
}

func (b *bridge) closeSession() {
	if b.current != nil {
		b.current.cancel()
		<-b.current.done
		b.current = nil
	}
}

func (b *bridge) stop(w http.ResponseWriter, _ *http.Request) {
	b.mu.Lock()
	defer b.mu.Unlock()
	b.closeSession()
	w.WriteHeader(http.StatusNoContent)
}

func (b *bridge) answer(w http.ResponseWriter, r *http.Request) {
	var request offer
	body := http.MaxBytesReader(w, r.Body, maxOfferSize)
	if err := json.NewDecoder(body).Decode(&request); err != nil || request.SDP == "" {
		http.Error(w, "Invalid WebRTC offer", http.StatusBadRequest)
		return
	}
	expiry := time.UnixMilli(int64(request.Expires * 1000))
	if remaining := time.Until(expiry); remaining <= 0 || remaining > 15*time.Minute {
		http.Error(w, "Reservation has expired", http.StatusForbidden)
		return
	}

	b.mu.Lock()
	defer b.mu.Unlock()
	b.closeSession()
	answer, active, err := b.negotiate(r.Context(), request.SDP, expiry)
	if err != nil {
		log.Printf("WebRTC offer failed: %v", err)
		http.Error(w, "WebRTC offer could not be accepted", http.StatusBadRequest)
		return
	}
	b.current = active
	w.Header().Set("Content-Type", "application/json")
	if err := json.NewEncoder(w).Encode(answer); err != nil {
		b.closeSession()
	}
}

func (b *bridge) negotiate(requestCtx context.Context, sdp string, expiry time.Time) (*webrtc.SessionDescription, *session, error) {
	peer, err := b.api.NewPeerConnection(webrtc.Configuration{})
	if err != nil {
		return nil, nil, err
	}
	ctx, cancel := context.WithDeadline(context.Background(), expiry)
	done := make(chan struct{})
	connected := make(chan struct{})
	input := make(chan []byte, 96)
	var connectedOnce, channelOnce, cameraOnce sync.Once
	var camera *webcam
	if path := os.Getenv("LAB_WEBCAM_FRAME"); path != "" {
		camera = &webcam{path: path}
	}

	peer.OnConnectionStateChange(func(state webrtc.PeerConnectionState) {
		switch state {
		case webrtc.PeerConnectionStateConnected:
			connectedOnce.Do(func() { close(connected) })
		case webrtc.PeerConnectionStateFailed, webrtc.PeerConnectionStateClosed:
			cancel()
		}
	})
	peer.OnDataChannel(func(channel *webrtc.DataChannel) {
		if channel.Label() == "camera" && camera != nil {
			accepted := false
			cameraOnce.Do(func() { accepted = true })
			if accepted {
				camera.attach(channel)
			} else {
				_ = channel.Close()
			}
			return
		}
		if channel.Label() != "input" {
			_ = channel.Close()
			return
		}
		accepted := false
		channelOnce.Do(func() { accepted = true })
		if !accepted {
			_ = channel.Close()
			return
		}
		channel.OnMessage(func(message webrtc.DataChannelMessage) {
			if !message.IsString || len(message.Data) > 256 {
				return
			}
			select {
			case input <- message.Data:
			case <-ctx.Done():
			default:
				cancel()
			}
		})
	})

	video, err := webrtc.NewTrackLocalStaticRTP(webrtc.RTPCodecCapability{
		MimeType: webrtc.MimeTypeVP8, ClockRate: 90000,
	}, "screen", "android")
	if err != nil {
		cancel()
		_ = peer.Close()
		return nil, nil, err
	}
	go func() {
		defer close(done)
		defer cancel()
		if camera != nil {
			defer camera.close()
		}
		select {
		case <-connected:
			runSession(ctx, cancel, peer, video, input)
		case <-ctx.Done():
			_ = peer.Close()
		case <-time.After(30 * time.Second):
			_ = peer.Close()
		}
	}()

	active := &session{cancel: cancel, done: done}
	answer, err := gatherAnswer(requestCtx, peer, video, sdp)
	if err != nil {
		active.cancel()
		<-active.done
		return nil, nil, err
	}
	return answer, active, nil
}

func gatherAnswer(ctx context.Context, peer *webrtc.PeerConnection, video *webrtc.TrackLocalStaticRTP, sdp string) (*webrtc.SessionDescription, error) {
	if err := peer.SetRemoteDescription(webrtc.SessionDescription{Type: webrtc.SDPTypeOffer, SDP: sdp}); err != nil {
		return nil, err
	}
	sender, err := peer.AddTrack(video)
	if err != nil {
		return nil, err
	}
	go func() {
		packet := make([]byte, 1500)
		for {
			if _, _, err := sender.Read(packet); err != nil {
				return
			}
		}
	}()
	answer, err := peer.CreateAnswer(nil)
	if err != nil {
		return nil, err
	}
	gathered := webrtc.GatheringCompletePromise(peer)
	if err := peer.SetLocalDescription(answer); err != nil {
		return nil, err
	}
	ctx, cancel := context.WithTimeout(ctx, 3*time.Second)
	defer cancel()
	select {
	case <-gathered:
		return peer.LocalDescription(), nil
	case <-ctx.Done():
		return nil, ctx.Err()
	}
}

func runSession(ctx context.Context, cancel context.CancelFunc, peer *webrtc.PeerConnection, video *webrtc.TrackLocalStaticRTP, input <-chan []byte) {
	var running sync.WaitGroup
	running.Go(func() {
		if err := streamScreen(ctx, video, playoutID(peer)); err != nil && ctx.Err() == nil {
			log.Printf("Screen stream stopped: %v", err)
		}
		cancel()
	})
	running.Go(func() {
		if err := sendInput(ctx, input); err != nil && ctx.Err() == nil {
			log.Printf("Input stopped: %v", err)
		}
		cancel()
	})
	<-ctx.Done()
	_ = peer.Close()
	running.Wait()
}

// Only send the hint when the viewer negotiated it. IDs vary by browser.
func playoutID(peer *webrtc.PeerConnection) uint8 {
	for _, sender := range peer.GetSenders() {
		for _, ext := range sender.GetParameters().HeaderExtensions {
			if ext.URI == playoutURI && ext.ID > 0 && ext.ID < 15 {
				return uint8(ext.ID)
			}
		}
	}
	return 0
}

func streamScreen(ctx context.Context, track *webrtc.TrackLocalStaticRTP, delayID uint8) error {
	listener, err := net.ListenUDP("udp4", &net.UDPAddr{IP: net.IPv4(127, 0, 0, 1)})
	if err != nil {
		return err
	}
	defer listener.Close()

	display := os.Getenv("DISPLAY")
	size := os.Getenv("SCREEN_WIDTH") + "x" + os.Getenv("SCREEN_HEIGHT")
	output := fmt.Sprintf("rtp://%s?pkt_size=1200", listener.LocalAddr())
	// Ask for immediate playout of interactive video.
	delay, err := (rtp.PlayoutDelayExtension{MinDelay: 0, MaxDelay: 0}).Marshal()
	if err != nil {
		return err
	}
	encoder := exec.CommandContext(ctx, "ffmpeg", "-nostdin", "-loglevel", "error",
		"-filter_threads", "1", "-f", "x11grab", "-draw_mouse", "0",
		"-framerate", frameRate, "-video_size", size, "-i", display,
		"-an", "-c:v", "libvpx", "-pix_fmt", "yuv420p", "-deadline", "realtime",
		"-cpu-used", "8", "-threads", "2", "-lag-in-frames", "0", "-g", frameRate,
		"-b:v", "1600k", "-maxrate", "1900k", "-bufsize", "450k",
		"-flush_packets", "1", "-f", "rtp", "-payload_type", "96", output,
	)
	encoder.Stderr = os.Stderr
	if err := encoder.Start(); err != nil {
		return err
	}
	exited := make(chan error, 1)
	go func() {
		exited <- encoder.Wait()
		_ = listener.Close()
	}()
	defer func() {
		_ = encoder.Process.Kill()
		<-exited
	}()

	buffer := make([]byte, 1500)
	for {
		count, _, err := listener.ReadFromUDP(buffer)
		if err != nil {
			return err
		}
		packet := &rtp.Packet{}
		if err := packet.Unmarshal(buffer[:count]); err == nil {
			if delayID != 0 {
				if err := packet.SetExtension(delayID, delay); err != nil {
					return err
				}
			}
			if err := track.WriteRTP(packet); err != nil && !errors.Is(err, io.ErrClosedPipe) {
				return err
			}
		}
	}
}

func sendInput(ctx context.Context, input <-chan []byte) error {
	process := exec.Command("python3", "/opt/android-lab/rtc_input.py")
	process.Stderr = os.Stderr
	pipe, err := process.StdinPipe()
	if err != nil {
		return err
	}
	if err := process.Start(); err != nil {
		_ = pipe.Close()
		return err
	}
	defer func() {
		_ = pipe.Close()
		_ = process.Wait()
	}()
	for {
		select {
		case <-ctx.Done():
			return nil
		case message := <-input:
			if _, err := pipe.Write(append(message, '\n')); err != nil {
				return err
			}
		}
	}
}
