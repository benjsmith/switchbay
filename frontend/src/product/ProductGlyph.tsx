type Props = {
  svg: string | null | undefined;
  color: string;
  title: string;
  onClick: () => void;
};

export default function ProductGlyph({ svg, color, title, onClick }: Props) {
  return (
    <button
      type="button"
      className="sy-product-glyph"
      style={{ color }}
      title={title}
      aria-label={title}
      aria-haspopup="listbox"
      data-testid="product-glyph"
      onClick={onClick}
    >
      <span
        className="sy-product-glyph-mark"
        aria-hidden="true"
        dangerouslySetInnerHTML={{ __html: svg || "" }}
      />
    </button>
  );
}
