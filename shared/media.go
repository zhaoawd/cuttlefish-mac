package main

import (
	"context"
	"crypto/sha256"
	"crypto/tls"
	"encoding/json"
	"errors"
	"fmt"
	"log"
	"net"
	"sync"
	"sync/atomic"
	"time"

	"github.com/gorilla/websocket"
	"github.com/pion/interceptor"
	"github.com/pion/rtcp"
	"github.com/pion/webrtc/v4"
)

// The device connection stays private to the gateway. Every viewer gets a new peer.
type mediaSource struct {
	created      time.Time
	offerAfter   time.Time
	up           *webrtc.PeerConnection
	input        *webrtc.DataChannel
	control      atomic.Pointer[webrtc.DataChannel]
	ctx          context.Context
	cancel       context.CancelFunc
	tracks       map[webrtc.RTPCodecType]*webrtc.TrackLocalStaticRTP
	videoSSRC    atomic.Uint32
	videoPackets atomic.Uint64
	signalState  atomic.Value
	started      sync.Once
	viewerReady  chan struct{}
	viewerOnce   sync.Once
}
type mediaSession struct {
	*mediaSource
	down         *webrtc.PeerConnection
	reused       bool
	lastRefresh  time.Time
	cancelViewer context.CancelFunc
	keys         map[string]bool
	touching     bool
	lastX, lastY int
}

func (m *mediaSession) closeViewer() {
	if m.cancelViewer != nil {
		m.cancelViewer()
	}
	if m.down != nil {
		m.down.Close()
	}
}
func (m *mediaSession) releasePendingInput() {
	if m.input == nil || m.input.ReadyState() != webrtc.DataChannelStateOpen {
		return
	}
	if m.touching {
		evt, _ := json.Marshal(map[string]any{
			"type": "multi-touch", "id": []int{0}, "x": []int{m.lastX}, "y": []int{m.lastY},
			"down": 0, "device_label": "display_0",
		})
		_ = m.input.SendText(string(evt))
		m.touching = false
	}
	for key := range m.keys {
		evt, _ := json.Marshal(map[string]string{"type": "keyboard", "keycode": key, "event_type": "keyup"})
		_ = m.input.SendText(string(evt))
		delete(m.keys, key)
	}
}
func (source *mediaSource) close() {
	if source.cancel != nil {
		source.cancel()
	}
	if source.up != nil {
		source.up.Close()
	}
}
func (source *mediaSource) keyframe() {
	if ssrc := source.videoSSRC.Load(); ssrc != 0 {
		source.up.WriteRTCP([]rtcp.Packet{&rtcp.PictureLossIndication{MediaSSRC: ssrc}})
	}
}

// The stock CVD client requests the current display after a viewer attaches.
func (source *mediaSource) refreshDisplay() {
	source.keyframe()
	channel := source.control.Load()
	if channel != nil && channel.ReadyState() == webrtc.DataChannelStateOpen {
		if err := channel.SendText(`{"command":"display","refresh_display":0}`); err != nil {
			log.Printf("device display refresh: %v", err)
		}
	}
}

func mediaAPI(settings webrtc.SettingEngine) (*webrtc.API, error) {
	engine := &webrtc.MediaEngine{}
	codecs := []webrtc.RTPCodecParameters{
		{RTPCodecCapability: webrtc.RTPCodecCapability{MimeType: webrtc.MimeTypeVP8, ClockRate: 90000, RTCPFeedback: []webrtc.RTCPFeedback{{Type: "nack"}, {Type: "nack", Parameter: "pli"}}}, PayloadType: 96},
		{RTPCodecCapability: webrtc.RTPCodecCapability{MimeType: webrtc.MimeTypeOpus, ClockRate: 48000, Channels: 2, SDPFmtpLine: "minptime=10;useinbandfec=1"}, PayloadType: 111},
	}
	for _, c := range codecs {
		kind := webrtc.RTPCodecTypeAudio
		if c.MimeType == webrtc.MimeTypeVP8 {
			kind = webrtc.RTPCodecTypeVideo
		}
		if err := engine.RegisterCodec(c, kind); err != nil {
			return nil, err
		}
	}
	registry := &interceptor.Registry{}
	if err := webrtc.RegisterDefaultInterceptors(engine, registry); err != nil {
		return nil, err
	}
	return webrtc.NewAPI(webrtc.WithSettingEngine(settings), webrtc.WithMediaEngine(engine), webrtc.WithInterceptorRegistry(registry)), nil
}

