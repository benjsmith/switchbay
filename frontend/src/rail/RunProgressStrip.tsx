import { useEffect, useState } from "react";
import {
  elapsedMs,
  filesTouchedCount,
  formatElapsed,
  isActiveState,
  steerBadge,
  type RunProgressSnap,
  type SteerMsg,
} from "./runProgress";

type Props = {
  snap: RunProgressSnap | null;
  steers: SteerMsg[];
  filesOpen: boolean;
  onToggleFiles: () => void;
  onStop: () => void;
  onSteer: (text: string) => Promise<void> | void;
};

export default function RunProgressStrip({
  snap, steers, filesOpen, onToggleFiles, onStop, onSteer,
}: Props) {
  const [now, setNow] = useState(() => Date.now());
  const [steerOpen, setSteerOpen] = useState(false);
  const [draft, setDraft] = useState("");
  const [busy, setBusy] = useState(false);
  const live = isActiveState(snap?.state);

  useEffect(() => {
    if (!live) return;
    const id = window.setInterval(() => setNow(Date.now()), 1000);
    return () => window.clearInterval(id);
  }, [live, snap?.run_id]);

  if (!snap) return null;

  const filesN = filesTouchedCount(snap);
  const elapsed = formatElapsed(elapsedMs(snap, now));
  const stateLabel =
    snap.state === "running" ? "Running"
      : snap.state === "steering" ? "Steering"
        : snap.state === "stopped" ? "Stopped"
          : snap.state === "failed" ? "Failed"
            : "Done";

  const submitSteer = async () => {
    const text = draft.trim();
    if (!text || busy) return;
    setBusy(true);
    try {
      await onSteer(text);
      setDraft("");
      setSteerOpen(false);
    } finally {
      setBusy(false);
    }
  };

  return (
    <div
      className={
        "sy-run-strip"
        + (live ? " sy-run-strip--live" : "")
        + (snap.state === "failed" ? " sy-run-strip--failed" : "")
        + (snap.state === "stopped" ? " sy-run-strip--stopped" : "")
      }
      data-state={snap.state}
    >
      <div className="sy-run-strip-row">
        <span className="sy-run-strip-state">{stateLabel}</span>
        <span className="sy-run-strip-step" title={snap.step}>{snap.step || "Working"}</span>
        <span className="sy-run-strip-elapsed" title="Elapsed wall time">{elapsed}</span>
        <button
          type="button"
          className="sy-run-strip-files"
          onClick={onToggleFiles}
          title={filesN ? "Show files touched this run" : "No files touched yet"}
        >
          {filesN} file{filesN === 1 ? "" : "s"}
        </button>
        <span className="sy-run-strip-tools">{snap.tool_calls} tool{snap.tool_calls === 1 ? "" : "s"}</span>
        {live && (
          <>
            <button
              type="button"
              className="sy-run-strip-btn sy-run-strip-btn--stop"
              onClick={onStop}
              title="Stop this run and its tool processes"
            >
              Stop
            </button>
            <button
              type="button"
              className="sy-run-strip-btn"
              onClick={() => setSteerOpen((v) => !v)}
              title="Send a one-line steer at the next step"
            >
              Steer
            </button>
          </>
        )}
      </div>
      {filesOpen && snap.files_touched.length > 0 && (
        <ul className="sy-run-strip-filelist">
          {snap.files_touched.map((path) => (
            <li key={path}><code>{path}</code></li>
          ))}
          {filesN > snap.files_touched.length && (
            <li className="sy-run-strip-filemore">
              +{filesN - snap.files_touched.length} more
            </li>
          )}
        </ul>
      )}
      {live && steerOpen && (
        <form
          className="sy-run-strip-steer"
          onSubmit={(ev) => {
            ev.preventDefault();
            void submitSteer();
          }}
        >
          <input
            type="text"
            value={draft}
            onChange={(ev) => setDraft(ev.target.value.replace(/[\r\n]+/g, " "))}
            placeholder="Steer this run…"
            aria-label="Steer this run"
            autoFocus
          />
          <button type="submit" className="sy-run-strip-btn" disabled={busy || !draft.trim()}>
            Send
          </button>
        </form>
      )}
      {steers.length > 0 && (
        <ul className="sy-run-strip-steers">
          {steers.map((s) => (
            <li key={s.id} className="sy-run-strip-steer-row">
              <span className="sy-run-strip-steer-text">{s.text}</span>
              <span
                className={
                  "sy-run-strip-badge"
                  + (s.status === "delivered" ? " sy-run-strip-badge--delivered" : "")
                }
              >
                {steerBadge(s.status)}
              </span>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
