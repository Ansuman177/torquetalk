// AudioWorklet processors: mic capture (Float32 -> Int16 PCM) and streaming playback.
class PcmRecorder extends AudioWorkletProcessor {
  constructor() {
    super();
    this.buf = new Int16Array(1024);
    this.len = 0;
  }
  process(inputs) {
    const ch = inputs[0] && inputs[0][0];
    if (ch) {
      for (let i = 0; i < ch.length; i++) {
        const s = Math.max(-1, Math.min(1, ch[i]));
        this.buf[this.len++] = s < 0 ? s * 0x8000 : s * 0x7fff;
        if (this.len === this.buf.length) {
          this.port.postMessage(this.buf.slice(0).buffer, []);
          this.len = 0;
        }
      }
    }
    return true;
  }
}

class PcmPlayer extends AudioWorkletProcessor {
  constructor() {
    super();
    this.queue = [];
    this.cur = null;
    this.pos = 0;
    this.port.onmessage = (e) => {
      if (e.data === "clear") { this.queue = []; this.cur = null; this.pos = 0; return; }
      const i16 = new Int16Array(e.data);
      const f = new Float32Array(i16.length);
      for (let i = 0; i < i16.length; i++) f[i] = i16[i] / 32768;
      this.queue.push(f);
    };
  }
  process(_inputs, outputs) {
    const out = outputs[0][0];
    let playing = false;
    for (let i = 0; i < out.length; i++) {
      if (!this.cur || this.pos >= this.cur.length) {
        this.cur = this.queue.shift() || null;
        this.pos = 0;
      }
      if (this.cur) { out[i] = this.cur[this.pos++]; playing = true; } else { out[i] = 0; }
    }
    if (playing !== this.wasPlaying) { this.port.postMessage(playing ? "playing" : "idle"); this.wasPlaying = playing; }
    return true;
  }
}

registerProcessor("pcm-recorder", PcmRecorder);
registerProcessor("pcm-player", PcmPlayer);
