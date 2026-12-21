import type { PreviewCapturedError } from "../../lib/livePreview";
import { previewErrorListView, previewErrorTimestampIso } from "../../lib/livePreview";

type Props = {
  errors: PreviewCapturedError[];
  busy?: boolean;
  onSend: (error: PreviewCapturedError) => void;
  onClear: () => void;
  onClose: () => void;
};

export default function PreviewErrorList({
  errors, busy, onSend, onClear, onClose,
}: Props) {
  const rows = previewErrorListView(errors);
  return (
    <div className="sy-live-preview-errors" role="dialog" aria-label="Preview errors">
      <div className="sy-live-preview-errors-head">
        <strong>Errors ({rows.length})</strong>
        <div className="sy-live-preview-errors-actions">
          <button
            type="button"
            className="sy-confirm-btn"
            disabled={busy || rows.length === 0}
            onClick={onClear}
          >
            Clear
          </button>
          <button type="button" className="sy-confirm-btn" onClick={onClose}>
            Close
          </button>
        </div>
      </div>
      {rows.length === 0 ? (
        <p className="sy-live-preview-errors-empty">No captured errors.</p>
      ) : (
        <ul className="sy-live-preview-errors-list">
          {rows.map((row, index) => {
            const error = errors[index];
            return (
              <li key={row.id} className="sy-live-preview-errors-item">
                <div className="sy-live-preview-errors-meta">
                  <span className="sy-live-preview-errors-kind">{row.kindLabel}</span>
                  {row.timestamp ? (
                    <time dateTime={previewErrorTimestampIso(error) || undefined}>{row.timestamp}</time>
                  ) : null}
                </div>
                <p className="sy-live-preview-errors-message">{row.message}</p>
                {row.location ? (
                  <p className="sy-live-preview-errors-location">{row.location}</p>
                ) : null}
                <button
                  type="button"
                  className="sy-confirm-btn"
                  disabled={!row.sendText}
                  onClick={() => error && onSend(error)}
                >
                  Send to thread
                </button>
              </li>
            );
          })}
        </ul>
      )}
    </div>
  );
}
