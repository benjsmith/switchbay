import assert from "node:assert/strict";
import { test } from "node:test";
import {
  DEFAULT_SPEECH_MODEL,
  DEFAULT_SPEECH_MODELS,
  selectedSpeechModel,
  speechModelChoices,
  speechModelOptionLabel,
} from "./speechModels.ts";

test("missing or empty API lists still yield the pinned speech models", () => {
  for (const models of [undefined, null, [], "nope", {}]) {
    const choices = speechModelChoices(models, DEFAULT_SPEECH_MODEL);
    assert.ok(choices.length >= 3, `expected catalog, got ${choices.length}`);
    assert.deepEqual(
      choices.map((row) => row.id),
      DEFAULT_SPEECH_MODELS.map((row) => row.id),
    );
  }
});

test("uninstalled models stay listed when download is locked", () => {
  const choices = speechModelChoices(
    [
      { id: "large-v3-turbo-q5_0", installed: false, size: 10, default: true },
      { id: "small-q5_1", installed: false, size: 5, default: false },
      { id: "base-q5_1", installed: false, size: 2, default: false },
    ],
    "large-v3-turbo-q5_0",
  );
  assert.equal(choices.length, 3);
  assert.ok(choices.every((row) => row.installed === false));
  assert.equal(selectedSpeechModel("large-v3-turbo-q5_0", choices), "large-v3-turbo-q5_0");
});

test("a selected id missing from the catalog is kept so the select is never blank", () => {
  const choices = speechModelChoices(
    [{ id: "small-q5_1", installed: true, size: 5, default: false }],
    "custom-stt",
  );
  assert.equal(choices[0]?.id, "custom-stt");
  assert.equal(selectedSpeechModel("custom-stt", choices), "custom-stt");
});

test("an unknown saved value falls back to the default catalog row", () => {
  const choices = speechModelChoices(DEFAULT_SPEECH_MODELS, "");
  assert.equal(selectedSpeechModel("", choices), DEFAULT_SPEECH_MODEL);
  assert.equal(selectedSpeechModel("no-such-model", choices), DEFAULT_SPEECH_MODEL);
});

test("rows without an id are dropped and duplicates collapse", () => {
  const choices = speechModelChoices(
    [
      { installed: true },
      { id: "  ", installed: true },
      { id: "base-q5_1", installed: true, size: 2, default: false },
      { id: "base-q5_1", installed: false, size: 9, default: false },
    ],
    "base-q5_1",
  );
  assert.deepEqual(choices.map((row) => row.id), ["base-q5_1"]);
  assert.equal(choices[0]?.installed, true);
});

test("option labels name the model, disk state, and never render empty", () => {
  const label = speechModelOptionLabel({
    id: "small-q5_1",
    installed: false,
    size: 190_085_487,
    default: false,
  });
  assert.match(label, /Whisper small/);
  assert.match(label, /small-q5_1/);
  assert.match(label, /not on disk/);
  assert.ok(label.trim().length > 0);
});
