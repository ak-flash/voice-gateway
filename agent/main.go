package main

import (
	"encoding/binary"
	"encoding/json"
	"flag"
	"log"
	"math"
	"net/http"
	"os"
	"os/signal"
	"sync"
	"sync/atomic"
	"syscall"
	"time"

	"github.com/gorilla/websocket"
)

const (
	frameMic            byte = 0x01
	frameVoice          byte = 0x02
	frameMusic          byte = 0x03
	frameMicRef         byte = 0x04
	wsMagic             byte = 0x56
	wsVersion           byte = 0x01
	wsHeaderLen              = 11
	wsReadTimeout            = 30 * time.Second
	heartbeatPeriod          = 10 * time.Second
	maxReconnectBackoff      = 15 * time.Second
)

type ctrlMsg struct {
	Type     string       `json:"type"`
	State    string       `json:"state,omitempty"`
	Target   float64      `json:"target,omitempty"`
	Delta    int          `json:"delta,omitempty"`
	Set      int          `json:"set,omitempty"`
	Button   *ButtonEvent `json:"button,omitempty"`
	Device   string       `json:"device,omitempty"`
	Muted    bool         `json:"muted,omitempty"`
	Protocol int          `json:"protocol,omitempty"`
	Rate     int          `json:"rate,omitempty"`
	Channels int          `json:"channels,omitempty"`
	FrameMs  int          `json:"frame_ms,omitempty"`
	Epoch    uint64       `json:"epoch,omitempty"`
	Seq      int64        `json:"seq,omitempty"`
}

// buildAudioPacket builds WS v1 binary frame: magic|version|tag|seq u32 BE|ts_ms u32 BE|payload.
func buildAudioPacket(tag byte, seq, tsMs uint32, payload []byte) []byte {
	pkt := make([]byte, wsHeaderLen+len(payload))
	pkt[0] = wsMagic
	pkt[1] = wsVersion
	pkt[2] = tag
	binary.BigEndian.PutUint32(pkt[3:7], seq)
	binary.BigEndian.PutUint32(pkt[7:11], tsMs)
	copy(pkt[wsHeaderLen:], payload)
	return pkt
}

type wsClient struct {
	mu   sync.Mutex
	conn *websocket.Conn
	seq  atomic.Uint32
}

func (w *wsClient) setConn(c *websocket.Conn) {
	w.mu.Lock()
	w.conn = c
	w.mu.Unlock()
}

func (w *wsClient) sendBinary(tag byte, payload []byte) error {
	seq := w.seq.Add(1)
	tsMs := uint32(time.Now().UnixMilli())
	return w.sendPacket(buildAudioPacket(tag, seq, tsMs, payload))
}

func (w *wsClient) isConnected() bool {
	w.mu.Lock()
	defer w.mu.Unlock()
	return w.conn != nil
}

func (w *wsClient) sendPacket(pkt []byte) error {
	w.mu.Lock()
	c := w.conn
	if c == nil {
		w.mu.Unlock()
		return nil
	}
	_ = c.SetWriteDeadline(time.Now().Add(2 * time.Second))
	err := c.WriteMessage(websocket.BinaryMessage, pkt)
	if err != nil {
		w.conn = nil
	}
	w.mu.Unlock()
	if err != nil {
		_ = c.Close()
	}
	return err
}

func (w *wsClient) close() {
	w.mu.Lock()
	c := w.conn
	w.conn = nil
	w.mu.Unlock()
	if c != nil {
		_ = c.Close()
	}
}

func (w *wsClient) sendJSON(v any) error {
	w.mu.Lock()
	c := w.conn
	if c == nil {
		w.mu.Unlock()
		return nil
	}
	_ = c.SetWriteDeadline(time.Now().Add(2 * time.Second))
	err := c.WriteJSON(v)
	if err != nil {
		w.conn = nil
	}
	w.mu.Unlock()
	if err != nil {
		_ = c.Close()
	}
	return err
}

func runLEDTest(led *LEDController) {
	states := []string{"listening", "thinking", "speaking", "takt_lead", "muted", "idle"}
	for _, s := range states {
		log.Printf("[led-test] state=%s", s)
		led.SetState(s)
		time.Sleep(1500 * time.Millisecond)
	}
}

