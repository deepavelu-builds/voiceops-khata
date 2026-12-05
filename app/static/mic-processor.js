// AudioWorklet: converts mic audio to 16-bit PCM, sends ~50 ms chunks plus the chunk's loudness (RMS).
class MicProcessor extends AudioWorkletProcessor {
  constructor() {
    super();
    this.buffer = new Int16Array(800); // 800 samples at 16 kHz = 50 ms
    this.offset = 0;
    this.sumSquares = 0;
  }

  process(inputs) {
    const channel = inputs[0] && inputs[0][0];
    if (channel) {
      for (let i = 0; i < channel.length; i++) {
        const s = Math.max(-1, Math.min(1, channel[i]));
        this.sumSquares += s * s;
        this.buffer[this.offset++] = s < 0 ? s * 0x8000 : s * 0x7fff;
        if (this.offset === this.buffer.length) {
          const rms = Math.sqrt(this.sumSquares / this.buffer.length);
          const audio = this.buffer.buffer.slice(0);
          this.port.postMessage({ audio, rms }, [audio]);
          this.offset = 0;
          this.sumSquares = 0;
        }
      }
    }
    return true;
  }
}
registerProcessor("mic-processor", MicProcessor);
