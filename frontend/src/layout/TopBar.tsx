import HelpButton from "./HelpButton";
import PasteboardButton from "./PasteboardButton";
import RunningTasksButton from "./RunningTasksButton";
import SettingsButton from "./SettingsButton";
import WorkspaceSwitcher from "./WorkspaceSwitcher";
import type { Workspaces } from "../ws";

type Props = {
  workspaces: Workspaces;
  modeName: string;
  hydrating?: boolean;
  onOpenSettings: () => void;
  onOpenHelp: () => void;
};

export default function TopBar({ workspaces, modeName, hydrating = false, onOpenSettings, onOpenHelp }: Props) {
  return (
    <>
      <span className="sy-brand">Switch Bay</span>
      <WorkspaceSwitcher workspaces={workspaces} modeName={modeName} hydrating={hydrating} />
      <span className="sy-spacer" />
      <RunningTasksButton />
      <PasteboardButton />
      <HelpButton onClick={onOpenHelp} />
      <SettingsButton onClick={onOpenSettings} />
    </>
  );
}
