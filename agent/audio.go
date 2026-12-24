package main

import (
	"encoding/binary"
	"fmt"
	"io"
	"log"
	"os/exec"
	"strconv"
	"sync"
	"sync/atomic"
	"time"
)

const (
	voicePrebufBytes = 9600               // 200ms @ 24kHz 1ch s16le
	musicDuckSamples = 48000 * 180 / 1000 // 180ms ramp
	captureFrameMs   = 50                 // must match GigaEdge 50 ms tick
)

// captureChunkBytes returns bytes per capture frame (s16le 16 kHz).
func captureChunkBytes(channels int) int {
	if channels < 1 {
		channels = 1
	}
	return 16000 * captureFrameMs / 1000 * 2 * channels
}

type voiceChunk struct {
	epoch uint64
	pcm   []byte
}

// AudioEngine handles PulseAudio capture and dual playback (voice + ducked music).
type AudioEngine struct {
	volMu  sync.Mutex
	volPct int

	voiceMu      sync.Mutex
	voiceCmd     *exec.Cmd
	voiceStdin   io.WriteCloser
	voiceCh      chan voiceChunk
	voiceEpoch   atomic.Uint64
	voiceLastAt  time.Time
	voicePrebuf  []byte
	voiceStarted bool

	voicePlayActive bool
	voicePlayEnd    time.Time
	onVoicePlayed   func(epoch uint64)

	musicMu    sync.Mutex
	musicCmd   *exec.Cmd
	musicStdin io.WriteCloser
	musicCh    chan []byte
	curGain    float64
	targetGain float64

	stopCh chan struct{}
}

func NewAudioEngine(initialVol int) *AudioEngine {
	if initialVol < 5 || initialVol > 95 {
		initialVol = 45
	}
	a := &AudioEngine{
		volPct:     initialVol,
		voiceCh:    make(chan voiceChunk, 256),
		musicCh:    make(chan []byte, 32),
		curGain:    1.0,
		targetGain: 1.0,
		stopCh:     make(chan struct{}),
	}
	a.initMixer()
	go a.voiceLoop()
	go a.voicePlaybackLoop()
	go a.musicLoop()
	return a
}

func (a *AudioEngine) initMixer() {
	_ = exec.Command("amixer", "sset", "SPK unmute", "on").Run()
	a.SetVolume(a.volPct)
}

func (a *AudioEngine) SetVolume(pct int) int {
	a.volMu.Lock()
	if pct < 5 {
		pct = 5
	} else if pct > 95 {
		pct = 95
	}
	a.volPct = pct
	a.volMu.Unlock()
	_ = exec.Command("pactl", "set-sink-volume", "master", fmt.Sprintf("%d%%", pct)).Run()
	log.Printf("[audio] master volume=%d%%", pct)
	return pct
}

func (a *AudioEngine) AdjustVolume(delta int) int {
	a.volMu.Lock()
	next := a.volPct + delta
	a.volMu.Unlock()
	return a.SetVolume(next)
}

func (a *AudioEngine) SetDuck(gain float64) {
	if gain < 0 {
		gain = 0
	} else if gain > 1 {
		gain = 1
	}
	a.musicMu.Lock()
	a.targetGain = gain
	a.musicMu.Unlock()
}

func (a *AudioEngine) StartCapture(device string, channels int, onChunk func([]byte)) {
	if channels < 1 {
		channels = 1
	}
	chunkBytes := captureChunkBytes(channels) // 50ms @ 16kHz s16le
	go func() {
		for {
			select {
			case <-a.stopCh:
				return
			default:
			}
			args := []string{
				"-d", device,
				"--rate=16000",
				"--channels=" + strconv.Itoa(channels),
				"--format=s16le",
				"--raw",
			}
			if channels == 3 {
				args = append(args, "--channel-map=aux0,aux1,aux2")
			}
			cmd := exec.Command("parecord", args...)
			stdout, err := cmd.StdoutPipe()
			if err != nil {
				log.Printf("[audio] parecord pipe err: %v (retry 1s)", err)
				time.Sleep(time.Second)
				continue
			}
			if err := cmd.Start(); err != nil {
				log.Printf("[audio] parecord start err: %v (retry 1s)", err)
				time.Sleep(time.Second)
				continue
			}
			log.Printf("[audio] parecord started (dev=%s ch=%d 16kHz)", device, channels)
			buf := make([]byte, chunkBytes)
			for {
				_, err := io.ReadFull(stdout, buf)
				if err != nil {
					log.Printf("[audio] parecord read ended: %v", err)
					break
				}
				cp := make([]byte, len(buf))
				copy(cp, buf)
				onChunk(cp)
			}
			_ = cmd.Process.Kill()
			_ = cmd.Wait()
			select {
			case <-a.stopCh:
				return
			case <-time.After(time.Second):
			}
		}
	}()
}

