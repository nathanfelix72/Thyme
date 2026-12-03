// Run with `npm test`. The case table is SHARED with the server's rules
// (backend/tests/fixtures/input_detection.json, used by backend/tests/test_input_detect.py), so the
// browser's "Detected: ..." line and the server's routing cannot drift apart.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";

import { ACCEPT, classifyInput, describeInput, normalizeUrl, summarizeFiles } from "../src/modules/rag/detectInput.ts";

type Case = { name: string; input: string; kind: string; web: string[]; drive: string[]; social: string[]; override?: "web" | "drive" | "text" };
const CASES: Case[] = JSON.parse(readFileSync(new URL("../../backend/tests/fixtures/input_detection.json", import.meta.url), "utf8"));

test("the shared table is big enough and covers every kind", () => {
  assert.ok(CASES.length >= 40);
  assert.deepEqual([...new Set(CASES.map((c) => c.kind))].sort(), ["empty", "json", "links", "text"]);
});

for (const c of CASES) {
  test(`shared case: ${c.name}`, () => {
    const got = classifyInput(c.input, c.override ?? "");
    assert.deepEqual(got, { kind: c.kind, web: c.web, drive: c.drive, social: c.social });
  });
}

test("a domain with a path is a website; plain words with a dot are text", () => {
  assert.equal(normalizeUrl("allrecipes.com/recipe/123"), "https://allrecipes.com/recipe/123");
  for (const text of ["e.g.", "1.5 cups", "1.5/2", "allrecipes.com", "recipe.txt", "3.5oz/100g"]) assert.equal(normalizeUrl(text), null, text);
  assert.equal(classifyInput("1.5 cups").kind, "text");
  assert.equal(classifyInput("e.g.").kind, "text");
});

test("describes what was given", () => {
  const none = classifyInput("");
  const f = (...names: string[]) => names.map((name) => ({ name }));
  assert.equal(describeInput([], none), null);
  assert.equal(describeInput(f("a.pdf", "b.docx", "c.csv", "d.zip"), none), "Detected: 3 files, 1 zip");
  assert.equal(describeInput(f("a.pdf"), none), "Detected: 1 file");
  assert.equal(describeInput([], classifyInput("https://a.example/r")), "Detected: recipe website");
  assert.equal(describeInput([], classifyInput("https://a.example/1\nb.example/2")), "Detected: 2 recipe websites");
  assert.equal(describeInput([], classifyInput("https://drive.google.com/drive/folders/1AbCdEfGhIjKlMnOp")), "Detected: Google Drive folder");
  assert.equal(describeInput([], classifyInput("https://docs.google.com/document/d/1AbCdEfGhIjKlMnOp/edit")), "Detected: Google Drive link");
  assert.equal(describeInput([], classifyInput("Pumpkin Cookies\n2 cups flour")), "Detected: pasted recipe text");
  assert.equal(describeInput([], classifyInput('{"@type":"Recipe"}')), "Detected: pasted JSON recipe");
  assert.equal(describeInput([], classifyInput("https://youtu.be/x")), "Detected: 1 social link (can't import yet)");
  assert.equal(describeInput(f("a.pdf", "p.jpg"), classifyInput("https://a.example/r")), "Detected: 1 file, 1 photo + recipe website");
  assert.equal(describeInput(f("clip.mov"), none), "Detected: 1 not supported");
});

test("files are sorted by type, case-insensitively", () => {
  const s = summarizeFiles([{ name: "A.PDF" }, { name: "b.JSON" }, { name: "c.ZIP" }, { name: "d.HEIC" }, { name: "e.png" }, { name: "f.mov" }, { name: "noext" }]);
  assert.deepEqual(s, { files: 2, zips: 1, photos: 2, unsupported: [".mov", "noext"] });
  for (const ext of [".zip", ".json", ".docx", ".xlsx", ".csv", ".pdf", ".txt", ".md", ".jpg", ".heic"]) assert.ok(ACCEPT.includes(ext), ext);
});
