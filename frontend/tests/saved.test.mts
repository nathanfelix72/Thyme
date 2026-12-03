import assert from "node:assert/strict";
import { test } from "node:test";

import { ownerOf, savedRecipes, savedRefs } from "../src/modules/rag/savedView.ts";
import { dismissToast, readToast, showToast } from "../src/modules/rag/toast.ts";

const mark = (id: string, owner: "me" | "shared", saved_at: string | null) => ({ recipe_id: id, recipe_owner: owner, saved: saved_at !== null, saved_at });

test("saved recipes are listed newest saved first, own and Thyme library alike", () => {
  const refs = savedRefs({ a: mark("a", "me", "2030-03-01T10:00:00Z"), b: mark("thyme-b", "shared", "2030-03-02T10:00:00Z"), c: mark("c", "me", null) });
  assert.deepEqual(refs, [{ owner: "shared", id: "thyme-b" }, { owner: "me", id: "a" }]);
  const shown = savedRecipes(refs, [{ recipe_id: "a" }, { recipe_id: "c" }], [{ recipe_id: "thyme-b" }]);
  assert.deepEqual(shown.map((r) => [r.recipe_id, r.recipe_owner]), [["thyme-b", "shared"], ["a", "me"]]);
  assert.deepEqual(savedRecipes(refs, [], []), []);  // a deleted recipe just drops out
  assert.equal(ownerOf("thyme-b"), "shared");
  assert.equal(ownerOf("3a5c"), "me");
});

test("the toast keeps its Undo until dismissed", () => {
  let undone = 0;
  showToast("Saved for later", () => (undone += 1));
  readToast()!.undo!();
  assert.equal(undone, 1);
  assert.equal(readToast()!.message, "Saved for later");
  dismissToast();
  assert.equal(readToast(), null);
});
