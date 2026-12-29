type Props = {
  svg: string | null | undefined;
  color: string;
  title: string;
  onClick: () => void;
};

export default function Gemstone({ svg, color, title, onClick }: Props) {
  return (
    <button
      type="button"
      className="sy-gemstone"
      style={{ color }}
      title={title}
      aria-label={title}
      aria-haspopup="listbox"
      data-testid="product-gemstone"
      onClick={onClick}
    >
      <svg className="sy-gemstone-facet" viewBox="0 0 32 32" aria-hidden="true">
        <polygon points="16,1.5 29.5,9 29.5,23 16,30.5 2.5,23 2.5,9" />
        <polygon points="16,1.5 16,30.5" />
        <polygon points="2.5,9 29.5,9" />
        <polygon points="2.5,23 29.5,23" />
        <polygon points="2.5,9 16,16 29.5,9" />
        <polygon points="2.5,23 16,16 29.5,23" />
      </svg>
      <span
        className="sy-gemstone-glyph"
        aria-hidden="true"
        dangerouslySetInnerHTML={{ __html: svg || "" }}
      />
    </button>
  );
}
