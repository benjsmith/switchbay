/** Autocomplete and Editor helpers for `/prompts` and the JSONL file. */

export const PROMPTS_EDITOR_PATH = "switchbay-config/prompts.jsonl";

export type PromptVarInfo = {
  name: string;
  description: string;
  vars: string[];
};

export type PromptSectionInfo = {
  name: string;
  prompts: PromptVarInfo[];
};

export type PromptsCatalogue = {
  path?: string;
  editor_path?: string;
  sections: PromptSectionInfo[];
  errors?: string[];
};

export type PromptSuggestion = {
  name: string;
  aliases: string[];
  description: string;
  insert: string;
  vars?: string[];
};

export type PromptsAc = {
  items: PromptSuggestion[];
  /** When false, Enter sends the composer instead of accepting a row. */
  stealEnter: boolean;
};

export function isPromptsEditorPath(path: string | null | undefined): boolean {
  return path === PROMPTS_EDITOR_PATH;
}

function varsHint(vars: string[]): string {
  if (!vars.length) return "";
  return "needs " + vars.map((v) => `{${v}}`).join(", ");
}

/** Completions for `/prompts …`. Null when the verb menu should run. */
export function promptsAutocomplete(
  input: string,
  catalogue: PromptsCatalogue | null,
): PromptsAc | null {
  if (!catalogue) return null;
  const head = input.split("\n", 1)[0] ?? "";
  if (!head.startsWith("/prompts")) return null;
  if (head === "/prompts") return null;
  if (!head.startsWith("/prompts ") && !head.startsWith("/prompts\t")) {
    return null;
  }
  const trailingSpace = /\s$/.test(head);
  const rest = head.slice("/prompts".length).trim();
  const parts = rest.length ? rest.split(/\s+/) : [];
  const sections = catalogue.sections ?? [];

  if (parts.length === 0 || (parts.length === 1 && !trailingSpace && !rest.includes("["))) {
    const prefix = (parts[0] ?? "").toLowerCase();
    const items = sections
      .filter((s) => !prefix || s.name.toLowerCase().startsWith(prefix))
      .map((s) => ({
        name: s.name,
        aliases: [] as string[],
        description: `${s.prompts.length} prompt${s.prompts.length === 1 ? "" : "s"}`,
        insert: `/prompts ${s.name} `,
      }));
    return { items: items.slice(0, 8), stealEnter: items.length > 0 };
  }

  const sectionName = (parts[0] ?? "").toLowerCase();
  const section = sections.find((s) => s.name.toLowerCase() === sectionName);
  if (!section) {
    return { items: [], stealEnter: false };
  }

  const promptName = (parts[1] ?? "").toLowerCase();
  const exact = section.prompts.find((p) => p.name.toLowerCase() === promptName);
  const listingPrompts = parts.length === 1
    || (parts.length === 2 && !exact && !(parts[1] ?? "").startsWith("["));
  if (listingPrompts) {
    const prefix = (parts[1] ?? "").toLowerCase();
    const items = section.prompts
      .filter((p) => !prefix || p.name.toLowerCase().startsWith(prefix))
      .map((p) => {
        const hint = varsHint(p.vars);
        const desc = [p.description, hint].filter(Boolean).join(" · ");
        return {
          name: p.name,
          aliases: [] as string[],
          description: desc || section.name,
          insert: p.vars.length
            ? `/prompts ${section.name} ${p.name} [`
            : `/prompts ${section.name} ${p.name} `,
          vars: p.vars,
        };
      });
    return { items: items.slice(0, 8), stealEnter: items.length > 0 };
  }

  const prompt = exact;
  if (!prompt) return { items: [], stealEnter: false };
  const hint = varsHint(prompt.vars);
  return {
    items: [{
      name: prompt.name,
      aliases: [],
      description: hint || prompt.description || "ready to run",
      insert: prompt.vars.length && !head.includes("[")
        ? `/prompts ${section.name} ${prompt.name} [`
        : head,
      vars: prompt.vars,
    }],
    stealEnter: false,
  };
}