func main() {
	serverURL := flag.String("server", "ws://192.168.1.100:8765/ws", "WebSocket URL of voice-gateway (ws://host:8765/ws)")
	token := flag.String("token", os.Getenv("WS_TOKEN"), "WS auth token (or WS_TOKEN env)")
	initVol := flag.Int("vol", 45, "Initial master volume percentage")
	captureDev := flag.String("capture", "mics_loopback", "PulseAudio capture source: mics_loopback (3ch) or speex (1ch)")
	ledTest := flag.Bool("led-test", false, "Cycle LED animations locally and exit")
	enableButtons := flag.Bool("buttons", false, "Enable hardware buttons/mic switch handling (off by default)")
	enableLED := flag.Bool("led", false, "Enable LED ring control (off by default; does not block audio)")
	testSource := flag.Bool("test-source", false, "Send synthetic 50 ms MIC frames instead of PulseAudio capture (connection test)")
	testFrames := flag.Int("test-frames", 0, "With -test-source: stop after sending N frames (0 = until signal)")
	flag.Parse()

	var led *LEDController
	if *enableLED || *ledTest {
		led = NewLEDController()
	} else {
		led = &LEDController{state: "idle"}
	}
	defer led.Close()

	if *ledTest {
		runLEDTest(led)
		return
	}

	audio := NewAudioEngine(*initVol)
	defer audio.Close()

	ws := &wsClient{}
	audio.SetOnVoicePlayed(func(epoch uint64) {
		_ = ws.sendJSON(ctrlMsg{Type: "voice_played", Epoch: epoch})
	})

	var micMuted atomic.Bool
	var hwMuted atomic.Bool
	hwMuted.Store(IsMicHardwareMuted())
	if hwMuted.Load() {
		log.Printf("[input] hardware mic switch is MUTED (SW_MICROPHONE_INSERT=0)")
		led.SetState("muted")
	}
	capChannels := 1
	capTag := frameMic
	if *captureDev == "mics_loopback" {
		capChannels = 3
		capTag = frameMicRef
	}
	if *testSource {
		go runTestSource(ws, capTag, capChannels, *testFrames, &micMuted)
	} else {
		audio.StartCapture(*captureDev, capChannels, func(pcm []byte) {
			if micMuted.Load() {
				return
			}
			if err := ws.sendBinary(capTag, pcm); err != nil {
				log.Printf("[ws] sendBinary err (closing): %v", err)
			}
		})
	}

	if *enableButtons {
		StartInputListener(func(ev ButtonEvent) {
			log.Printf("[input] button=%s state=%s code=%d", ev.Name, ev.State, ev.Code)
			if ev.State == "down" {
				switch ev.Name {
				case "volup":
					audio.AdjustVolume(5)
				case "voldown":
					audio.AdjustVolume(-5)
				}
			} else if ev.Name == "mic_switch" {
				if ev.State == "off" {
					hwMuted.Store(true)
					led.SetState("muted")
				} else if ev.State == "on" {
					hwMuted.Store(false)
					led.SetState("idle")
				}
			}
			_ = ws.sendJSON(ctrlMsg{Type: "button", Button: &ev})
		})
	}

	sigCh := make(chan os.Signal, 1)
	signal.Notify(sigCh, syscall.SIGINT, syscall.SIGTERM)

	go func() {
		<-sigCh
		log.Printf("[main] shutting down...")
		ws.close()
		led.Close()
		audio.Close()
		os.Exit(0)
	}()

	backoff := 2 * time.Second
	headers := http.Header{}
	if *token != "" {
		headers.Set("Authorization", "Bearer "+*token)
	}
	for {
		log.Printf("[ws] connecting to %s ...", *serverURL)
		led.SetState("thinking")
		conn, _, err := websocket.DefaultDialer.Dial(*serverURL, headers)
		if err != nil {
			log.Printf("[ws] dial error: %v (retry in %s)", err, backoff)
			led.SetState("error")
			time.Sleep(backoff)
			backoff *= 2
			if backoff > maxReconnectBackoff {
				backoff = maxReconnectBackoff
			}
			continue
		}
		backoff = 2 * time.Second
		_ = conn.SetReadDeadline(time.Now().Add(wsReadTimeout))
		conn.SetPingHandler(func(appData string) error {
			_ = conn.SetReadDeadline(time.Now().Add(wsReadTimeout))
			return conn.WriteControl(websocket.PongMessage, []byte(appData), time.Now().Add(2*time.Second))
		})
		ws.setConn(conn)
		if hwMuted.Load() {
			led.SetState("muted")
		} else {
			led.SetState("idle")
		}
		_ = ws.sendJSON(ctrlMsg{
			Type:     "hello",
			Protocol: 1,
			Device:   "xiaomi-as09a",
			Rate:     16000,
			Channels: capChannels,
			FrameMs:  captureFrameMs,
			Muted:    hwMuted.Load() || micMuted.Load(),
		})
		log.Printf("[ws] connected (capture=%s ch=%d frame=%dms)", *captureDev, capChannels, captureFrameMs)

		stopHB := make(chan struct{})
		go func(c *websocket.Conn) {
			t := time.NewTicker(heartbeatPeriod)
			defer t.Stop()
			for {
				select {
				case <-stopHB:
					return
				case <-t.C:
					_ = ws.sendJSON(ctrlMsg{Type: "heartbeat", Seq: time.Now().UnixMilli()})
				}
			}
		}(conn)

		for {
			_ = conn.SetReadDeadline(time.Now().Add(wsReadTimeout))
			mtype, data, err := conn.ReadMessage()
			if err != nil {
				log.Printf("[ws] read error: %v", err)
				break
			}
			if mtype == websocket.BinaryMessage && len(data) > 1 {
				switch data[0] {
				case frameVoice:
					audio.PushVoice(data[1:])
				case frameMusic:
					audio.PushMusic(data[1:])
				}
				continue
			}
			if mtype == websocket.TextMessage {
				var msg ctrlMsg
				if err := json.Unmarshal(data, &msg); err != nil {
					continue
				}
				switch msg.Type {
				case "led":
					if hwMuted.Load() && msg.State == "idle" {
						led.SetState("muted")
					} else {
						led.SetState(msg.State)
					}
				case "clear_voice":
					audio.ClearVoice()
				case "clear_music":
					audio.ClearMusic()
				case "duck":
					audio.SetDuck(msg.Target)
				case "mute_mic":
					micMuted.Store(msg.Muted)
					if msg.Muted {
						led.SetState("muted")
					} else {
						led.SetState("idle")
					}
				case "volume":
					if msg.Set > 0 {
						audio.SetVolume(msg.Set)
					} else if msg.Delta != 0 {
						audio.AdjustVolume(msg.Delta)
					}
				case "heartbeat", "hello_ack", "error", "session_event", "assistant_reply":
					// служебные/информационные сообщения
				}
			}
		}
		close(stopHB)
		ws.setConn(nil)
		_ = conn.Close()
		audio.ClearVoice()
		audio.ClearMusic()
		time.Sleep(backoff)
	}
}


