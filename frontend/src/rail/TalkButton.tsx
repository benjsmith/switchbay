import { useEffect, useRef, useSyncExternalStore } from "react";
import { startPcmCapture, pcm16ToFloat, type CaptureHandle } from "./audioCapture";
import {
  BargeInMachine,
  silenceWindowMs,
  utteranceReady as localUtteranceReady,
} from "./turnTaking";
import {
  appendReply,
  bindReplyRun,
  finishReply,
  markHandoffSent,
  nextUtterance,
  pcm16Base64ToFloat,
  pcm16ToBase64,
  replyTrack,
  sessionRequestBody,
  setAssistantSink,
  setRunListener,
  speakableText,
  splitSpeakable,
  threadIsBusy,
  utteranceReady,
  type BusyRun,
  type ReplyTrack,
  type RunNote,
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
  countdown: string;
  paused: boolean;
  override: boolean;
};

const IDLE: TalkView = {
  live: false, warning: "", line: "", caption: "", countdown: "", paused: false, override: false,
};
let view: TalkView = IDLE;
const listeners = new Set<() => void>();
let instantSend: (() => void) | null = null;
let pivotNow: (() => void) | null = null;
let resumeTalk: (() => void) | null = null;
let speakLive: ((text: string) => void) | null = null;

/** Speak a line on the live call. No-op when voice chat is off. */
export function speakIfLive(text: string): void {
  const clean = text.trim();
  if (!clean || !view.live || !speakLive) return;
  speakLive(clean);
}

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
  onUtterance: (text: string, threadId: string | null, workspace: string | null) => void;
  runs?: BusyRun[];
  busy?: boolean;
  threadId: string | null;
  workspace?: string | null;
};

