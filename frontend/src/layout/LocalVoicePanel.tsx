import { useCallback, useEffect, useState } from "react";
import {
  DEFAULT_SPEECH_MODEL,
  selectedSpeechModel,
  speechModelChoices,
  speechModelOptionLabel,
  type SpeechModelRow,
} from "./speechModels";

type VoiceModelsBody = {
  extra: boolean;
  stt_ready: boolean;
  tts_ready: boolean;
  download_allowed: boolean;
  stt_model: string;
  models: SpeechModelRow[];
  download: { state: string; file: string; received: number; total: number; error: string | null };
};

const ENGINE_OPTIONS: { id: string; label: string }[] = [
  { id: "auto", label: "Auto — native, then local, then browser" },
  { id: "local", label: "Local — on-device listening and speaking" },
  { id: "browser", label: "Browser — browser speech services" },
  { id: "native", label: "Native — Grok Voice, needs an xAI key" },
];

export default function LocalVoicePanel({
  open,
  downloadAllowed,
}: {
  open: boolean;
  downloadAllowed: boolean;
}) {
  const [engine, setEngine] = useState("auto");
  const [model, setModel] = useState(DEFAULT_SPEECH_MODEL);
  const [body, setBody] = useState<VoiceModelsBody | null>(null);
  const [msg, setMsg] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [completeMs, setCompleteMs] = useState(1100);
  const [incompleteMs, setIncompleteMs] = useState(2300);

  const reload = useCallback(async () => {
    try {
      const [settings, models] = await Promise.all([
        fetch("/api/settings"),
        fetch("/api/voice/models"),
      ]);
      if (settings.ok) {
        const s = await settings.json() as {
          voice_engine?: string;
          voice_stt_model?: string;
          voice_silence_complete_ms?: number;
          voice_silence_incomplete_ms?: number;
        };
        if (s.voice_engine) setEngine(s.voice_engine);
        if (s.voice_stt_model) setModel(s.voice_stt_model);
        if (typeof s.voice_silence_complete_ms === "number") setCompleteMs(s.voice_silence_complete_ms);
        if (typeof s.voice_silence_incomplete_ms === "number") setIncompleteMs(s.voice_silence_incomplete_ms);
      }
      if (models.ok) setBody(await models.json() as VoiceModelsBody);
    } catch { /* older daemon */ }
  }, []);

  useEffect(() => {
    if (!open) return;
    void reload();
  }, [open, reload]);

  useEffect(() => {
    if (!open) return;
    if (body?.download?.state !== "running" && !busy) return;
    const id = window.setInterval(() => { void reload(); }, 500);
    return () => window.clearInterval(id);
  }, [open, body?.download?.state, busy, reload]);

  if (!open) return null;

  const choices = speechModelChoices(body?.models, model);
  const selected = selectedSpeechModel(body?.stt_model || model, choices);
  const canDownload = body ? Boolean(body.download_allowed) : downloadAllowed;

  const save = async (patch: Record<string, unknown>) => {
    setBusy(true);
    setMsg(null);
    try {
      const r = await fetch("/api/settings", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(patch),
      });
      if (!r.ok) {
        const b = await r.json().catch(() => ({} as { error?: string }));
        setMsg(b.error || ("HTTP " + r.status));
      }
      await reload();
    } finally {
      setBusy(false);
    }
  };

  const download = async () => {
    setBusy(true);
    setMsg(null);
    try {
      const r = await fetch("/api/voice/models/download", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ model: selected }),
      });
      const b = await r.json().catch(() => ({} as { error?: string }));
      if (!r.ok) setMsg(b.error || ("HTTP " + r.status));
      await reload();
    } finally {
      setBusy(false);
    }
  };

  return (
    <section className="sy-settings-section" id="sy-settings-voice-panel">
      <h3 className="sy-settings-h">Local voice</h3>
      <p className="sy-settings-blurb">
        On-device listening and speaking. Models stay in the machine state
        folder. Auto uses native Grok Voice when that path is available,
        then local models, then the browser.
      </p>
      <div className="sy-settings-fields">
        <label className="sy-settings-field" htmlFor="sy-voice-engine">
          <span className="sy-settings-field-label">Engine</span>
          <select
            id="sy-voice-engine"
            className="sy-settings-input"
            value={engine}
            disabled={busy}
            onChange={(e) => { void save({ voice_engine: e.target.value }); }}
          >
            {ENGINE_OPTIONS.map((opt) => (
              <option key={opt.id} value={opt.id}>{opt.label}</option>
            ))}
          </select>
        </label>
        <label className="sy-settings-field" htmlFor="sy-voice-speech-model">
          <span className="sy-settings-field-label">Speech model</span>
          <select
            id="sy-voice-speech-model"
            className="sy-settings-input"
            value={selected}
            disabled={busy}
            aria-label="Speech model"
            onChange={(e) => {
              setModel(e.target.value);
              void save({ voice_stt_model: e.target.value });
            }}
          >
            {choices.map((row) => (
              <option key={row.id} value={row.id}>
                {speechModelOptionLabel(row)}
              </option>
            ))}
          </select>
          <span className="sy-settings-field-hint">
            Used for local listening. Uninstalled models stay listed so you
            can pick one before download, or after an admin pre-seeds files.
          </span>
        </label>
      </div>
      <ul className="sy-settings-status-list">
        <li>
          Voice extra: {body?.extra ? "installed" : "not installed"}
          {!body?.extra ? " — local listening needs the optional voice packages." : ""}
        </li>
        <li>
          Listening models: {body?.stt_ready ? "ready on disk" : "not on disk"}
        </li>
        <li>
          Speaking models: {body?.tts_ready
            ? "ready on disk"
            : "not on disk — speech falls back to the browser until Kokoro models are present"}
        </li>
      </ul>
      <div className="sy-settings-fields sy-settings-fields--pair">
        <label className="sy-settings-field" htmlFor="sy-voice-pause-complete">
          <span className="sy-settings-field-label">Silence to finish a turn (ms)</span>
          <input
            id="sy-voice-pause-complete"
            className="sy-settings-input"
            type="number"
            min={400}
            max={5000}
            value={completeMs}
            disabled={busy}
            onChange={(e) => setCompleteMs(Number(e.target.value))}
            onBlur={() => { void save({ voice_silence_complete_ms: completeMs }); }}
          />
          <span className="sy-settings-field-hint">
            Short pause after a finished sentence.
          </span>
        </label>
        <label className="sy-settings-field" htmlFor="sy-voice-pause-incomplete">
          <span className="sy-settings-field-label">Silence when speech looks unfinished (ms)</span>
          <input
            id="sy-voice-pause-incomplete"
            className="sy-settings-input"
            type="number"
            min={800}
            max={8000}
            value={incompleteMs}
            disabled={busy}
            onChange={(e) => setIncompleteMs(Number(e.target.value))}
            onBlur={() => { void save({ voice_silence_incomplete_ms: incompleteMs }); }}
          />
          <span className="sy-settings-field-hint">
            Longer wait when the last phrase still sounds open.
          </span>
        </label>
      </div>
      {canDownload ? (
        <button
          type="button"
          className="sy-confirm-btn"
          disabled={busy}
          onClick={() => { void download(); }}
        >
          Download voice models
        </button>
      ) : (
        <p className="sy-settings-blurb">
          Model download is off. Pre-seeded files still work, and the
          speech-model list stays available so you can choose among them.
        </p>
      )}
      {body?.download?.state === "running" && (
        <p className="sy-settings-blurb">
          Downloading {body.download.file || "models"}: {body.download.received} / {body.download.total} bytes
        </p>
      )}
      {body?.download?.error && (
        <p className="sy-settings-status sy-settings-status--err">{body.download.error}</p>
      )}
      {msg && <p className="sy-settings-status sy-settings-status--err">{msg}</p>}
    </section>
  );
}
