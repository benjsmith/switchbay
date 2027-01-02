import { useEffect, useRef, useState } from "react";
import { MARS_HOPPER_SANDBOX, MARS_HOPPER_SRC } from "./marsHopper";

/**
 * Hopper tab — shows the public Mars Hopper game in a sandboxed iframe.
 * The src is a hardcoded constant. The tab has no URL bar, no fullscreen
 * link, and does not read the frame or listen for messages from it.
 *
 * CSP can allow the github.io origin but cannot pin a path, and this app
 * cannot read a cross-origin frame's location. After the first load, any
 * later load means the frame navigated, so the iframe is reset to the
 * fixed game URL.
 *
 * Armed via Settings → "fire thrusters?"; closable via the tab's own
 * close button or by flipping the toggle off.
 */
export default function ThrustersTab() {
  const [closing, setClosing] = useState(false);
  const frameRef = useRef<HTMLIFrameElement | null>(null);
  const seenFirstLoad = useRef(false);
  const resetting = useRef(false);

  useEffect(() => {
    const frame = frameRef.current;
    if (!frame) return;
    const onLoad = () => {
      if (!seenFirstLoad.current) {
        seenFirstLoad.current = true;
        return;
      }
      if (resetting.current) {
        resetting.current = false;
        return;
      }
      resetting.current = true;
      frame.src = MARS_HOPPER_SRC;
    };
    frame.addEventListener("load", onLoad);
    return () => frame.removeEventListener("load", onLoad);
  }, []);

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
        ref={frameRef}
        className="sy-report-frame"
        title="Mars Hopper"
        data-hopper-frame=""
        src={MARS_HOPPER_SRC}
        sandbox={MARS_HOPPER_SANDBOX}
        referrerPolicy="no-referrer"
        allow=""
      />
    </div>
  );
}
