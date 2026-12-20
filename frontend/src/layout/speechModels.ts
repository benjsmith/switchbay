/** Speech-model catalog and dropdown helpers for Settings → Local voice. */

export type SpeechModelRow = {
  id: string;
  installed: boolean;
  size: number;
  default: boolean;
};

export const DEFAULT_SPEECH_MODEL = "large-v3-turbo-q5_0";

/** Pinned Whisper ids the daemon always advertises, even before models land. */
export const DEFAULT_SPEECH_MODELS: SpeechModelRow[] = [
  { id: "large-v3-turbo-q5_0", installed: false, size: 574_041_195, default: true },
  { id: "small-q5_1", installed: false, size: 190_085_487, default: false },
  { id: "base-q5_1", installed: false, size: 59_707_625, default: false },
];

const SPEECH_MODEL_LABELS: Record<string, string> = {
  "large-v3-turbo-q5_0": "Whisper large-v3 turbo",
  "small-q5_1": "Whisper small",
  "base-q5_1": "Whisper base",
};

export function formatSpeechModelSize(bytes: number): string {
  if (!Number.isFinite(bytes) || bytes <= 0) return "";
  const mb = bytes / (1024 * 1024);
  if (mb >= 100) return `${Math.round(mb)} MB`;
  if (mb >= 10) return `${mb.toFixed(0)} MB`;
  return `${mb.toFixed(1)} MB`;
}

export function speechModelOptionLabel(row: SpeechModelRow): string {
  const name = SPEECH_MODEL_LABELS[row.id] ?? row.id;
  const bits = [name === row.id ? row.id : `${name} · ${row.id}`];
  if (row.default) bits.push("default");
  bits.push(row.installed ? "installed" : "not on disk");
  const size = formatSpeechModelSize(row.size);
  if (size) bits.push(size);
  return bits.join(" · ");
}

function asRow(raw: unknown): SpeechModelRow | null {
  if (!raw || typeof raw !== "object") return null;
  const row = raw as Record<string, unknown>;
  const id = String(row.id ?? "").trim();
  if (!id) return null;
  return {
    id,
    installed: Boolean(row.installed),
    size: typeof row.size === "number" && Number.isFinite(row.size) ? row.size : 0,
    default: Boolean(row.default) || id === DEFAULT_SPEECH_MODEL,
  };
}

/**
 * Build a non-empty option list for the speech-model <select>.
 *
 * Uninstalled models stay listed when download is locked or the voice
 * extra is missing — hiding them produced an empty dropdown. An empty
 * or missing API list falls back to the pinned catalog.
 */
export function speechModelChoices(
  models: unknown,
  selected?: string | null,
): SpeechModelRow[] {
  const source = Array.isArray(models) ? models : [];
  const seen = new Set<string>();
  const out: SpeechModelRow[] = [];
  for (const raw of source) {
    const row = asRow(raw);
    if (!row || seen.has(row.id)) continue;
    seen.add(row.id);
    out.push(row);
  }
  const catalog = out.length > 0 ? out : DEFAULT_SPEECH_MODELS.map((row) => ({ ...row }));
  const chosen = String(selected ?? "").trim();
  if (chosen && !catalog.some((row) => row.id === chosen)) {
    catalog.unshift({
      id: chosen,
      installed: false,
      size: 0,
      default: chosen === DEFAULT_SPEECH_MODEL,
    });
  }
  return catalog.length > 0 ? catalog : DEFAULT_SPEECH_MODELS.map((row) => ({ ...row }));
}

export function selectedSpeechModel(
  selected: string | null | undefined,
  choices: SpeechModelRow[],
): string {
  const chosen = String(selected ?? "").trim();
  if (chosen && choices.some((row) => row.id === chosen)) return chosen;
  const fallback = choices.find((row) => row.default) ?? choices[0];
  return fallback?.id ?? DEFAULT_SPEECH_MODEL;
}
