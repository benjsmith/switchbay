import { useEffect, useRef, useSyncExternalStore } from "react";
import {
  downsampleTo24k,
  nextUtterance,
  pcm16Base64ToFloat,
  pcm16ToBase64,
  setAssistantSink,
  speakableText,
  splitSpeakable,
  utteranceReady,
} from "./voiceTalk";

/**
 * Voice chat. The microphone beside this button is dictation and is
 * left alone except that a live call takes the mic, so dictation
 * stops until the call ends.
 */

type VoicePlan = {
  path?: string;
  status?: string;
  warning?: string | null;
};

type TalkView = {
  live: boolean;
  warning: string;
  line: string;
  caption: string;
};

const IDLE: TalkView = { live: false, warning: "", line: "", caption: "" };
let view: TalkView = IDLE;
const listeners = new Set<() => void>();

function publish(next: TalkView) {
  view = next;
  listeners.forEach((fn) => fn());
}

function useTalkView(): TalkView {
  return useSyncExternalStore(
    (fn) => {
      listeners.add(fn);
      return () => listeners.delete(fn);
    },
    () => view,
  );
}

type SpeechRec = {
  lang: string;
  continuous: boolean;
  interimResults: boolean;
  onresult: ((ev: {
    resultIndex: number;
    results: ArrayLike<{ isFinal: boolean; 0?: { transcript: string } }>;
  }) => void) | null;
  onend: (() => void) | null;
  onerror: ((ev: { error?: string }) => void) | null;
  start: () => void;
  stop: () => void;
};

function recognitionCtor(): (new () => SpeechRec) | null {
  const w = window as unknown as {
    SpeechRecognition?: new () => SpeechRec;
    webkitSpeechRecognition?: new () => SpeechRec;
  };
  return w.SpeechRecognition ?? w.webkitSpeechRecognition ?? null;
}

function socketUrl(threadId: string | null): string {
  const proto = location.protocol === "https:" ? "wss:" : "ws:";
  const q = threadId ? `?thread_id=${encodeURIComponent(threadId)}` : "";
  return `${proto}//${location.host}/ws/voice${q}`;
}

type Props = {
  onUtterance: (text: string) => void;
  busy: boolean;
  threadId: string | null;
};

