import { useEffect, useRef, useSyncExternalStore } from "react";
import {
  appendReply,
  bindReplyRun,
  downsampleTo24k,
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
  onUtterance: (text: string, threadId: string | null, workspace: string | null) => void;
  /** Runs on the workbench. Busy is judged for the thread the call started on. */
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
    publish({ live: true, warning, line, caption: "" });

    let closed = false;
    let rec: SpeechRec | null = null;
    let socket: WebSocket | null = null;
    let audioCtx: AudioContext | null = null;
    let stream: MediaStream | null = null;
    let proc: ScriptProcessorNode | null = null;
    let micSource: MediaStreamAudioSourceNode | null = null;
    let micGain: GainNode | null = null;
    let captureGen = 0;
    let finalBuf = "";
    let interim = "";
    let lastAt = 0;
    let silence: number | null = null;
    let native = false;
    let pauseForSpeech = false;
    let faults = 0;
    const sources: AudioBufferSourceNode[] = [];
    let playAt = 0;

    const releaseCapture = () => {
      captureGen += 1;
      try { proc?.disconnect(); } catch { /* already gone */ }
      try { micSource?.disconnect(); } catch { /* already gone */ }
      try { micGain?.disconnect(); } catch { /* already gone */ }
      proc = null;
      micSource = null;
      micGain = null;
      stream?.getTracks().forEach((track) => track.stop());
      stream = null;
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

    const stop = (notice?: string) => {
      if (closed) return;
      closed = true;
      nativeRef.current = false;
      if (silence !== null) window.clearTimeout(silence);
      try { rec?.stop(); } catch { /* already stopped */ }
      try { socket?.close(); } catch { /* already closed */ }
      releaseCapture();
      window.speechSynthesis?.cancel();
      setAssistantSink(null);
      setRunListener(null);
      window.removeEventListener("pagehide", onLeave);
      heldRef.current = null;
      trackRef.current = replyTrack();
      publish(notice
        ? { live: false, warning: "", line: notice, caption: "" }
        : IDLE);
      window.dispatchEvent(new CustomEvent("sy:voice-talk", { detail: { active: false } }));
      endSession();
    };
    stopRef.current = stop;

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
    const speak = (text: string) => {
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
        if (!closed) reopen();
      };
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
          if (pauseForSpeech || window.speechSynthesis?.speaking) return;
          faults = 0;
          if (added) finalBuf += added;
          interim = pending;
          lastAt = Date.now();
          if (pending) window.speechSynthesis?.cancel();
          publish({ ...view, caption: `${finalBuf} ${pending}`.trim() });
          if (silence !== null) window.clearTimeout(silence);
          silence = window.setTimeout(commit, 680);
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
            if (msg.type === "voice.barge") barge();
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
        const gen = ++captureGen;
        stream = await navigator.mediaDevices.getUserMedia({
          audio: { channelCount: 1, echoCancellation: true, noiseSuppression: true },
        });
        if (closed || gen !== captureGen) {
          stream.getTracks().forEach((track) => track.stop());
          stream = null;
          return;
        }
        if (!audioCtx) audioCtx = new AudioContext();
        micSource = audioCtx.createMediaStreamSource(stream);
        proc = audioCtx.createScriptProcessor(1024, 1, 1);
        micGain = audioCtx.createGain();
        micGain.gain.value = 0;
        proc.onaudioprocess = (ev) => {
          if (!socket || socket.readyState !== WebSocket.OPEN || closed) return;
          const pcm = downsampleTo24k(ev.inputBuffer.getChannelData(0), audioCtx!.sampleRate);
          socket.send(JSON.stringify({ type: "audio", pcm: pcm16ToBase64(pcm) }));
        };
        micSource.connect(proc);
        proc.connect(micGain);
        micGain.connect(audioCtx.destination);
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