func (s *server) newSource() (*mediaSource, error) {
	up, err := s.up.NewPeerConnection(webrtc.Configuration{})
	if err != nil {
		return nil, err
	}
	ctx, cancel := context.WithCancel(context.Background())
	m := &mediaSource{created: time.Now(), offerAfter: s.nextColdOffer, up: up, ctx: ctx, cancel: cancel, viewerReady: make(chan struct{}), tracks: make(map[webrtc.RTPCodecType]*webrtc.TrackLocalStaticRTP)}
	up.OnDataChannel(func(channel *webrtc.DataChannel) {
		if channel.Label() == "device-control" {
			m.control.Store(channel)
			channel.OnOpen(m.refreshDisplay)
		}
	})
	m.input, err = up.CreateDataChannel("input-channel", nil)
	if err != nil {
		m.close()
		return nil, err
	}
	for _, kind := range []webrtc.RTPCodecType{webrtc.RTPCodecTypeVideo, webrtc.RTPCodecTypeAudio} {
		codec := webrtc.RTPCodecCapability{MimeType: webrtc.MimeTypeVP8, ClockRate: 90000}
		if kind == webrtc.RTPCodecTypeAudio {
			codec = webrtc.RTPCodecCapability{MimeType: webrtc.MimeTypeOpus, ClockRate: 48000, Channels: 2}
		}
		track, err := webrtc.NewTrackLocalStaticRTP(codec, kind.String(), "phone")
		if err != nil {
			m.close()
			return nil, err
		}
		m.tracks[kind] = track
	}
	up.OnTrack(func(remote *webrtc.TrackRemote, _ *webrtc.RTPReceiver) {
		track := m.tracks[remote.Kind()]
		if track == nil {
			return
		}
		if remote.Kind() == webrtc.RTPCodecTypeVideo {
			m.videoSSRC.Store(uint32(remote.SSRC()))
			// A new viewer needs a keyframe even if the Android screen is static.
			go func() {
				t := time.NewTicker(time.Second)
				defer t.Stop()
				for i := 0; i < 5; i++ {
					select {
					case <-ctx.Done():
						return
					case <-t.C:
						up.WriteRTCP([]rtcp.Packet{&rtcp.PictureLossIndication{MediaSSRC: uint32(remote.SSRC())}})
					}
				}
			}()
		}
		for {
			packet, _, err := remote.ReadRTP()
			if err != nil {
				return
			}
			if remote.Kind() == webrtc.RTPCodecTypeVideo {
				m.videoPackets.Add(1)
			}
			packet.Extension = false
			packet.Extensions = nil
			packet.ExtensionProfile = 0
			// A viewer can detach while a packet is being written. Keep reading for the next viewer.
			if err := track.WriteRTP(packet); err != nil && ctx.Err() != nil {
				return
			}
		}
	})
	return m, nil
}

func (s *server) newMedia() (*mediaSession, context.Context, error) {
	source := s.idleSource
	s.idleSource = nil
	if source != nil && source.up.ConnectionState() != webrtc.PeerConnectionStateConnected {
		source.close()
		source = nil
	}
	reused := source != nil
	log.Printf("device media attached reused=%t", reused)
	var err error
	if source == nil {
		source, err = s.newSource()
		if err != nil {
			return nil, nil, err
		}
	}
	down, err := s.down.NewPeerConnection(webrtc.Configuration{})
	if err != nil {
		source.close()
		return nil, nil, err
	}
	ctx, cancel := context.WithCancel(source.ctx)
	m := &mediaSession{mediaSource: source, reused: reused, down: down, cancelViewer: cancel, keys: make(map[string]bool)}
	for _, kind := range []webrtc.RTPCodecType{webrtc.RTPCodecTypeVideo, webrtc.RTPCodecTypeAudio} {
		sender, err := down.AddTrack(source.tracks[kind])
		if err != nil {
			m.closeViewer()
			source.close()
			return nil, nil, err
		}
		go func() {
			for {
				packets, _, err := sender.ReadRTCP()
				if err != nil {
					return
				}
				if kind != webrtc.RTPCodecTypeVideo {
					continue
				}
				for _, p := range packets {
					switch p.(type) {
					case *rtcp.PictureLossIndication, *rtcp.FullIntraRequest:
						source.keyframe()
					}
				}
			}
		}()
	}
	return m, ctx, nil
}

