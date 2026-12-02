import { describe, expect, it } from "vitest";

import {
  completionBand,
  completionColor,
  COMPLETION_BANDS,
} from "../completionColors";

describe("completionBand + completionColor", () => {
  describe("band classification boundaries", () => {
    it("classifies 0–70 as needs_improvement (#D32F2F)", () => {
      expect(completionBand(0).key).toBe("needs_improvement");
      expect(completionBand(35).key).toBe("needs_improvement");
      expect(completionBand(70).key).toBe("needs_improvement");
      expect(completionColor(70)).toBe("#D32F2F");
    });

    it("classifies >70 to 90 as average (#F57C00)", () => {
      expect(completionBand(70.01).key).toBe("average");
      expect(completionBand(80).key).toBe("average");
      expect(completionBand(90).key).toBe("average");
      expect(completionColor(90)).toBe("#F57C00");
    });

    it("classifies >90 to <95 as good (#5DBB8A)", () => {
      expect(completionBand(90.01).key).toBe("good");
      expect(completionBand(92).key).toBe("good");
      expect(completionBand(94).key).toBe("good");
      expect(completionBand(94.99).key).toBe("good");
      expect(completionColor(94)).toBe("#5DBB8A");
    });

    it("classifies ≥95 as excellent (#17A578)", () => {
      expect(completionBand(95).key).toBe("excellent");
      expect(completionBand(97).key).toBe("excellent");
      expect(completionBand(100).key).toBe("excellent");
      expect(completionColor(100)).toBe("#17A578");
    });
  });

  describe("non-numeric and edge cases", () => {
    it("treats non-finite numbers as 0 (needs_improvement)", () => {
      expect(completionBand(NaN).key).toBe("needs_improvement");
      expect(completionBand(Infinity).key).toBe("needs_improvement");
      expect(completionBand(-Infinity).key).toBe("needs_improvement");
    });

    it("treats negative numbers as 0 (needs_improvement)", () => {
      expect(completionBand(-5).key).toBe("needs_improvement");
    });

    it("accepts values >100 (classifies as excellent if ≥95)", () => {
      expect(completionBand(150).key).toBe("excellent");
    });
  });

  describe("band metadata", () => {
    it("exports exactly 4 bands with all required fields", () => {
      expect(COMPLETION_BANDS).toHaveLength(4);
      COMPLETION_BANDS.forEach((band) => {
        expect(band).toHaveProperty("key");
        expect(band).toHaveProperty("label");
        expect(band).toHaveProperty("color");
        expect(typeof band.key).toBe("string");
        expect(typeof band.label).toBe("string");
        expect(typeof band.color).toBe("string");
      });
    });

    it("colors are valid hex strings", () => {
      const hexRegex = /^#[0-9A-F]{6}$/i;
      COMPLETION_BANDS.forEach((band) => {
        expect(band.color).toMatch(hexRegex);
      });
    });

    it("keys match the expected band names", () => {
      const expectedKeys = [
        "needs_improvement",
        "average",
        "good",
        "excellent",
      ];
      expect(COMPLETION_BANDS.map((b) => b.key)).toEqual(expectedKeys);
    });
  });
});
