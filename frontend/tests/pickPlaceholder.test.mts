// Run with `npm test`. Plain Node, no browser: pickPlaceholder.ts has no React in it.
import assert from "node:assert/strict";
import { test } from "node:test";

import { STICKER_KINDS } from "../src/modules/rag/illustrations/kinds.ts";
import { isStickerKind, placeholderKind } from "../src/modules/rag/pickPlaceholder.ts";

const kind = (r: Parameters<typeof placeholderKind>[0]) => placeholderKind(r);

test("there are 15 sticker kinds", () => {
  assert.equal(STICKER_KINDS.length, 15);
  assert.deepEqual([...STICKER_KINDS].sort(), ["bread", "breakfast", "cookies", "default", "dessert", "drink", "meat", "pasta", "poultry", "rice", "salad", "sauce", "seafood", "soup", "veg"]);
});

test("a kind the user chose beats everything else", () => {
  assert.equal(kind({ title: "Tomato Soup", tags: ["soup"], dish_type: "soup", dish_type_user: "dessert" }), "dessert");
  assert.equal(kind({ title: "Anything", dish_type_user: "drink" }), "drink");
});

test("the user can choose the generic sticker, and it sticks", () => {
  assert.equal(kind({ title: "Tomato Soup", tags: ["soup"], dish_type: "soup", dish_type_user: "default" }), "default");
});

test("the AI's dish_type beats tags and title keywords", () => {
  assert.equal(kind({ title: "Chicken Soup", tags: ["soup"], dish_type: "pasta" }), "pasta");
  assert.equal(kind({ title: "Chicken Soup", dish_type: "dessert" }), "dessert");
});

test("tags beat title keywords when there is no dish_type", () => {
  assert.equal(kind({ title: "Chicken Soup", tags: ["dessert"] }), "dessert");
  assert.equal(kind({ title: "Anything", tags: ["appetizer", "main course", "salad", "side dish"] }), "salad"); // the more specific tag wins
});

test("title keywords are used when there are no usable tags", () => {
  assert.equal(kind({ title: "Chicken Noodle Soup" }), "soup");
  assert.equal(kind({ title: "Chicken", tags: ["main course"] }), "poultry"); // a vague tag says nothing: the title decides
});

test("a recipe with nothing to go on gets the default", () => {
  assert.equal(kind({ title: "Mystery Thing" }), "default");
  assert.equal(kind({ title: "Mystery Thing", tags: [] }), "default");
});

test("values that are not one of the 15 kinds are ignored, not trusted", () => {
  for (const bad of ["pizza", "", "SOUP", " soup", null, undefined]) {
    assert.equal(kind({ title: "Beef Stew", dish_type: bad, dish_type_user: bad }), "soup", `ignored: ${JSON.stringify(bad)}`); // falls through to the title keyword
  }
  assert.equal(isStickerKind("soup"), true);
  assert.equal(isStickerKind("pizza"), false);
  assert.equal(isStickerKind(5), false);
});

test("recipes WITHOUT dish_type (everything imported before this feature) use the keyword picker as before", () => {
  const cases: [string, string[], string][] = [
    ["Chocolate Chip Cookies", [], "cookies"], ["Fudgy Brownies", [], "cookies"], ["Lemon Bars", [], "cookies"],
    ["Spaghetti Carbonara", [], "pasta"], ["Beef Lasagna", [], "pasta"], ["Mac and Cheese", [], "pasta"], ["Kimchi Ramen", [], "pasta"],
    ["Cilantro Lime Rice", [], "rice"], ["Mushroom Risotto", [], "rice"], ["Burrito Bowl", [], "rice"],
    ["Roast Chicken", [], "poultry"], ["Smoked Turkey", [], "poultry"],
    ["Pulled Pork", [], "meat"], ["Ribeye Steak", [], "meat"], ["Smash Burgers", [], "meat"],
    ["Lemon Salmon", [], "seafood"], ["Garlic Shrimp", [], "seafood"], ["Fish Tacos", [], "seafood"],
    ["Roasted Vegetables", [], "veg"], ["Mashed Potatoes", [], "veg"], ["Sweet Potato Fries", [], "veg"],
    ["Mango Smoothie", [], "drink"], ["Pink Lemonade", [], "drink"], ["Iced Tea", [], "drink"],
    ["Greek Salad", [], "salad"], ["Pumpkin Pancakes", [], "breakfast"], ["Apple Pie", [], "dessert"],
    ["Shepherd's Pie", [], "meat"], ["Chicken Pot Pie", [], "poultry"], ["Egg Rolls", [], "default"],
    ["Marinara Sauce", [], "sauce"], ["Garlic Aioli", [], "sauce"],
  ];
  for (const [title, tags, want] of cases) assert.equal(kind({ title, tags }), want, title);
});

test("bread keywords include biscuit, roll, muffin and scone", () => {
  for (const title of ["Buttermilk Biscuits", "Biscuit Bake", "Dinner Rolls", "Soft Roll", "Blueberry Muffins", "Bran Muffin", "Cheddar Scones", "Lemon Scone", "Cinnamon Rolls"]) {
    assert.equal(kind({ title }), "bread", title);
  }
  assert.equal(kind({ title: "Egg Rolls" }), "default"); // "roll" must not catch savoury rolls
  assert.equal(kind({ title: "Spring Rolls" }), "default");
});
