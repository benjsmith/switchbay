import type { ReactNode } from "react";

/** Link from a Settings section to the matching Help topic. */

type Section = "models" | "voice" | "agents" | "workspace" | "sharing";

const LABELS: Record<Section, string> = {
  models: "Models",
  voice: "Voice",
  agents: "Agents and tools",
  workspace: "Workspace",
  sharing: "Sharing and history",
};

type Props = {
  section: Section;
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
          window.dispatchEvent(new CustomEvent("sy:open-help", {
            detail: { topic: section },
          }));
        }}
      >
        Help: {LABELS[section]}
      </button>
    </p>
  );
}

export function SettingsSectionLead({ children }: { children: string }) {
  return <p className="sy-settings-section-lead">{children}</p>;
}

export function SettingsAdvanced({ children }: { children: ReactNode }) {
  return (
    <details className="sy-settings-advanced" data-testid="settings-advanced">
      <summary>Advanced</summary>
      {children}
    </details>
  );
}