func (a *AudioEngine) PushVoice(pcm []byte) {
	cp := make([]byte, len(pcm))
	copy(cp, pcm)
	chunk := voiceChunk{
		epoch: a.voiceEpoch.Load(),
		pcm:   cp,
	}
	select {
	case <-a.stopCh:
	case a.voiceCh <- chunk:
	}
}

func (a *AudioEngine) SetOnVoicePlayed(cb func(epoch uint64)) {
	a.voiceMu.Lock()
	a.onVoicePlayed = cb
	a.voiceMu.Unlock()
}

func (a *AudioEngine) extendVoicePlaybackLocked(nbytes int) {
	now := time.Now()
	base := a.voicePlayEnd
	if base.Before(now) {
		base = now
	}
	// 24 kHz 1ch s16le = 48000 bytes/sec
	dur := time.Duration(float64(nbytes) / 48000.0 * float64(time.Second))
	if !a.voicePlayActive {
		dur += 200 * time.Millisecond // prebuf + network/PulseAudio latency margin
	}
	a.voicePlayEnd = base.Add(dur)
	a.voicePlayActive = true
}

func (a *AudioEngine) ClearVoice() {
	a.voiceEpoch.Add(1)
	for {
		select {
		case <-a.voiceCh:
		default:
			goto drained
		}
	}
drained:
	a.voiceMu.Lock()
	a.voiceStarted = false
	a.voicePrebuf = nil
	a.voicePlayActive = false
	a.voicePlayEnd = time.Time{}
	if a.voiceStdin != nil {
		_ = a.voiceStdin.Close()
		a.voiceStdin = nil
	}
	if a.voiceCmd != nil && a.voiceCmd.Process != nil {
		_ = a.voiceCmd.Process.Kill()
		_ = a.voiceCmd.Wait()
		a.voiceCmd = nil
	}
	a.voiceMu.Unlock()
}

func (a *AudioEngine) PushMusic(pcm []byte) {
	cp := make([]byte, len(pcm))
	copy(cp, pcm)
	select {
	case a.musicCh <- cp:
	default:
		select {
		case <-a.musicCh:
		default:
		}
		select {
		case a.musicCh <- cp:
		default:
		}
	}
}

func (a *AudioEngine) ClearMusic() {
	for {
		select {
		case <-a.musicCh:
		default:
			goto drained
		}
	}
drained:
	a.musicMu.Lock()
	if a.musicStdin != nil {
		_ = a.musicStdin.Close()
		a.musicStdin = nil
	}
	if a.musicCmd != nil && a.musicCmd.Process != nil {
		_ = a.musicCmd.Process.Kill()
		_ = a.musicCmd.Wait()
		a.musicCmd = nil
	}
	a.musicMu.Unlock()
}

func (a *AudioEngine) ensureVoicePacat() (io.WriteCloser, error) {
	a.voiceMu.Lock()
	defer a.voiceMu.Unlock()
	if a.voiceStdin != nil {
		return a.voiceStdin, nil
	}
	cmd := exec.Command("pacat", "--playback", "--device=master", "--rate=24000", "--channels=1", "--format=s16le", "--latency-msec=120")
	stdin, err := cmd.StdinPipe()
	if err != nil {
		return nil, err
	}
	if err := cmd.Start(); err != nil {
		return nil, err
	}
	a.voiceCmd = cmd
	a.voiceStdin = stdin
	return stdin, nil
}

func (a *AudioEngine) writeVoiceChunk(chunk voiceChunk) {
	if chunk.epoch != a.voiceEpoch.Load() {
		return
	}
	now := time.Now()
	a.voiceMu.Lock()
	if a.voiceStarted && !a.voiceLastAt.IsZero() && now.Sub(a.voiceLastAt) > 300*time.Millisecond {
		a.voiceStarted = false
		a.voicePrebuf = nil
	}
	a.voiceLastAt = now
	if !a.voiceStarted {
		a.voicePrebuf = append(a.voicePrebuf, chunk.pcm...)
		if len(a.voicePrebuf) < voicePrebufBytes {
			a.voiceMu.Unlock()
			return
		}
		toWrite := a.voicePrebuf
		a.voicePrebuf = nil
		a.voiceStarted = true
		a.extendVoicePlaybackLocked(len(toWrite))
		a.voiceMu.Unlock()
		a.writeVoiceRaw(chunk.epoch, toWrite)
		return
	}
	a.extendVoicePlaybackLocked(len(chunk.pcm))
	a.voiceMu.Unlock()
	a.writeVoiceRaw(chunk.epoch, chunk.pcm)
}

