import { useState } from "react";
import { MARS_HOPPER_SANDBOX, MARS_HOPPER_SRC } from "./marsHopper";

/**
 * Hopper tab — shows the public Mars Hopper game in a sandboxed iframe.
 * The src is a hardcoded constant. The tab has no URL bar, no fullscreen
 * link, and does not read the frame or listen for messages from it.
 *
 * Armed via Settings → "fire thrusters?"; closable via the tab's own
 * close button or by flipping the toggle off.
 */
export default function ThrustersTab() {
  const [closing, setClosing] = useState(false);

  const close = async () => {
    setClosing(true);
    try {
      await fetch("/api/easter/thrusters/close", { method: "POST" });
    } catch {
      setClosing(false);
    }
  };

  return (
    <div className="sy-report-host">
      <div className="sy-report-bar">
        <span className="sy-report-title">Mars Hopper</span>
        <button
          className="sy-report-pop"
          type="button"
          style={{ marginLeft: 0, cursor: "pointer" }}
          onClick={() => void close()}
          disabled={closing}
          title="Close Mars Hopper"
        >
          Close
        </button>
      </div>
      <iframe
        className="sy-report-frame"
        title="Mars Hopper"
        src={MARS_HOPPER_SRC}
        sandbox={MARS_HOPPER_SANDBOX}
        referrerPolicy="no-referrer"
        allow=""
      />
    </div>
  );
}
