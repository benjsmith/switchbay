/** Browser mic capture through AudioWorklet. The daemon never opens the mic. */

export const MIC_CONSTRAINTS: MediaTrackConstraints = {
  channelCount: 1,
  echoCancellation: true,
  noiseSuppression: true,
  autoGainControl: true,
};

export type CaptureHandle = {
  stop: () => void;
};

export async function startPcmCapture(opts: {
  targetRate: number;
  frameMs?: number;
  onFrame: (pcm: ArrayBuffer) => void;
}): Promise<{ handle: CaptureHandle; context: AudioContext; stream: MediaStream }> {
  const stream = await navigator.mediaDevices.getUserMedia({ audio: MIC_CONSTRAINTS });
  let context: AudioContext | null = null;
  try {
    context = new AudioContext();
    if (context.state === "suspended") await context.resume();
    const workletUrl = new URL("/pcm-capture.worklet.js", location.origin).href;
    await context.audioWorklet.addModule(workletUrl);
    const source = context.createMediaStreamSource(stream);
    const node = new AudioWorkletNode(context, "pcm-capture", {
      numberOfInputs: 1,
      numberOfOutputs: 1,
      channelCount: 1,
      processorOptions: {
        targetRate: opts.targetRate,
        frameMs: opts.frameMs ?? 30,
      },
    });
    const mute = context.createGain();
    mute.gain.value = 0;
    node.port.onmessage = (ev: MessageEvent<ArrayBuffer>) => {
      if (ev.data) opts.onFrame(ev.data);
    };
    source.connect(node);
    node.connect(mute);
    mute.connect(context.destination);
    const ctx = context;
    const handle: CaptureHandle = {
      stop: () => {
        try { node.port.onmessage = null; } catch { /* gone */ }
        try { node.disconnect(); } catch { /* gone */ }
        try { source.disconnect(); } catch { /* gone */ }
        try { mute.disconnect(); } catch { /* gone */ }
        stream.getTracks().forEach((track) => track.stop());
        void ctx.close();
      },
    };
    return { handle, context: ctx, stream };
  } catch (err) {
    stream.getTracks().forEach((track) => track.stop());
    if (context) void context.close();
    throw err;
  }
}

export function pcm16ToFloat(buffer: ArrayBuffer): Float32Array {
  const view = new DataView(buffer);
  const samples = Math.floor(buffer.byteLength / 2);
  const out = new Float32Array(samples);
  for (let i = 0; i < samples; i++) {
    out[i] = view.getInt16(i * 2, true) / 0x8000;
  }
  return out;
}
