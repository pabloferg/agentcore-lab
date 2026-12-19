// NEW in P10: runs in the browser's audio thread. The page's AudioContext runs at 16 kHz, so the browser
// already converts the microphone to 16,000 samples a second. Here we turn each 50 ms (800 samples) into
// 16-bit numbers (what the voice model expects) and hand them to voice.js.
class MicChunks extends AudioWorkletProcessor {
  constructor() {
    super();
    this.buffer = new Int16Array(800);
    this.filled = 0;
  }

  process(inputs) {
    const channel = inputs[0] && inputs[0][0];
    if (!channel) return true;
    for (let i = 0; i < channel.length; i++) {
      const sample = Math.max(-1, Math.min(1, channel[i]));
      this.buffer[this.filled++] = sample < 0 ? sample * 0x8000 : sample * 0x7fff;
      if (this.filled === this.buffer.length) {
        this.port.postMessage(this.buffer.buffer.slice(0));
        this.filled = 0;
      }
    }
    return true;
  }
}

registerProcessor("mic-chunks", MicChunks);
