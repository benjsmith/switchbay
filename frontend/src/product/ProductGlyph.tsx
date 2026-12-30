type Props = {
  svg: string | null | undefined;
  color: string;
  size?: number;
  title?: string;
};

export default function ProductGlyph({ svg, color, size = 20, title }: Props) {
  return (
    <span
      className="sy-ps-glyph"
      title={title}
      style={{ color, width: size, height: size }}
      aria-hidden={title ? undefined : true}
      dangerouslySetInnerHTML={{ __html: svg || "" }}
    />
  );
}
