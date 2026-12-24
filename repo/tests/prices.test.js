import { describe, expect, test } from "vitest";
import { cheapest, formatToman, priceSpread } from "../src/prices.js";

const offers = [
  { shop: "A", price: 120 },
  { shop: "B", price: 95 },
  { shop: "C", price: 101 },
];

describe("formatToman", () => {
  test("groups thousands", () => {
    expect(formatToman(96_900_000)).toBe("96,900,000 toman");
  });
});

describe("cheapest", () => {
  test("returns the lowest price", () => {
    expect(cheapest(offers).shop).toBe("B");
  });

  test("returns null without offers", () => {
    expect(cheapest([])).toBeNull();
  });
});

describe("priceSpread", () => {
  test("is the gap between the highest and the lowest price", () => {
    expect(priceSpread(offers)).toBe(25);
  });

  test("is zero for a single offer", () => {
    expect(priceSpread([{ shop: "A", price: 1 }])).toBe(0);
  });
});