export default function TalkButton({ onUtterance, busy, threadId }: Props) {
  const live = useTalkView().live;
  const onUtteranceRef = useRef(onUtterance);
  const busyRef = useRef(busy);
  const threadRef = useRef(threadId);
  const heldRef = useRef<string | null>(null);
  const saidHoldRef = useRef(false);
  const nativeRef = useRef(false);
  const startingRef = useRef(false);
  const stopRef = useRef<((notice?: string) => void) | null>(null);
  onUtteranceRef.current = onUtterance;
  busyRef.current = busy;
  threadRef.current = threadId;

  const deliver = (text: string | null) => {
    const next = nextUtterance(heldRef.current, text, busyRef.current);
    heldRef.current = next.held;
    if (next.held && !next.send) {
      publish({ ...view, line: "Holding that until this turn finishes." });
      if (!saidHoldRef.current && !nativeRef.current) {
        saidHoldRef.current = true;
        const synth = window.speechSynthesis;
        if (synth) {
          synth.cancel();
          synth.speak(new SpeechSynthesisUtterance(
            "Still working. I'll send that when this turn finishes.",
          ));
        }
      }
      return;
    }
    saidHoldRef.current = false;
    if (next.send) onUtteranceRef.current(next.send);
  };

  useEffect(() => {
    if (busy) return;
    if (!heldRef.current) return;
    deliver(null);
  }, [busy]);

  useEffect(() => () => { stopRef.current?.(); }, []);

  const toggle = () => {
    if (view.live) {
      stopRef.current?.();
      return;
    }
    if (startingRef.current) return;
    startingRef.current = true;
    void start().finally(() => { startingRef.current = false; });
  };

  async function start() {
    window.dispatchEvent(new CustomEvent("sy:voice-talk", { detail: { active: true } }));
    let plan: VoicePlan | null = null;
    try {
      const payload: Record<string, unknown> = { active: true };
      if (threadRef.current) payload.thread_id = threadRef.current;
      const r = await fetch("/api/voice/session", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      if (r.ok) plan = await r.json() as VoicePlan;
    } catch { /* the call can still use the browser */ }
    window.dispatchEvent(new CustomEvent("sy-routing-changed"));
    const warning = typeof plan?.warning === "string" ? plan.warning : "";
    const line = plan?.status || "Speaking through the browser.";
    publish({ live: true, warning, line, caption: "" });

    let closed = false;
    let rec: SpeechRec | null = null;
    let socket: WebSocket | null = null;
    let audioCtx: AudioContext | null = null;
    let stream: MediaStream | null = null;
    let finalBuf = "";
    let interim = "";
    let lastAt = 0;
    let silence: number | null = null;
    let native = false;
    let handoffPending = false;
    let collected = "";
    const sources: AudioBufferSourceNode[] = [];
    let playAt = 0;

    const stop = (notice?: string) => {
      if (closed) return;
      closed = true;
      nativeRef.current = false;
      if (silence !== null) window.clearTimeout(silence);
      try { rec?.stop(); } catch { /* already stopped */ }
      try { socket?.close(); } catch { /* already closed */ }
      stream?.getTracks().forEach((track) => track.stop());
      void audioCtx?.close();
      window.speechSynthesis?.cancel();
      setAssistantSink(null);
      heldRef.current = null;
      publish(notice
        ? { live: false, warning: "", line: notice, caption: "" }
        : IDLE);
      window.dispatchEvent(new CustomEvent("sy:voice-talk", { detail: { active: false } }));
      const payload: Record<string, unknown> = { active: false };
      if (threadRef.current) payload.thread_id = threadRef.current;
      void fetch("/api/voice/session", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      }).finally(() => {
        window.dispatchEvent(new CustomEvent("sy-routing-changed"));
      });
    };
    stopRef.current = stop;

    const speak = (text: string) => {
      const clean = speakableText(text);
      const synth = window.speechSynthesis;
      if (!clean || !synth || native) return;
      const utter = new SpeechSynthesisUtterance(clean);
      utter.rate = 1.05;
      synth.speak(utter);
    };

    const armBrowserSink = () => {
      let buf = "";
      setAssistantSink((delta, ended) => {
        if (native || closed) return;
        if (delta) buf += delta;
        const split = splitSpeakable(buf);
        buf = split.rest;
        for (const sentence of split.ready) speak(sentence);
        if (ended) {
          const tail = speakableText(buf);
          buf = "";
          if (tail) speak(tail);
        }
      });
    };

    const commit = () => {
      const text = utteranceReady({
        finalText: finalBuf,
        interim,
        lastResultAt: lastAt,
        now: Date.now(),
      });
      if (!text) return;
      finalBuf = "";
      interim = "";
      publish({ ...view, caption: "" });
      deliver(text);
    };

    const startBrowser = () => {
      native = false;
      armBrowserSink();
      const Ctor = recognitionCtor();
      if (!Ctor) {
        stop("This browser has no speech recognition, so voice chat cannot listen.");
        return;
      }
      const open = () => {
        if (closed) return;
        const next = new Ctor();
        next.lang = navigator.language || "en-US";
        next.continuous = true;
        next.interimResults = true;
        next.onresult = (ev) => {
          let added = "";
          let pending = "";
          for (let i = ev.resultIndex; i < ev.results.length; i++) {
            const row = ev.results[i];
            const text = row?.["0"]?.transcript ?? "";
            if (row?.isFinal) added += text;
            else pending += text;
          }
          if (added) finalBuf += added;
          interim = pending;
          lastAt = Date.now();
          if (pending) window.speechSynthesis?.cancel();
          publish({ ...view, caption: `${finalBuf} ${pending}`.trim() });
          if (silence !== null) window.clearTimeout(silence);
          silence = window.setTimeout(commit, 680);
        };
        next.onerror = (ev) => {
          if (ev.error === "not-allowed" || ev.error === "service-not-allowed") {
            stop("Microphone blocked. Allow it in the browser settings, then start voice chat again.");
          }
        };
        next.onend = () => {
          if (!closed) open();
        };
        rec = next;
        try { next.start(); } catch { /* already started */ }
      };
      open();
    };

    const playPcm = async (encoded: string) => {
      if (!audioCtx) audioCtx = new AudioContext();
      if (audioCtx.state === "suspended") await audioCtx.resume();
      const floats = pcm16Base64ToFloat(encoded);
      if (!floats.length) return;
      const buffer = audioCtx.createBuffer(1, floats.length, 24000);
      const channel = new Float32Array(new ArrayBuffer(floats.length * 4));
      channel.set(floats);
      buffer.copyToChannel(channel, 0);
      const source = audioCtx.createBufferSource();
      source.buffer = buffer;
      source.connect(audioCtx.destination);
      const startAt = Math.max(audioCtx.currentTime + 0.02, playAt);
      source.start(startAt);
      playAt = startAt + buffer.duration;
      sources.push(source);
      source.onended = () => {
        const at = sources.indexOf(source);
        if (at >= 0) sources.splice(at, 1);
      };
    };

    const barge = () => {
      for (const source of sources) {
        try { source.stop(); } catch { /* already ended */ }
      }
      sources.length = 0;
      playAt = 0;
    };

    if (plan?.path === "native") {
      native = true;
      nativeRef.current = true;
      setAssistantSink((delta, ended) => {
        if (!native || closed) return;
        if (delta) collected += delta;
        if (!ended) return;
        const text = speakableText(collected).slice(0, 500);
        collected = "";
        if (handoffPending && text && socket && socket.readyState === WebSocket.OPEN) {
          handoffPending = false;
          socket.send(JSON.stringify({ type: "inform", text }));
        }
      });
      try {
        socket = new WebSocket(socketUrl(threadRef.current));
        const opened = await new Promise<boolean>((resolve) => {
          const sock = socket!;
          const timer = window.setTimeout(() => resolve(false), 8000);
          sock.onmessage = (ev) => {
            let msg: { type?: string; path?: string; status?: string; pcm?: string; text?: string; task?: string; role?: string } = {};
            try { msg = JSON.parse(String(ev.data)); } catch { return; }
            if (msg.type === "voice.ready") {
              window.clearTimeout(timer);
              resolve(true);
              return;
            }
            if (msg.type === "voice.status") {
              window.clearTimeout(timer);
              if (msg.status) publish({ ...view, line: msg.status, warning: view.warning });
              resolve(false);
              return;
            }
            if (msg.type === "voice.audio" && msg.pcm) void playPcm(msg.pcm);
            if (msg.type === "voice.barge") barge();
            if (msg.type === "voice.transcript" && msg.text) {
              publish({ ...view, caption: msg.text });
            }
            if (msg.type === "voice.handoff" && msg.task) {
              handoffPending = true;
              deliver(msg.task);
            }
          };
          sock.onerror = () => { window.clearTimeout(timer); resolve(false); };
          sock.onclose = () => {
            if (!closed && nativeRef.current) {
              native = false;
              nativeRef.current = false;
              publish({
                ...view,
                line: "Native voice ended. Speaking through the browser.",
              });
              startBrowser();
            }
          };
        });
        if (closed) return;
        if (!opened || !socket || socket.readyState !== WebSocket.OPEN) {
          native = false;
          nativeRef.current = false;
          try { socket?.close(); } catch { /* gone */ }
          socket = null;
          startBrowser();
          return;
        }
        stream = await navigator.mediaDevices.getUserMedia({
          audio: { channelCount: 1, echoCancellation: true, noiseSuppression: true },
        });
        if (!audioCtx) audioCtx = new AudioContext();
        const source = audioCtx.createMediaStreamSource(stream);
        const proc = audioCtx.createScriptProcessor(1024, 1, 1);
        const gain = audioCtx.createGain();
        gain.gain.value = 0;
        proc.onaudioprocess = (ev) => {
          if (!socket || socket.readyState !== WebSocket.OPEN) return;
          const pcm = downsampleTo24k(ev.inputBuffer.getChannelData(0), audioCtx!.sampleRate);
          socket.send(JSON.stringify({ type: "audio", pcm: pcm16ToBase64(pcm) }));
        };
        source.connect(proc);
        proc.connect(gain);
        gain.connect(audioCtx.destination);
        return;
      } catch {
        native = false;
        nativeRef.current = false;
        try { socket?.close(); } catch { /* gone */ }
        socket = null;
        publish({
          ...view,
          line: "Native voice did not start. Speaking through the browser.",
        });
        startBrowser();
      }
      return;
    }
    startBrowser();
  };

  return (
    <button
      type="button"
      className={"sy-talk" + (live ? " sy-talk--live" : "")}
      onClick={toggle}
      aria-pressed={live}
      title={live ? "Hang up" : "Start voice chat"}
    >
      <svg width="13" height="13" viewBox="0 0 24 24" fill="currentColor" aria-hidden="true">
        <rect x="2" y="9" width="3" height="6" rx="1" />
        <rect x="7.5" y="5" width="3" height="14" rx="1" />
        <rect x="13" y="2" width="3" height="20" rx="1" />
        <rect x="18.5" y="7" width="3" height="10" rx="1" />
      </svg>
    </button>
  );
}

export function TalkStatus() {
  const state = useTalkView();
  if (!state.live && !state.warning && !state.line) return null;
  return (
    <div className="sy-talk-status" role="status">
      {state.warning && <div className="sy-rail-pickwarn">{state.warning}</div>}
      {(state.line || state.caption) && (
        <p>{state.caption || state.line}</p>
      )}
    </div>
  );
}
