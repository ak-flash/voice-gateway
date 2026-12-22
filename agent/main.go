package main

import (
	"encoding/json"
	"flag"
	"log"
	"os"
	"os/signal"
	"sync"
	"sync/atomic"
	"syscall"
	"time"

	"github.com/gorilla/websocket"
)

const (
	frameMic    byte = 0x01
	frameVoice  byte = 0x02
	frameMusic  byte = 0x03
	frameMicRef byte = 0x04
	wsReadTimeout    = 35 * time.Second
)

type ctrlMsg struct {
	Type   string       `json:"type"`
	State  string       `json:"state,omitempty"`
	Target float64      `json:"target,omitempty"`
	Delta  int          `json:"delta,omitempty"`
	Set    int          `json:"set,omitempty"`
	Button *ButtonEvent `json:"button,omitempty"`
	Device string       `json:"device,omitempty"`
	Muted  bool         `json:"muted,omitempty"`
}

type wsClient struct {
	mu   sync.Mutex
	conn *websocket.Conn
}

func (w *wsClient) setConn(c *websocket.Conn) {
	w.mu.Lock()
	w.conn = c
	w.mu.Unlock()
}

func (w *wsClient) sendBinary(tag byte, payload []byte) error {
	w.mu.Lock()
	c := w.conn
	if c == nil {
		w.mu.Unlock()
		return nil
	}
	pkt := make([]byte, 1+len(payload))
	pkt[0] = tag
	copy(pkt[1:], payload)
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
	serverURL := flag.String("server", "ws://192.168.1.100:8765/ws", "WebSocket URL of Python brain server")
	initVol := flag.Int("vol", 45, "Initial master volume percentage")
	captureDev := flag.String("capture", "mics_loopback", "PulseAudio capture source: mics_loopback (3ch) or speex (1ch)")
	ledTest := flag.Bool("led-test", false, "Cycle LED animations locally and exit")
	flag.Parse()

	led := NewLEDController()
	defer led.Close()

	if *ledTest {
		runLEDTest(led)
		return
	}

	audio := NewAudioEngine(*initVol)
	defer audio.Close()

	var micMuted atomic.Bool
	var hwMuted atomic.Bool
	hwMuted.Store(IsMicHardwareMuted())
	if hwMuted.Load() {
		log.Printf("[input] hardware mic switch is MUTED (SW_MICROPHONE_INSERT=0)")
		led.SetState("muted")
	}
	ws := &wsClient{}

	capChannels := 1
	capTag := frameMic
	if *captureDev == "mics_loopback" {
		capChannels = 3
		capTag = frameMicRef
	}
	audio.StartCapture(*captureDev, capChannels, func(pcm []byte) {
		if micMuted.Load() {
			return
		}
		if err := ws.sendBinary(capTag, pcm); err != nil {
			log.Printf("[ws] sendBinary err (closing): %v", err)
		}
	})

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

	sigCh := make(chan os.Signal, 1)
	signal.Notify(sigCh, syscall.SIGINT, syscall.SIGTERM)

	go func() {
		<-sigCh
		log.Printf("[main] shutting down...")
		led.Close()
		audio.Close()
		os.Exit(0)
	}()

	for {
		log.Printf("[ws] connecting to %s ...", *serverURL)
		led.SetState("thinking")
		conn, _, err := websocket.DefaultDialer.Dial(*serverURL, nil)
		if err != nil {
			log.Printf("[ws] dial error: %v (retry in 2s)", err)
			led.SetState("error")
			time.Sleep(2 * time.Second)
			continue
		}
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
		_ = ws.sendJSON(ctrlMsg{Type: "hello", Device: "xiaomi-as09a", Muted: hwMuted.Load() || micMuted.Load()})
		log.Printf("[ws] connected (capture=%s ch=%d)", *captureDev, capChannels)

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
				}
			}
		}

		ws.setConn(nil)
		_ = conn.Close()
		audio.ClearVoice()
		audio.ClearMusic()
		time.Sleep(1500 * time.Millisecond)
	}
}
