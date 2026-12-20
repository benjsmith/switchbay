/* Mic capture. Resamples to the requested PCM rate and posts Int16 frames.
 * Loaded by AudioWorklet; not bundled through the React graph. */
class PcmCaptureProcessor extends AudioWorkletProcessor {
  constructor(options) {
    super();
    const opts = (options && options.processorOptions) || {};
    this.targetRate = opts.targetRate || 16000;
    this.frameMs = opts.frameMs || 30;
    this._ratio = sampleRate / this.targetRate;
    this._pending = [];
    this._frac = 0;
    this.frameSamples = Math.max(1, Math.round(this.targetRate * this.frameMs / 1000));
  }

  process(inputs) {
    const channel = inputs[0] && inputs[0][0];
    if (!channel || !channel.length) return true;
    const ratio = this._ratio > 0 ? this._ratio : 1;
    let pos = this._frac;
    while (pos < channel.length) {
      const i = Math.min(channel.length - 1, Math.floor(pos));
      const sample = Math.max(-1, Math.min(1, channel[i]));
      this._pending.push(sample < 0 ? sample * 0x8000 : sample * 0x7fff);
      pos += ratio;
    }
    this._frac = pos - channel.length;
    while (this._pending.length >= this.frameSamples) {
      const frame = this._pending.splice(0, this.frameSamples);
      const pcm = new Int16Array(frame);
      this.port.postMessage(pcm.buffer, [pcm.buffer]);
    }
    return true;
  }
}

registerProcessor("pcm-capture", PcmCaptureProcessor);
