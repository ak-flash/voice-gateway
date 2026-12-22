package main

import (
	"encoding/binary"
	"errors"
	"io"
	"log"
	"os"
	"os/exec"
)

const (
	inputEventDev = "/dev/input/event0"
	evKey         = 1
	evSw          = 5

	codeKeyDelete     = 111
	codeKeyVolDown    = 114
	codeKeyVolUp      = 115
	codeKeyPlayPause  = 164
	codeBtnTouch      = 330
	codeSwMicInsert   = 4
)

type ButtonEvent struct {
	Name  string `json:"name"`
	State string `json:"state"`
	Code  uint16 `json:"code"`
}

func mapKeyCode(code uint16) string {
	switch code {
	case codeKeyVolUp:
		return "volup"
	case codeKeyVolDown:
		return "voldown"
	case codeKeyPlayPause:
		return "playpause"
	case codeKeyDelete:
		return "action"
	case codeBtnTouch:
		return "touch"
	default:
		return ""
	}
}

// IsMicHardwareMuted queries SW_MICROPHONE_INSERT via evtest (exit 10 = mic ON, exit 0 = mic OFF/muted).
func IsMicHardwareMuted() bool {
	err := exec.Command("evtest", "--query", inputEventDev, "EV_SW", "SW_MICROPHONE_INSERT").Run()
	if err == nil {
		return true
	}
	var exitErr *exec.ExitError
	if errors.As(err, &exitErr) && exitErr.ExitCode() == 10 {
		return false
	}
	return false
}

// StartInputListener reads 24-byte Linux arm64 input_event packets from /dev/input/event0.
func StartInputListener(onEvent func(ButtonEvent)) {
	f, err := os.Open(inputEventDev)
	if err != nil {
		log.Printf("[input] open %s failed: %v", inputEventDev, err)
		return
	}
	go func() {
		defer f.Close()
		var buf [24]byte
		for {
			if _, err := io.ReadFull(f, buf[:]); err != nil {
				log.Printf("[input] read %s ended: %v", inputEventDev, err)
				return
			}
			evType := binary.LittleEndian.Uint16(buf[16:18])
			evCode := binary.LittleEndian.Uint16(buf[18:20])
			evVal := int32(binary.LittleEndian.Uint32(buf[20:24]))

			if evType == evKey && (evVal == 1 || evVal == 0) {
				name := mapKeyCode(evCode)
				if name != "" {
					st := "up"
					if evVal == 1 {
						st = "down"
					}
					onEvent(ButtonEvent{Name: name, State: st, Code: evCode})
				}
			} else if evType == evSw && evCode == codeSwMicInsert {
				st := "off"
				if evVal != 0 {
					st = "on"
				}
				onEvent(ButtonEvent{Name: "mic_switch", State: st, Code: evCode})
			}
		}
	}()
}
