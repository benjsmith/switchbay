import { useEffect, useState } from "react";
import {
  elapsedMs,
  filesTouchedCount,
  formatElapsed,
  isActiveState,
  steerBadge,
  type ControlResult,
  type RunProgressSnap,
  type SteerMsg,
} from "./runProgress";

type Props = {
  snap: RunProgressSnap | null;
  steers: SteerMsg[];
  filesOpen: boolean;
  onToggleFiles: () => void;
  onStop: () => Promise<ControlResult | void> | ControlResult | void;
  onSteer: (text: string) => Promise<ControlResult | void> | ControlResult | void;
  onFollowUp?: (text: string) => void;
};

export default function RunProgressStrip({
  snap, steers, filesOpen, onToggleFiles, onStop, onSteer, onFollowUp,
}: Props) {
  const [now, setNow] = useState(() => Date.now());
  const [steerOpen, setSteerOpen] = useState(false);
  const [draft, setDraft] = useState("");
  const [busy, setBusy] = useState(false);
  const [stopping, setStopping] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const live = isActiveState(snap?.state);

  useEffect(() => {
    if (!live) {
      setStopping(false);
      return;
    }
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
    setError(null);
    try {
      const result = await onSteer(text);
      if (result && result.ok === false) {
        setError(result.error);
        return;
      }
      setDraft("");
      setSteerOpen(false);
    } catch (e) {
      setError((e as Error).message || "Steer failed");
    } finally {
      setBusy(false);
    }
  };

  const clickStop = async () => {
    if (stopping) return;
    setStopping(true);
    setError(null);
    try {
      const result = await onStop();
      if (result && result.ok === false) {
        setError(result.error);
        setStopping(false);
      }
    } catch (e) {
      setError((e as Error).message || "Stop failed");
      setStopping(false);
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
              onClick={() => void clickStop()}
              disabled={stopping}
              title="Stop this run and its tool processes"
            >
              {stopping ? "Stopping…" : "Stop"}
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
      {error && <div className="sy-run-strip-error" role="alert">{error}</div>}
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
                  + (s.status === "not_delivered" ? " sy-run-strip-badge--missed" : "")
                }
              >
                {steerBadge(s.status)}
              </span>
              {s.status === "not_delivered" && onFollowUp && (
                <button
                  type="button"
                  className="sy-run-strip-btn"
                  onClick={() => onFollowUp(s.text)}
                >
                  Send as follow-up
                </button>
              )}
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
