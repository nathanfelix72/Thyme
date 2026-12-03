import assert from "node:assert/strict";
import { test } from "node:test";

import { MAX_COMMENT_CHARS, commentLength, commentProblem, counterLabel, formatCommentDate, hasComments, normalizeComment } from "../src/modules/comments/commentRules.ts";

test("only library recipes have comments", () => {
  assert.equal(hasComments("thyme-R0012"), true);
  assert.equal(hasComments("3f2b8c1e-0000-4000-8000-000000000000"), false);
});

test("trimming and counting match the server", () => {
  assert.equal(normalizeComment("  hi\r\nthere  "), "hi\nthere");
  assert.equal(commentLength("  hi  "), 2);
  assert.equal(commentLength("a".repeat(1000) + "   "), 1000);
  assert.equal(commentLength("\u{1F44D}"), 1);  // an emoji is one character
  assert.equal(counterLabel("hello"), "5/1000");
});

test("what can't be posted", () => {
  assert.equal(commentProblem("Lovely."), null);
  assert.equal(commentProblem("Great!\n\nMade it twice \u{1F468}\u200d\u{1F469}\u200d\u{1F467} thanks"), null);  // line breaks and emoji joiners are fine
  assert.equal(commentProblem("<b>html</b> is just text"), null);
  assert.equal(commentProblem("   "), "Write a comment.");
  assert.equal(commentProblem("a".repeat(MAX_COMMENT_CHARS)), null);
  assert.match(commentProblem("a".repeat(MAX_COMMENT_CHARS + 1)) ?? "", /1000 characters \(1001 written\)/);
  for (const bad of ["bell\x07", "tab\there", "nul\x00", "esc\x1b[0m", "rtl \u202etxt", "zero\u200bwidth", "bom\ufeffx", "sep\u2028x", "soft\u00adhyphen"]) {
    assert.equal(commentProblem(bad), "Comments can only contain plain text.", JSON.stringify(bad));
  }
});

test("dates read naturally", () => {
  const now = new Date("2030-03-05T12:00:00Z");
  assert.equal(formatCommentDate("2030-03-05T11:59:40Z", now), "just now");
  assert.equal(formatCommentDate("2030-03-05T11:55:00Z", now), "5 min ago");
  assert.equal(formatCommentDate("2030-03-05T09:00:00Z", now), "3 h ago");
  assert.equal(formatCommentDate("2030-03-04T09:00:00Z", now), "Yesterday");
  assert.equal(formatCommentDate("2030-02-20T09:00:00Z", now), "Feb 20");
  assert.equal(formatCommentDate("2029-02-20T09:00:00Z", now), "Feb 20, 2029");
  assert.equal(formatCommentDate("garbage", now), "");
});