// Called under the server lock after revoking access to the viewer.
// Pending input or an unhealthy source always ends the device connection.
func (s *server) retireMedia(m *mediaSession, reuse bool) {
	m.closeViewer()
	buffered := uint64(0)
	inputState := webrtc.DataChannelStateClosed
	if m.input != nil {
		buffered = m.input.BufferedAmount()
		inputState = m.input.ReadyState()
	}
	held := m.touching || len(m.keys) > 0
	pendingInput := held || buffered != 0
	if pendingInput {
		m.releasePendingInput()
		cooldown := 20 * time.Second
		if s.sourceGrace > 0 && s.sourceGrace < cooldown {
			cooldown = s.sourceGrace
		}
		// Allow the short-lived CVD peer to finish teardown before asking for another offer.
		if until := m.created.Add(cooldown); until.After(s.nextColdOffer) {
			s.nextColdOffer = until
		}
	}
	upState := webrtc.PeerConnectionStateClosed
	if m.up != nil {
		upState = m.up.ConnectionState()
	}
	if !reuse || s.sourceGrace <= 0 || pendingInput ||
		upState != webrtc.PeerConnectionStateConnected || inputState != webrtc.DataChannelStateOpen || m.videoPackets.Load() == 0 {
		log.Printf("device media closed state=%s input=%s packets=%d held=%t buffered=%d", upState, inputState, m.videoPackets.Load(), held, buffered)
		m.mediaSource.close()
		return
	}
	source := m.mediaSource
	log.Printf("device media waiting grace=%s", s.sourceGrace)
	s.idleSource = source
	s.idleGeneration++
	generation := s.idleGeneration
	time.AfterFunc(s.sourceGrace, func() {
		s.mu.Lock()
		defer s.mu.Unlock()
		if s.idleSource == source && s.idleGeneration == generation {
			s.idleSource = nil
			source.close()
		}
	})
}

func (m *mediaSession) answer(ctx context.Context, offer string) (string, error) {
	if err := m.down.SetRemoteDescription(webrtc.SessionDescription{Type: webrtc.SDPTypeOffer, SDP: offer}); err != nil {
		return "", err
	}
	answer, err := m.down.CreateAnswer(nil)
	if err != nil {
		return "", err
	}
	done := webrtc.GatheringCompletePromise(m.down)
	if err = m.down.SetLocalDescription(answer); err != nil {
		return "", err
	}
	select {
	case <-done:
		return m.down.LocalDescription().SDP, nil
	case <-ctx.Done():
		return "", ctx.Err()
	case <-time.After(12 * time.Second):
		return "", errors.New("ICE gathering timed out")
	}
}

type signalPayload struct {
	Type       string `json:"type"`
	SDP        string `json:"sdp"`
	Candidate  string `json:"candidate"`
	Mid        string `json:"mid"`
	MLineIndex uint16 `json:"mLineIndex"`
}