// testToneFrame builds one 50 ms 16 kHz s16le frame with a 440 Hz sine wave.
func testToneFrame(channels, seq int) []byte {
	samples := 16000 * captureFrameMs / 1000
	frame := make([]byte, samples*2*channels)
	for i := 0; i < samples; i++ {
		v := int16(1200 * math.Sin(2*math.Pi*440*float64(seq*samples+i)/16000))
		for ch := 0; ch < channels; ch++ {
			off := (i*channels + ch) * 2
			frame[off] = byte(uint16(v) & 0xff)
			frame[off+1] = byte(uint16(v) >> 8)
		}
	}
	return frame
}

func runTestSource(ws *wsClient, tag byte, channels, frames int, micMuted *atomic.Bool) {
	deadline := time.Now().Add(15 * time.Second)
	for !ws.isConnected() {
		if time.Now().After(deadline) {
			log.Printf("[test-source] no WS connection, exiting")
			os.Exit(1)
		}
		time.Sleep(20 * time.Millisecond)
	}
	log.Printf("[test-source] connected, sending synthetic frames (ch=%d tag=0x%02x frames=%d)", channels, tag, frames)
	ticker := time.NewTicker(captureFrameMs * time.Millisecond)
	defer ticker.Stop()
	sent := 0
	for range ticker.C {
		if micMuted.Load() {
			continue
		}
		if err := ws.sendBinary(tag, testToneFrame(channels, sent)); err != nil {
			log.Printf("[ws] sendBinary err: %v", err)
		}
		sent++
		if frames > 0 && sent >= frames {
			log.Printf("[test-source] sent %d frames, exiting", sent)
			time.Sleep(250 * time.Millisecond)
			ws.close()
			os.Exit(0)
		}
	}
}
