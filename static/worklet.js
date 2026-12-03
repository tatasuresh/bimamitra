// Mic at the device's own rate -> 16 kHz mono PCM16 in 40 ms chunks, plus loudness.
class Mic extends AudioWorkletProcessor {
  constructor() { super(); this.step = sampleRate / 16000; this.pos = 0; this.out = new Int16Array(640); this.n = 0; this.sum = 0; this.acc = 0; this.cnt = 0; }
  process(inputs) {
    const x = inputs[0][0]; if (!x) return true;
    for (let i = 0; i < x.length; i++) {
      this.acc += x[i]; this.cnt++; this.pos++;           // averaging between output samples limits aliasing
      if (this.pos >= this.step) {
        this.pos -= this.step; const v = Math.max(-1, Math.min(1, this.acc / this.cnt)); this.acc = this.cnt = 0;
        this.out[this.n++] = v * 32767; this.sum += v * v;
        if (this.n === 640) { this.port.postMessage({ pcm: this.out.slice().buffer, rms: Math.sqrt(this.sum / 640) }); this.n = 0; this.sum = 0; }
      }
    }
    return true;
  }
}
registerProcessor('mic', Mic);