export default function TalkButton({
  onUtterance, runs = [], busy = false, threadId, workspace = null,
}: Props) {
  const live = useTalkView().live;
  const onUtteranceRef = useRef(onUtterance);
  const runsRef = useRef(runs);
  const busyRef = useRef(busy);
  const focusThreadRef = useRef(threadId);
  const focusWorkspaceRef = useRef(workspace);
  const pinRef = useRef<{ threadId: string | null; workspace: string | null } | null>(null);
  const heldRef = useRef<string | null>(null);
  const saidHoldRef = useRef(false);
  const nativeRef = useRef(false);
  const startingRef = useRef(false);
  const stopRef = useRef<((notice?: string) => void) | null>(null);
  onUtteranceRef.current = onUtterance;
  runsRef.current = runs;
  busyRef.current = busy;
  focusThreadRef.current = threadId;
  focusWorkspaceRef.current = workspace;

  const callBusy = () => {
    const pinned = pinRef.current?.threadId;
    if (pinned) return threadIsBusy(runsRef.current, pinned);
    return busyRef.current;
  };

  const deliver = (text: string | null, nativeHandoff = false) => {
    const next = nextUtterance(heldRef.current, text, callBusy());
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
    if (next.send) {
      const pin = pinRef.current;
      if (nativeHandoff) trackRef.current = markHandoffSent(trackRef.current);
      if (pin && !pin.threadId) adoptRef.current = true;
      onUtteranceRef.current(next.send, pin?.threadId ?? null, pin?.workspace ?? null);
    }
  };

  const trackRef = useRef<ReplyTrack>(replyTrack());
  const adoptRef = useRef(false);

  useEffect(() => {
    const id = pinRef.current?.threadId;
    if (!id) return;
    if (threadIsBusy(runs, id)) return;
    if (!heldRef.current) return;
    deliver(null, nativeRef.current);
  }, [runs]);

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

  async function postSession(active: boolean, thread: string | null, space: string | null) {
    const body = JSON.stringify(sessionRequestBody(active, thread, space));
    try {
      const r = await fetch("/api/voice/session", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body,
        keepalive: !active,
      });
      if (!r.ok) return null;
      return await r.json() as VoicePlan & { thread_id?: string | null };
    } catch {
      return null;
    }
  }

  async function start() {
    const startedThread = focusThreadRef.current;
    const startedWorkspace = focusWorkspaceRef.current;
    pinRef.current = { threadId: startedThread, workspace: startedWorkspace };
    trackRef.current = replyTrack();
    adoptRef.current = false;
    window.dispatchEvent(new CustomEvent("sy:voice-talk", { detail: { active: true } }));
    let plan: VoicePlan | null = null;
    const posted = await postSession(true, startedThread, startedWorkspace);
    if (posted) {
      plan = posted;
      if (typeof posted.thread_id === "string" && posted.thread_id) {
        pinRef.current = { threadId: posted.thread_id, workspace: startedWorkspace };
      }
    }
    window.dispatchEvent(new CustomEvent("sy-routing-changed"));
    const warning = typeof plan?.warning === "string" ? plan.warning : "";
    const line = plan?.status || "Speaking through the browser.";
    publish({ live: true, warning, line, caption: "", countdown: "", paused: false, override: false });

    let closed = false;
    let rec: SpeechRec | null = null;
    let socket: WebSocket | null = null;
    let audioCtx: AudioContext | null = null;
    let capture: CaptureHandle | null = null;
    let captureGen = 0;
    let finalBuf = "";
    let interim = "";
    let lastAt = 0;
    let silence: number | null = null;
    let native = false;
    let local = false;
    let pauseForSpeech = false;
    let faults = 0;
    const sources: AudioBufferSourceNode[] = [];
    let playAt = 0;
    const barge = new BargeInMachine();
    let ttsQueue: string[] = [];
    let localTts = false;
    let streamEnded = true;
    let sentenceSerial = 0;
    let playingSentence = 0;
    let queuedTurn: string | null = null;
    const playMeta: { source: AudioBufferSourceNode; sentence: number }[] = [];

    const releaseCapture = () => {
      captureGen += 1;
      try { capture?.stop(); } catch { /* already gone */ }
      capture = null;
      for (const source of sources) {
        try { source.stop(); } catch { /* already ended */ }
      }
      sources.length = 0;
      playAt = 0;
      const ctx = audioCtx;
      audioCtx = null;
      if (ctx) void ctx.close();
    };

    const endSession = () => {
      const pin = pinRef.current;
      pinRef.current = null;
      const body = JSON.stringify(sessionRequestBody(false, pin?.threadId ?? null, pin?.workspace ?? null));
      if (navigator.sendBeacon) {
        navigator.sendBeacon("/api/voice/session", new Blob([body], { type: "application/json" }));
      }
      void fetch("/api/voice/session", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body,
        keepalive: true,
      }).finally(() => {
        window.dispatchEvent(new CustomEvent("sy-routing-changed"));
      });
    };

    const onLeave = () => { if (!closed) endSession(); };
    window.addEventListener("pagehide", onLeave);

    const stopPlayback = () => {
      for (const source of sources) {
        try { source.stop(); } catch { /* already ended */ }
      }
      sources.length = 0;
      playMeta.length = 0;
      playAt = 0;
    };

    const stop = (notice?: string) => {
      if (closed) return;
      closed = true;
      nativeRef.current = false;
      instantSend = null;
      pivotNow = null;
      resumeTalk = null;
      speakLive = null;
      if (silence !== null) window.clearTimeout(silence);
      try { rec?.stop(); } catch { /* already stopped */ }
      try { socket?.close(); } catch { /* already closed */ }
      releaseCapture();
      window.speechSynthesis?.cancel();
      setAssistantSink(null);
      setRunListener(null);
      window.removeEventListener("pagehide", onLeave);
      window.removeEventListener("keydown", onKey);
      heldRef.current = null;
      trackRef.current = replyTrack();
      publish(notice
        ? { live: false, warning: "", line: notice, caption: "", countdown: "", paused: false, override: false }
        : IDLE);
      window.dispatchEvent(new CustomEvent("sy:voice-talk", { detail: { active: false } }));
      endSession();
    };
    stopRef.current = stop;

    const onKey = (ev: KeyboardEvent) => {
      if (closed || !view.live) return;
      if (ev.code !== "Space" || ev.repeat) return;
      const target = ev.target as HTMLElement | null;
      if (target && (target.tagName === "TEXTAREA" || target.tagName === "INPUT")) return;
      ev.preventDefault();
      instantSend?.();
    };
    window.addEventListener("keydown", onKey);

    setRunListener((note: RunNote) => {
      const pin = pinRef.current;
      if (!pin || closed) return;
      if (note.kind === "start") {
        if (!pin.threadId && adoptRef.current && note.threadId) {
          pinRef.current = { ...pin, threadId: note.threadId };
          adoptRef.current = false;
          void postSession(true, note.threadId, pin.workspace);
        }
        trackRef.current = bindReplyRun(
          trackRef.current, note.runId, note.threadId || "", pinRef.current?.threadId ?? null,
        );
        return;
      }
      if (note.kind === "delta") {
        trackRef.current = appendReply(trackRef.current, note.runId, note.delta || "");
        return;
      }
      const done = finishReply(trackRef.current, note.runId);
      trackRef.current = done.track;
      if (done.text && nativeRef.current && socket && socket.readyState === WebSocket.OPEN) {
        socket.send(JSON.stringify({ type: "inform", text: done.text }));
      }
    });

    let reopen = () => {};
    const speakBrowser = (text: string) => {
      const clean = speakableText(text);
      const synth = window.speechSynthesis;
      if (!clean || !synth || native) return;
      pauseForSpeech = true;
      try { rec?.stop(); } catch { /* not listening */ }
      const utter = new SpeechSynthesisUtterance(clean);
      utter.rate = 1.05;
      utter.onend = () => {
        if (synth.speaking || synth.pending) return;
        pauseForSpeech = false;
        barge.playback_finished();
        if (!closed) reopen();
      };
      barge.startSpeaking([clean]);
      synth.speak(utter);
    };

    const maybeFinishPlayback = () => {
      while (ttsQueue.length) {
        const idx = sentenceSerial - ttsQueue.length;
        const stillPlaying = playMeta.some((row) => row.sentence === idx);
        if (stillPlaying) break;
        if (playingSentence <= idx && !streamEnded) break;
        ttsQueue.shift();
      }
      if (ttsQueue.length === 0 && playMeta.length === 0 && streamEnded) {
        barge.playback_finished();
        if (queuedTurn) {
          const next = queuedTurn;
          queuedTurn = null;
          publish({ ...view, paused: false, override: false });
          deliver(next);
        }
      }
    };

    const speakLocal = (text: string) => {
      const clean = speakableText(text);
      if (!clean) return;
      ttsQueue.push(clean);
      sentenceSerial += 1;
      barge.startSpeaking([...ttsQueue]);
      streamEnded = false;
      if (localTts && socket && socket.readyState === WebSocket.OPEN) {
        socket.send(JSON.stringify({ type: "speak", text: clean }));
        return;
      }
      speakBrowser(clean);
    };
    speakLive = (text: string) => {
      if (closed) return;
      if (local) speakLocal(text);
      else speakBrowser(text);
    };

    const armBrowserSink = () => {
      let buf = "";
      setAssistantSink((delta, ended) => {
        if (native || closed) return;
        if (delta) buf += delta;
        const split = splitSpeakable(buf);
        buf = split.rest;
        for (const sentence of split.ready) {
          if (local) speakLocal(sentence);
          else speakBrowser(sentence);
        }
        if (ended) {
          const tail = speakableText(buf);
          buf = "";
          if (tail) {
            if (local) speakLocal(tail);
            else speakBrowser(tail);
          }
        }
      });
    };

    const commitLocal = (instant = false) => {
      const text = localUtteranceReady({
        text: `${finalBuf} ${interim}`.trim(),
        lastVoiceAt: lastAt,
        now: Date.now(),
        instant,
      });
      if (!text) return;
      finalBuf = "";
      interim = "";
      publish({ ...view, caption: "", countdown: "" });
      if (barge.paused || view.override) {
        const routed = barge.commit(text);
        if (routed.action === "pivot") {
          ttsQueue = [];
          queuedTurn = null;
          stopPlayback();
          window.speechSynthesis?.cancel();
          if (socket && socket.readyState === WebSocket.OPEN) {
            socket.send(JSON.stringify({ type: "cancel" }));
          }
          publish({ ...view, paused: false, override: false, countdown: "" });
          deliver(routed.send);
          return;
        }
        queuedTurn = routed.send || queuedTurn;
        publish({
          ...view,
          paused: true,
          override: true,
          countdown: "",
          line: "Queued. Tap Pivot now or Resume.",
        });
        ttsQueue = [];
        if (routed.resumeTts.length === 0 && queuedTurn) {
          const next = queuedTurn;
          queuedTurn = null;
          publish({ ...view, paused: false, override: false, countdown: "" });
          deliver(next);
          return;
        }
        for (const sentence of routed.resumeTts) speakLocal(sentence);
        return;
      }
      deliver(text);
    };

    const commit = () => {
      if (local) {
        commitLocal(false);
        return;
      }
      const text = utteranceReady({
        finalText: finalBuf,
        interim,
        lastResultAt: lastAt,
        now: Date.now(),
      });
      if (!text) return;
      finalBuf = "";
      interim = "";
      publish({ ...view, caption: "", countdown: "" });
      deliver(text);
    };

    instantSend = () => {
      if (local) commitLocal(true);
      else commit();
    };
    pivotNow = () => {
      if (!barge.paused && !view.override) return;
      const text = `${finalBuf} ${interim}`.trim() || queuedTurn || barge.queuedTurn || "";
      const routed = barge.commit(text, "pivot");
      ttsQueue = [];
      queuedTurn = null;
      stopPlayback();
      window.speechSynthesis?.cancel();
      if (socket && socket.readyState === WebSocket.OPEN) {
        socket.send(JSON.stringify({ type: "cancel" }));
      }
      publish({ ...view, paused: false, override: false });
      if (routed.send) deliver(routed.send);
    };
    resumeTalk = () => {
      if (!barge.paused && !view.paused && !view.override) return;
      const routed = barge.commit(queuedTurn || "", "resume");
      publish({ ...view, paused: false, override: true });
      ttsQueue = [];
      if (routed.resumeTts.length === 0 && queuedTurn) {
        const next = queuedTurn;
        queuedTurn = null;
        publish({ ...view, paused: false, override: false });
        deliver(next);
        return;
      }
      for (const sentence of routed.resumeTts) speakLocal(sentence);
    };

    const armSilence = () => {
      if (silence !== null) window.clearTimeout(silence);
      const wait = local
        ? silenceWindowMs(`${finalBuf} ${interim}`.trim())
        : 680;
      publish({
        ...view,
        countdown: local ? `Listening · ${Math.round(wait / 100) / 10}s` : view.countdown,
      });
      silence = window.setTimeout(commit, wait);
    };

    const startBrowser = () => {
      native = false;
      local = false;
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
          if (pauseForSpeech || window.speechSynthesis?.speaking) return;
          faults = 0;
          if (added) finalBuf += added;
          interim = pending;
          lastAt = Date.now();
          if (pending) window.speechSynthesis?.cancel();
          publish({ ...view, caption: `${finalBuf} ${pending}`.trim() });
          armSilence();
        };
        next.onerror = (ev) => {
          const err = ev.error || "";
          if (err === "aborted" || err === "no-speech") return;
          if (err === "not-allowed" || err === "service-not-allowed") {
            stop("Microphone blocked. Allow it in the browser settings, then start voice chat again.");
            return;
          }
          faults += 1;
          pauseForSpeech = true;
          if (faults <= 2) {
            publish({ ...view, line: `Voice chat hit ${err}. Trying again.` });
            window.setTimeout(() => {
              pauseForSpeech = false;
              if (!closed) open();
            }, 700 * faults);
            return;
          }
          stop(`Voice chat stopped (${err}). Start it again to keep talking.`);
        };
        next.onend = () => {
          if (!closed && !pauseForSpeech) open();
        };
        rec = next;
        try { next.start(); } catch { /* already started */ }
      };
      reopen = open;
      open();
    };

    const playFloats = async (floats: Float32Array, rate: number) => {
      if (!audioCtx) audioCtx = new AudioContext();
      if (audioCtx.state === "suspended") await audioCtx.resume();
      if (!floats.length) return;
      const buffer = audioCtx.createBuffer(1, floats.length, rate);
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
      playMeta.push({ source, sentence: playingSentence });
      source.onended = () => {
        const at = sources.indexOf(source);
        if (at >= 0) sources.splice(at, 1);
        const meta = playMeta.findIndex((row) => row.source === source);
        if (meta >= 0) playMeta.splice(meta, 1);
        maybeFinishPlayback();
      };
    };

    const playPcm = async (encoded: string) => {
      await playFloats(pcm16Base64ToFloat(encoded), 24000);
    };

    const playBinary = async (buffer: ArrayBuffer) => {
      await playFloats(pcm16ToFloat(buffer), 24000);
    };

    const pausePlayback = () => {
      stopPlayback();
      window.speechSynthesis?.cancel();
      if (socket && socket.readyState === WebSocket.OPEN) {
        socket.send(JSON.stringify({ type: "pause" }));
      }
      publish({ ...view, paused: true, override: true, line: "Paused. Keep talking, or tap Pivot now / Resume." });
    };

    const startCapture = async (targetRate: number, onFrame: (pcm: ArrayBuffer) => void) => {
      const gen = ++captureGen;
      const started = await startPcmCapture({ targetRate, onFrame });
      if (closed || gen !== captureGen) {
        started.handle.stop();
        return;
      }
      capture = started.handle;
      audioCtx = started.context;
    };

    const startLocal = async () => {
      local = true;
      native = false;
      armBrowserSink();
      socket = new WebSocket(socketUrl(pinRef.current?.threadId ?? null));
      socket.binaryType = "arraybuffer";
      const opened = await new Promise<boolean>((resolve) => {
        const sock = socket!;
        const timer = window.setTimeout(() => resolve(false), 8000);
        sock.onmessage = (ev) => {
          if (ev.data instanceof ArrayBuffer) {
            void playBinary(ev.data);
            return;
          }
          let msg: {
            type?: string; path?: string; status?: string; text?: string;
            speech?: boolean; tts?: boolean;
          } = {};
          try { msg = JSON.parse(String(ev.data)); } catch { return; }
          if (msg.type === "voice.ready") {
            window.clearTimeout(timer);
            localTts = Boolean(msg.tts);
            resolve(true);
            return;
          }
          if (msg.type === "voice.status") {
            window.clearTimeout(timer);
            if (msg.status) publish({ ...view, line: msg.status });
            resolve(false);
            return;
          }
          if (msg.type === "voice.partial" && msg.text) {
            interim = msg.text;
            lastAt = Date.now();
            publish({ ...view, caption: `${finalBuf} ${interim}`.trim() });
            armSilence();
          }
          if (msg.type === "voice.final" && msg.text) {
            finalBuf = `${finalBuf} ${msg.text}`.trim();
            interim = "";
            lastAt = Date.now();
            publish({ ...view, caption: finalBuf });
            armSilence();
          }
          if (msg.type === "voice.vad") {
            if (msg.speech) lastAt = Date.now();
            if (barge.noteVad(Boolean(msg.speech), 30)) pausePlayback();
          }
          if (msg.type === "voice.tts.start") {
            streamEnded = false;
          }
          if (msg.type === "voice.tts.fallback" && msg.text) {
            speakBrowser(msg.text);
          }
          if (msg.type === "voice.tts.end") {
            streamEnded = true;
            playingSentence += 1;
            sentenceSerial = Math.max(sentenceSerial, playingSentence);
            maybeFinishPlayback();
          }
        };
        sock.onerror = () => { window.clearTimeout(timer); resolve(false); };
        sock.onclose = () => {
          window.clearTimeout(timer);
          resolve(false);
        };
      });
      if (closed) return;
      if (!opened || !socket || socket.readyState !== WebSocket.OPEN) {
        local = false;
        try { socket?.close(); } catch { /* gone */ }
        socket = null;
        publish({ ...view, line: "Local voice did not start. Speaking through the browser." });
        startBrowser();
        return;
      }
      try {
        await startCapture(16000, (pcm) => {
          if (!socket || socket.readyState !== WebSocket.OPEN || closed) return;
          socket.send(pcm);
        });
      } catch {
        stop("Microphone blocked. Allow it in the browser settings, then start voice chat again.");
      }
    };

    if (plan?.path === "native") {
      native = true;
      nativeRef.current = true;
      try {
        socket = new WebSocket(socketUrl(pinRef.current?.threadId ?? null));
        let opening = true;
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
            if (msg.type === "voice.barge") stopPlayback();
            if (msg.type === "voice.transcript" && msg.text) {
              publish({ ...view, caption: msg.text });
            }
            if (msg.type === "voice.handoff" && msg.task) {
              deliver(msg.task, true);
            }
          };
          sock.onerror = () => { window.clearTimeout(timer); resolve(false); };
          sock.onclose = () => {
            if (opening) {
              window.clearTimeout(timer);
              resolve(false);
              return;
            }
            if (!closed && nativeRef.current) {
              native = false;
              nativeRef.current = false;
              releaseCapture();
              const pin = pinRef.current;
              void postSession(true, pin?.threadId ?? null, pin?.workspace ?? null);
              publish({
                ...view,
                line: "Native voice ended. Speaking through the browser.",
              });
              startBrowser();
            }
          };
        });
        opening = false;
        if (closed) return;
        if (!opened || !socket || socket.readyState !== WebSocket.OPEN) {
          native = false;
          nativeRef.current = false;
          try { socket?.close(); } catch { /* gone */ }
          socket = null;
          startBrowser();
          return;
        }
        await startCapture(24000, (pcm) => {
          if (!socket || socket.readyState !== WebSocket.OPEN || closed) return;
          const samples = new Int16Array(pcm);
          socket.send(JSON.stringify({ type: "audio", pcm: pcm16ToBase64(samples) }));
        });
        return;
      } catch {
        native = false;
        nativeRef.current = false;
        releaseCapture();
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
    if (plan?.path === "local") {
      await startLocal();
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
      {state.live && state.countdown && (
        <button
          type="button"
          className="sy-talk-send"
          onClick={() => instantSend?.()}
        >
          {state.countdown} · tap or Space to send
        </button>
      )}
      {(state.paused || state.override) && (
        <div className="sy-talk-barge">
          <button type="button" onClick={() => pivotNow?.()}>Pivot now</button>
          <button type="button" onClick={() => resumeTalk?.()}>Resume</button>
        </div>
      )}
    </div>
  );
}