func (s *server) upstreamTarget() (string, int) {
	if !s.explicitCVD && s.runDir != "" {
		if _, cvdID, port, err := resolveCVDTarget(s.runDir, s.deviceName, "", 0); err == nil {
			return cvdID, port
		}
	}
	cvdID := s.cvdID
	if cvdID == "" {
		cvdID = "cvd-1"
	}
	port := s.cvdWebRTCPort
	if port <= 0 {
		port = 8443
	}
	return cvdID, port
}
func (s *server) connectCVD(ctx context.Context, m *mediaSource) error {
	// Wait for downstream DTLS before requesting the upstream video keyframe.
	select {
	case <-ctx.Done():
		return ctx.Err()
	case <-time.After(15 * time.Second):
		return errors.New("浏览器媒体连接超时")
	case <-m.viewerReady:
	}
	if delay := time.Until(m.offerAfter); delay > 0 {
		m.signalState.Store("wait for previous CVD session")
		timer := time.NewTimer(delay)
		defer timer.Stop()
		select {
		case <-ctx.Done():
			return ctx.Err()
		case <-timer.C:
		}
	}
	m.signalState.Store("dial CVD")
	cfg := &tls.Config{MinVersion: tls.VersionTLS12, InsecureSkipVerify: true, VerifyConnection: func(st tls.ConnectionState) error {
		if len(st.PeerCertificates) == 0 || sha256.Sum256(st.PeerCertificates[0].Raw) != s.pin {
			return errors.New("CVD certificate mismatch")
		}
		return nil
	}}
	deviceID, sigPort := s.upstreamTarget()
	dial := websocket.Dialer{TLSClientConfig: cfg, HandshakeTimeout: 6 * time.Second, NetDialContext: (&net.Dialer{Timeout: 5 * time.Second}).DialContext}
	ws, _, err := dial.DialContext(ctx, fmt.Sprintf("wss://127.0.0.1:%d/connect_client", sigPort), nil)
	if err != nil {
		return err
	}
	defer ws.Close()
	stop := context.AfterFunc(ctx, func() {
		ws.WriteControl(websocket.CloseMessage, websocket.FormatCloseMessage(websocket.CloseNormalClosure, ""), time.Now().Add(time.Second))
		ws.Close()
	})
	defer stop()
	ws.SetReadLimit(1 << 20)
	ws.SetReadDeadline(time.Now().Add(45 * time.Second))
	write := func(msg any) error { ws.SetWriteDeadline(time.Now().Add(5 * time.Second)); return ws.WriteJSON(msg) }
	forward := func(msg any) error { return write(map[string]any{"message_type": "forward", "payload": msg}) }
	m.signalState.Store("wait device info")
	if err = write(map[string]string{"message_type": "connect", "device_id": deviceID}); err != nil {
		return err
	}
	var pending []webrtc.ICECandidateInit
	for {
		var msg struct {
			Type    string          `json:"message_type"`
			Error   string          `json:"error"`
			Payload json.RawMessage `json:"payload"`
		}
		if err = ws.ReadJSON(&msg); err != nil {
			return err
		}
		if msg.Error != "" {
			return errors.New(msg.Error)
		}
		switch msg.Type {
		case "device_info":
			m.signalState.Store("wait CVD offer")
			err = forward(map[string]any{"type": "request-offer", "ice_servers": []string{}})
		case "device_msg":
			var body signalPayload
			if err = json.Unmarshal(msg.Payload, &body); err != nil {
				return err
			}
			switch body.Type {
			case "offer":
				ws.SetReadDeadline(time.Time{})
				m.signalState.Store("set upstream offer")
				if err = m.up.SetRemoteDescription(webrtc.SessionDescription{Type: webrtc.SDPTypeOffer, SDP: body.SDP}); err != nil {
					return err
				}
				for _, c := range pending {
					if err = m.up.AddICECandidate(c); err != nil {
						return err
					}
				}
				pending = nil
				m.signalState.Store("create upstream answer")
				answer, e := m.up.CreateAnswer(nil)
				if e != nil {
					return e
				}
				done := webrtc.GatheringCompletePromise(m.up)
				if err = m.up.SetLocalDescription(answer); err != nil {
					return err
				}
				select {
				case <-ctx.Done():
					return ctx.Err()
				case <-done:
				case <-time.After(12 * time.Second):
					return fmt.Errorf("CVD ICE timeout")
				}
				m.signalState.Store("send upstream answer")
				err = forward(map[string]string{"type": "answer", "sdp": m.up.LocalDescription().SDP})
				if err == nil {
					m.signalState.Store("CVD signaling active")
				}
			case "ice-candidate":
				c := webrtc.ICECandidateInit{Candidate: body.Candidate, SDPMid: &body.Mid, SDPMLineIndex: &body.MLineIndex}
				if m.up.RemoteDescription() == nil {
					pending = append(pending, c)
				} else {
					err = m.up.AddICECandidate(c)
				}
			case "error":
				return errors.New("CVD negotiation failed")
			}
		}
		if err != nil {
			return err
		}
	}
}