func (a *AudioEngine) writeVoiceRaw(epoch uint64, pcm []byte) {
	if epoch != a.voiceEpoch.Load() {
		return
	}
	w, err := a.ensureVoicePacat()
	if err != nil {
		log.Printf("[audio] voice pacat start err: %v", err)
		return
	}
	if _, err := w.Write(pcm); err != nil {
		log.Printf("[audio] voice write err: %v", err)
		a.ClearVoice()
	}
}

func (a *AudioEngine) voiceLoop() {
	for {
		select {
		case <-a.stopCh:
			a.ClearVoice()
			return
		case chunk := <-a.voiceCh:
			a.writeVoiceChunk(chunk)
		case <-time.After(150 * time.Millisecond):
			a.voiceMu.Lock()
			if !a.voiceStarted && len(a.voicePrebuf) > 0 && time.Since(a.voiceLastAt) > 150*time.Millisecond {
				toWrite := a.voicePrebuf
				a.voicePrebuf = nil
				a.voiceStarted = true
				a.extendVoicePlaybackLocked(len(toWrite))
				a.voiceMu.Unlock()
				a.writeVoiceRaw(a.voiceEpoch.Load(), toWrite)
			} else {
				a.voiceMu.Unlock()
			}
		}
	}
}

func (a *AudioEngine) voicePlaybackLoop() {
	ticker := time.NewTicker(40 * time.Millisecond)
	defer ticker.Stop()
	for {
		select {
		case <-a.stopCh:
			return
		case now := <-ticker.C:
			var cb func(uint64)
			var epoch uint64
			a.voiceMu.Lock()
			if a.voicePlayActive && !a.voicePlayEnd.IsZero() && !now.Before(a.voicePlayEnd) {
				a.voicePlayActive = false
				a.voicePlayEnd = time.Time{}
				cb = a.onVoicePlayed
				epoch = a.voiceEpoch.Load()
			}
			a.voiceMu.Unlock()
			if cb != nil {
				cb(epoch)
			}
		}
	}
}

func (a *AudioEngine) ensureMusicPacat() (io.WriteCloser, error) {
	a.musicMu.Lock()
	defer a.musicMu.Unlock()
	if a.musicStdin != nil {
		return a.musicStdin, nil
	}
	cmd := exec.Command("pacat", "--playback", "--device=master", "--rate=48000", "--channels=2", "--format=s16le", "--latency-msec=250")
	stdin, err := cmd.StdinPipe()
	if err != nil {
		return nil, err
	}
	if err := cmd.Start(); err != nil {
		return nil, err
	}
	a.musicCmd = cmd
	a.musicStdin = stdin
	return stdin, nil
}

func (a *AudioEngine) applyDucking(pcm []byte) []byte {
	a.musicMu.Lock()
	cur := a.curGain
	target := a.targetGain
	a.musicMu.Unlock()

	if cur == 1.0 && target == 1.0 {
		return pcm
	}
	step := 1.0 / float64(musicDuckSamples)
	out := make([]byte, len(pcm))
	n := len(pcm) - (len(pcm) % 4)
	for i := 0; i < n; i += 4 {
		if cur < target {
			cur += step
			if cur > target {
				cur = target
			}
		} else if cur > target {
			cur -= step
			if cur < target {
				cur = target
			}
		}
		l := int16(binary.LittleEndian.Uint16(pcm[i : i+2]))
		r := int16(binary.LittleEndian.Uint16(pcm[i+2 : i+4]))
		ls := int32(float64(l) * cur)
		rs := int32(float64(r) * cur)
		if ls > 32767 {
			ls = 32767
		} else if ls < -32768 {
			ls = -32768
		}
		if rs > 32767 {
			rs = 32767
		} else if rs < -32768 {
			rs = -32768
		}
		binary.LittleEndian.PutUint16(out[i:i+2], uint16(int16(ls)))
		binary.LittleEndian.PutUint16(out[i+2:i+4], uint16(int16(rs)))
	}

	a.musicMu.Lock()
	a.curGain = cur
	a.musicMu.Unlock()
	return out
}

func (a *AudioEngine) musicLoop() {
	for {
		select {
		case <-a.stopCh:
			a.ClearMusic()
			return
		case pcm := <-a.musicCh:
			scaled := a.applyDucking(pcm)
			w, err := a.ensureMusicPacat()
			if err != nil {
				log.Printf("[audio] music pacat start err: %v", err)
				continue
			}
			if _, err := w.Write(scaled); err != nil {
				log.Printf("[audio] music write err: %v", err)
				a.ClearMusic()
			}
		}
	}
}

func (a *AudioEngine) Close() {
	close(a.stopCh)
	a.ClearVoice()
	a.ClearMusic()
}
