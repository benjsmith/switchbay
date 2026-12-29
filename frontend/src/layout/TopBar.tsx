import HelpButton from "./HelpButton";
import PasteboardButton from "./PasteboardButton";
import RunningTasksButton from "./RunningTasksButton";
import SettingsButton from "./SettingsButton";
import WorkspaceSwitcher from "./WorkspaceSwitcher";
import ProductChrome from "../product/ProductChrome";
import type { ProductView, Workspaces } from "../ws";

type Props = {
  workspaces: Workspaces;
  modeName: string;
  hydrating?: boolean;
  product: ProductView;
  onProduct: (next: ProductView) => void;
  onOpenSettings: () => void;
  onOpenHelp: () => void;
};

export default function TopBar({
  workspaces, modeName, hydrating = false, product, onProduct, onOpenSettings, onOpenHelp,
}: Props) {
  return (
    <>
      <ProductChrome product={product} onChanged={onProduct} />
      <WorkspaceSwitcher workspaces={workspaces} modeName={modeName} hydrating={hydrating} />
      <span className="sy-spacer" />
      <RunningTasksButton />
      <PasteboardButton />
      <HelpButton onClick={onOpenHelp} />
      <SettingsButton onClick={onOpenSettings} />
    </>
  );
}
