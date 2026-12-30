type Item = {
  id: string;
  label: string;
};

type Props = {
  items: Item[];
  active: string;
  onSelect: (id: string) => void;
  label: string;
};

/** Bottom pane switcher for phone layouts. Hidden on desktop via CSS. */
export default function MobilePaneNav({ items, active, onSelect, label }: Props) {
  return (
    <nav className="sy-mobile-nav" aria-label={label}>
      {items.map((item) => (
        <button
          key={item.id}
          type="button"
          className={"sy-mobile-nav-btn" + (item.id === active ? " sy-mobile-nav-btn--on" : "")}
          aria-current={item.id === active ? "page" : undefined}
          onClick={() => onSelect(item.id)}
        >
          {item.label}
        </button>
      ))}
    </nav>
  );
}
