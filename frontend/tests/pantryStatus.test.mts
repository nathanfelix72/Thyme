import assert from "node:assert/strict";
import { test } from "node:test";

import { pantryStatus } from "../src/modules/rag/pantryStatus.ts";

test("status line wording", () => {
  assert.equal(pantryStatus([]), "You have everything");
  assert.equal(pantryStatus(["eggs", "parsley"]), "Missing: eggs, parsley");
  assert.equal(pantryStatus(["eggs"]), "Missing: eggs");
});
