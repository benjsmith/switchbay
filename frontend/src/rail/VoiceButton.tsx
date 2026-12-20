import { useEffect, useRef, useState } from "react";
import { startPcmCapture, type CaptureHandle } from "./audioCapture";

/**
 * Voice-mode input (dictation) for chat composers — the standard
 * LLM-chat mic affordance. When local STT is on disk, audio streams
 * through /ws/voice and interim text fills the composer. Otherwise
 * the browser SpeechRecognition path is used. Dictation never sends.
 */

type SpeechRecognitionLike = {
  lang: string;
  continuous: boolean;
  interimResults: boolean;
  onresult: ((ev: SpeechResultEventLike) => void) | null;
  onend: (() => void) | null;
  onerror: ((ev: unknown) => void) | null;
  start: () => void;
  stop: () => void;
};
type SpeechResultEventLike = {
  resultIndex: number;
  results: ArrayLike<{ isFinal: boolean; 0: { transcript: string } }>;
};

function recognitionCtor(): (new () => SpeechRecognitionLike) | null {
  const w = window as unknown as {
    SpeechRecognition?: new () => SpeechRecognitionLike;
    webkitSpeechRecognition?: new () => SpeechRecognitionLike;
  };
  return w.SpeechRecognition ?? w.webkitSpeechRecognition ?? null;
}

async function localSttReady(): Promise<boolean> {
  try {
    const r = await fetch("/api/voice/models");
    if (!r.ok) return false;
    const body = await r.json() as { stt_ready?: boolean };
    return Boolean(body.stt_ready);
  } catch {
    return false;
  }
}

function dictateSocketUrl(): string {
  const proto = location.protocol === "https:" ? "wss:" : "ws:";
  return `${proto}//${location.host}/ws/voice?dictate=1`;
}

export default function VoiceButton({ onText }: { onText: (text: string) => void }) {
  const [listening, setListening] = useState(false);
  const recRef = useRef<SpeechRecognitionLike | null>(null);
  const captureRef = useRef<CaptureHandle | null>(null);
  const socketRef = useRef<WebSocket | null>(null);
  const startingRef = useRef(false);
  const onTextRef = useRef(onText);
  useEffect(() => { onTextRef.current = onText; }, [onText]);

  const stopLocal = () => {
    try { captureRef.current?.stop(); } catch { /* gone */ }
    captureRef.current = null;
    const socket = socketRef.current;
    socketRef.current = null;
    if (socket && socket.readyState === WebSocket.OPEN) {
      try { socket.send(JSON.stringify({ type: "flush" })); } catch { /* gone */ }
      window.setTimeout(() => {
        try { socket.close(); } catch { /* gone */ }
      }, 250);
      return;
    }
    try { socket?.close(); } catch { /* gone */ }
  };

  useEffect(() => () => {
    try { recRef.current?.stop(); } catch { /* gone */ }
    stopLocal();
  }, []);
  useEffect(() => {
    const onTalk = (ev: Event) => {
      if (!(ev as CustomEvent<{ active?: boolean }>).detail?.active) return;
      try { recRef.current?.stop(); } catch { /* already stopped */ }
      stopLocal();
      setListening(false);
    };
    window.addEventListener("sy:voice-talk", onTalk);
    return () => window.removeEventListener("sy:voice-talk", onTalk);
  }, []);

  const Ctor = recognitionCtor();

  const startBrowser = () => {
    if (!Ctor) return;
    const rec = new Ctor();
    rec.lang = navigator.language || "en-US";
    rec.continuous = true;
    rec.interimResults = false;
    rec.onresult = (ev) => {
      let final = "";
      for (let i = ev.resultIndex; i < ev.results.length; i++) {
        const res = ev.results[i];
        if (res?.isFinal) final += res[0].transcript;
      }
      const text = final.trim();
      if (text) onTextRef.current(text);
    };
    rec.onend = () => {
      setListening(false);
      recRef.current = null;
    };
    rec.onerror = () => { /* onend always follows */ };
    recRef.current = rec;
    try {
      rec.start();
      setListening(true);
    } catch { /* mic permission denied / already running */ }
  };

  const startLocal = async () => {
    const socket = new WebSocket(dictateSocketUrl());
    socket.binaryType = "arraybuffer";
    socketRef.current = socket;
    const opened = await new Promise<boolean>((resolve) => {
      const timer = window.setTimeout(() => resolve(false), 8000);
      socket.onmessage = (ev) => {
        if (typeof ev.data !== "string") return;
        let msg: { type?: string; text?: string } = {};
        try { msg = JSON.parse(ev.data); } catch { return; }
        if (msg.type === "voice.ready") {
          window.clearTimeout(timer);
          resolve(true);
          return;
        }
        if (msg.type === "voice.status") {
          window.clearTimeout(timer);
          resolve(false);
          return;
        }
        if ((msg.type === "voice.partial" || msg.type === "voice.final") && msg.text) {
          if (msg.type === "voice.final") onTextRef.current(msg.text);
        }
      };
      socket.onerror = () => { window.clearTimeout(timer); resolve(false); };
    });
    if (!opened || socket.readyState !== WebSocket.OPEN) {
      stopLocal();
      startBrowser();
      return;
    }
    try {
      const started = await startPcmCapture({
        targetRate: 16000,
        onFrame: (pcm) => {
          if (socket.readyState === WebSocket.OPEN) socket.send(pcm);
        },
      });
      captureRef.current = started.handle;
      setListening(true);
    } catch {
      stopLocal();
    }
  };

  const toggle = () => {
    if (startingRef.current) return;
    if (listening) {
      try { recRef.current?.stop(); } catch { /* already stopped */ }
      stopLocal();
      setListening(false);
      return;
    }
    startingRef.current = true;
    void localSttReady().then((ready) => {
      if (ready) return startLocal();
      startBrowser();
    }).finally(() => { startingRef.current = false; });
  };

  if (!Ctor) {
    // Local dictation still works when the browser has no SpeechRecognition.
  }

  return (
    <button
      type="button"
      className={"sy-mic" + (listening ? " sy-mic--live" : "")}
      onClick={toggle}
      aria-pressed={listening}
      title={listening ? "Stop dictation" : "Dictate (voice input)"}
    >
      <svg width="13" height="13" viewBox="0 0 24 24" fill="none" aria-hidden="true">
        <rect x="9" y="3" width="6" height="11" rx="3" fill="currentColor" />
        <path
          d="M5 11a7 7 0 0 0 14 0M12 18v3"
          stroke="currentColor"
          strokeWidth="2"
          strokeLinecap="round"
        />
      </svg>
    </button>
  );
}
