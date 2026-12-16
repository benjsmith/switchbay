import { useEffect, useState } from "react";
import { loadActPolicy, setActMode, useActPolicy } from "../lib/actPolicy";

type Props = {
  compact?: boolean;
};

const LOCKED = "Browser use and computer use are disabled by admin policy";

export default function ActModeToggles({ compact = false }: Props) {
  const policy = useActPolicy();
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const locked = !policy.admin_allows;

  useEffect(() => {
    const refresh = () => { void loadActPolicy().catch(() => undefined); };
    window.addEventListener("sy-routing-changed", refresh);
    window.addEventListener("sy:llm-changed", refresh);
    return () => {
      window.removeEventListener("sy-routing-changed", refresh);
      window.removeEventListener("sy:llm-changed", refresh);
    };
  }, []);

  const set = async (mode: "browser" | "computer", enabled: boolean) => {
    if (busy || locked) return;
    setBusy(true);
    setErr(null);
    try {
      await setActMode(mode, enabled);
      window.dispatchEvent(new CustomEvent("sy-routing-changed"));
    } catch (e) {
      setErr((e as Error).message);
    } finally {
      setBusy(false);
    }
  };

  const warning = policy.model_warning || "";

  return (
    <span className={"sy-act-modes" + (compact ? "" : " sy-act-modes--stack")}>
      <Mode
        label="Browser"
        aria="Browser use"
        on={policy.browser && !locked}
        locked={locked}
        busy={busy}
        compact={compact}
        onSet={(enabled) => void set("browser", enabled)}
        offTitle={locked ? LOCKED : "Leave browser use off"}
        onTitle={
          locked
            ? LOCKED
            : "Turn on browser use. The assistant uses it only when it is the best way to meet the request."
        }
      />
      <Mode
        label="Computer"
        aria="Computer use"
        on={policy.computer && !locked}
        locked={locked}
        busy={busy}
        compact={compact}
        onSet={(enabled) => void set("computer", enabled)}
        offTitle={locked ? LOCKED : "Leave computer use off"}
        onTitle={
          locked
            ? LOCKED
            : "Turn on computer use. The assistant uses it only when it is the best way to meet the request."
        }
      />
      {err && <span className="sy-act-policy-err" title={err}>save failed</span>}
      {warning && compact && (
        <span className="sy-act-policy-warn" title={warning} aria-label={warning}>⚠</span>
      )}
      {warning && !compact && (
        <div className="sy-rail-pickwarn" role="status">{warning}</div>
      )}
    </span>
  );
}

function Mode({
  label,
  aria,
  on,
  locked,
  busy,
  compact,
  onSet,
  offTitle,
  onTitle,
}: {
  label: string;
  aria: string;
  on: boolean;
  locked: boolean;
  busy: boolean;
  compact: boolean;
  onSet: (enabled: boolean) => void;
  offTitle: string;
  onTitle: string;
}) {
  return (
    <span
      className={"sy-act-policy" + (compact ? " sy-act-policy--compact" : "")}
      role="group"
      aria-label={aria}
    >
      <strong>{label}</strong>
      <button
        type="button"
        className={"sy-act-policy-btn" + (!on ? " sy-act-policy-btn--on" : "")}
        disabled={busy || locked}
        aria-pressed={!on}
        onClick={() => onSet(false)}
        title={offTitle}
      >
        off
      </button>
      <button
        type="button"
        className={"sy-act-policy-btn" + (on ? " sy-act-policy-btn--on" : "")}
        disabled={busy || locked}
        aria-pressed={on}
        onClick={() => onSet(true)}
        title={onTitle}
      >
        on
      </button>
    </span>
  );
}
