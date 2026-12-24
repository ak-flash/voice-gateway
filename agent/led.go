package main

import (
	"log"
	"math"
	"os"
	"runtime"
	"sync"
	"time"
	"unsafe"
)

const (
	aw20072DevPath   = "/dev/aw20072"
	aw20072IoctlSet  = uintptr(0xc0107a01) // _IOWR('z', 1, 16)
	aw20072IoctlGetN = uintptr(0x80047a02) // _IOR('z', 2, 4)
	ledCount         = 24
	ledBufBytes      = ledCount * 3
)

type ledMultiCtrl struct {
	Offset uint32
	Count  uint32
	Ptr    uintptr
}

// LEDController animates the 24-LED AW20072 ring via /dev/aw20072 ioctl.
type LEDController struct {
	mu    sync.Mutex
	state string
	fd    *os.File
	stop  chan struct{}
}

func NewLEDController() *LEDController {
	c := &LEDController{
		state: "idle",
		stop:  make(chan struct{}),
	}
	f, err := os.OpenFile(aw20072DevPath, os.O_RDONLY, 0)
	if err != nil {
		log.Printf("[led] open %s failed (continuing headless): %v", aw20072DevPath, err)
		return c
	}
	c.fd = f
	var n uint32
	if err := aw20072Ioctl(f.Fd(), aw20072IoctlGetN, unsafe.Pointer(&n)); err != nil {
		log.Printf("[led] ioctl get num_leds warning: %v", err)
	} else {
		log.Printf("[led] /dev/aw20072 ready (num_leds=%d)", n)
	}
	go c.loop()
	return c
}

func (c *LEDController) SetState(state string) {
	c.mu.Lock()
	if c.state != state {
		c.state = state
	}
	c.mu.Unlock()
}

func (c *LEDController) Close() {
	if c.stop != nil {
		select {
		case <-c.stop:
		default:
			close(c.stop)
		}
	}
	if c.fd != nil {
		var off [ledBufBytes]byte
		_ = c.writeFrame(&off)
		_ = c.fd.Close()
		c.fd = nil
	}
}

func (c *LEDController) writeFrame(buf *[ledBufBytes]byte) error {
	if c.fd == nil {
		return nil
	}
	req := ledMultiCtrl{
		Offset: 0,
		Count:  ledBufBytes,
		Ptr:    uintptr(unsafe.Pointer(&buf[0])),
	}
	err := aw20072Ioctl(c.fd.Fd(), aw20072IoctlSet, unsafe.Pointer(&req))
	runtime.KeepAlive(buf)
	return err
}

func (c *LEDController) loop() {
	ticker := time.NewTicker(45 * time.Millisecond)
	defer ticker.Stop()
	var tick float64
	var buf [ledBufBytes]byte

	for {
		select {
		case <-c.stop:
			return
		case <-ticker.C:
			tick += 0.16
			c.mu.Lock()
			st := c.state
			c.mu.Unlock()
			renderPattern(st, tick, &buf)
			if err := c.writeFrame(&buf); err != nil {
				log.Printf("[led] ioctl set error: %v", err)
			}
		}
	}
}

func setLED(buf *[ledBufBytes]byte, idx int, r, g, b uint8) {
	i := (idx % ledCount) * 3
	buf[i] = r
	buf[i+1] = g
	buf[i+2] = b
}

func renderPattern(state string, t float64, buf *[ledBufBytes]byte) {
	switch state {
	case "listening":
		// Rotating cyan/blue arc
		head := math.Mod(t*3.2, float64(ledCount))
		for i := 0; i < ledCount; i++ {
			d := math.Abs(float64(i) - head)
			if d > float64(ledCount)/2 {
				d = float64(ledCount) - d
			}
			k := math.Max(0.08, 1.0-d/5.5)
			setLED(buf, i, uint8(10*k), uint8(140*k), uint8(255*k))
		}
	case "thinking":
		// Soft violet-blue orbit
		head := math.Mod(t*4.2, float64(ledCount))
		for i := 0; i < ledCount; i++ {
			d := math.Abs(float64(i) - head)
			if d > float64(ledCount)/2 {
				d = float64(ledCount) - d
			}
			k := math.Max(0.05, 1.0-d/4.0)
			setLED(buf, i, uint8(140*k), uint8(40*k), uint8(255*k))
		}
	case "speaking":
		// Pulsing mint-cyan voice glow
		pulse := 0.45 + 0.55*(0.5+0.5*math.Sin(t*2.4))
		for i := 0; i < ledCount; i++ {
			wave := 0.7 + 0.3*math.Sin(t*1.5+float64(i)*0.5)
			k := pulse * wave
			setLED(buf, i, uint8(20*k), uint8(210*k), uint8(230*k))
		}
	case "takt_lead":
		// Bright amber/emerald alert pulse for incoming Takt lead
		blink := 0.35 + 0.65*(0.5+0.5*math.Sin(t*4.5))
		for i := 0; i < ledCount; i++ {
			if i%2 == 0 {
				setLED(buf, i, uint8(255*blink), uint8(140*blink), 0)
			} else {
				setLED(buf, i, 0, uint8(220*blink), uint8(90*blink))
			}
		}
	case "muted":
		// Dim solid red
		for i := 0; i < ledCount; i++ {
			setLED(buf, i, 48, 4, 4)
		}
	case "error":
		blink := uint8(20 + 180*(0.5+0.5*math.Sin(t*5.0)))
		for i := 0; i < ledCount; i++ {
			setLED(buf, i, blink, 0, 0)
		}
	default: // idle: soft warm-white breathing
		b := 0.04 + 0.05*(0.5+0.5*math.Sin(t*0.7))
		v := uint8(255 * b)
		for i := 0; i < ledCount; i++ {
			setLED(buf, i, v, v, v)
		}
	}
}
