package main

import (
	"encoding/binary"
	"testing"
)

func TestMapKeyCode(t *testing.T) {
	cases := map[uint16]string{
		codeKeyVolUp:     "volup",
		codeKeyVolDown:   "voldown",
		codeKeyPlayPause: "playpause",
		codeKeyDelete:    "action",
		codeBtnTouch:     "touch",
		999:              "",
	}
	for code, want := range cases {
		if got := mapKeyCode(code); got != want {
			t.Fatalf("mapKeyCode(%d) = %q, want %q", code, got, want)
		}
	}
}

func TestApplyDucking(t *testing.T) {
	a := &AudioEngine{curGain: 1.0, targetGain: 1.0}
	pcm := make([]byte, 4*100)
	for i := 0; i < len(pcm); i += 2 {
		binary.LittleEndian.PutUint16(pcm[i:i+2], uint16(int16(10000)))
	}
	// Full gain returns exact slice
	outFull := a.applyDucking(pcm)
	if int16(binary.LittleEndian.Uint16(outFull[0:2])) != 10000 {
		t.Fatalf("expected 10000 at full gain")
	}
	// Duck target ramps smoothly downward without clipping
	a.SetDuck(0.15)
	outDuck := a.applyDucking(pcm)
	first := int16(binary.LittleEndian.Uint16(outDuck[0:2]))
	last := int16(binary.LittleEndian.Uint16(outDuck[len(outDuck)-4 : len(outDuck)-2]))
	if !(last < first && last >= 1500) {
		t.Fatalf("expected monotonic ramp down, got first=%d last=%d", first, last)
	}
}

func TestRenderPattern(t *testing.T) {
	var buf [ledBufBytes]byte
	renderPattern("takt_lead", 0.5, &buf)
	if buf[0] == 0 && buf[4] == 0 {
		t.Fatalf("expected non-zero RGB channels in takt_lead")
	}
	renderPattern("muted", 0.0, &buf)
	if buf[0] != 48 || buf[1] != 4 || buf[2] != 4 {
		t.Fatalf("unexpected muted RGB: %v", buf[:3])
	}
}

func TestVoiceEpochDiscard(t *testing.T) {
	a := &AudioEngine{
		voiceCh: make(chan voiceChunk, 16),
		musicCh: make(chan []byte, 4),
		stopCh:  make(chan struct{}),
	}
	a.PushVoice([]byte{1, 2, 3, 4})
	if len(a.voiceCh) != 1 {
		t.Fatalf("expected 1 queued voice chunk, got %d", len(a.voiceCh))
	}
	oldChunk := <-a.voiceCh
	a.ClearVoice()
	if oldChunk.epoch == a.voiceEpoch.Load() {
		t.Fatalf("expected ClearVoice to increment voiceEpoch")
	}
	// Stale chunk with old epoch must be ignored without panicking
	a.writeVoiceChunk(oldChunk)
	if a.voiceStarted {
		t.Fatalf("expected stale voice chunk to be discarded")
	}
}

func TestCaptureChunkBytes50ms(t *testing.T) {
	if got := captureChunkBytes(1); got != 1600 {
		t.Fatalf("mono 50ms = %d, want 1600", got)
	}
	if got := captureChunkBytes(3); got != 4800 {
		t.Fatalf("3ch 50ms = %d, want 4800", got)
	}
}

func TestBuildAudioPacketV1(t *testing.T) {
	payload := []byte{1, 2, 3, 4}
	pkt := buildAudioPacket(frameMic, 42, 123456, payload)
	if len(pkt) != wsHeaderLen+len(payload) {
		t.Fatalf("len=%d, want %d", len(pkt), wsHeaderLen+len(payload))
	}
	if pkt[0] != wsMagic || pkt[1] != wsVersion || pkt[2] != frameMic {
		t.Fatalf("bad header: %v", pkt[:3])
	}
	if binary.BigEndian.Uint32(pkt[3:7]) != 42 || binary.BigEndian.Uint32(pkt[7:11]) != 123456 {
		t.Fatalf("bad seq/ts")
	}
	if string(pkt[wsHeaderLen:]) != string(payload) {
		t.Fatalf("payload mismatch")
	}
}


func TestTestToneFrameSize(t *testing.T) {
	for _, ch := range []int{1, 3} {
		frame := testToneFrame(ch, 0)
		want := captureChunkBytes(ch)
		if len(frame) != want {
			t.Fatalf("channels=%d: len=%d, want %d", ch, len(frame), want)
		}
		if allZero(frame) {
			t.Fatalf("channels=%d: expected non-zero tone", ch)
		}
	}
}

func allZero(b []byte) bool {
	for _, v := range b {
		if v != 0 {
			return false
		}
	}
	return true
}
