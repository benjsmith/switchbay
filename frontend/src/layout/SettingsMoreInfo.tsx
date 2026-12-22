/** Small "more info" control under a Settings section. */

type Props = {
  section: "models" | "voice" | "agents" | "workspace" | "sharing";
  onClose: () => void;
};

export default function SettingsMoreInfo({ section, onClose }: Props) {
  return (
    <p className="sy-settings-more">
      <button
        type="button"
        className="sy-settings-more-btn"
        onClick={() => {
          onClose();
          window.dispatchEvent(new CustomEvent("sy:settings-more-info", {
            detail: { section },
          }));
        }}
      >
        more info
      </button>
    </p>
  );
}
