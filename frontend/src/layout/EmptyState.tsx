import type { ReactNode } from "react";

/** Icons drawn in the same 16-unit stroke style as the rail's glyphs. */
const ICONS = {
  page: (
    <>
      <path d="M3.5 2.5h5.5l3.5 3.5v7.5h-9z" />
      <path d="M9 2.5V6h3.5" />
    </>
  ),
  chart: (
    <>
      <path d="M2.5 13.5h11" />
      <path d="M4.5 11V8M8 11V4.5M11.5 11V6.5" />
    </>
  ),
  sketch: (
    <>
      <path d="M3 13l1-3.5L10.5 3l2.5 2.5L6.5 12z" />
      <path d="M9 4.5l2.5 2.5" />
    </>
  ),
} as const;

export type EmptyIcon = keyof typeof ICONS;

type Props = {
  icon: EmptyIcon;
  title: string;
  children?: ReactNode;
  action?: ReactNode;
};

/** Centred placeholder for a tab or pane with nothing to show yet:
 *  icon, one-line title, a short hint and an optional action. */
export default function EmptyState({ icon, title, children, action }: Props) {
  return (
    <div className="sy-empty">
      <div className="sy-empty-icon" aria-hidden="true">
        <svg viewBox="0 0 16 16" width="20" height="20" fill="none"
          stroke="currentColor" strokeWidth="1.4" strokeLinecap="round" strokeLinejoin="round">
          {ICONS[icon]}
        </svg>
      </div>
      <h2 className="sy-empty-title">{title}</h2>
      {children && <div className="sy-empty-hint">{children}</div>}
      {action && <div className="sy-empty-action">{action}</div>}
    </div>
  );
}
