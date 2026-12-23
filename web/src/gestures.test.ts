import { describe, expect, it } from "vitest";
import { isSwipe, shouldDismiss } from "./gestures";

describe("swipe to dismiss", () => {
  it("closes on a long drag or a quick flick, not a nudge", () => {
    expect(shouldDismiss(120, 400, 300)).toBe(true);   // past 35% of the panel
    expect(shouldDismiss(60, 80, 300)).toBe(true);     // a flick
    expect(shouldDismiss(60, 600, 300)).toBe(false);   // slow and short
    expect(shouldDismiss(20, 10, 300)).toBe(false);    // too short even if fast
    expect(shouldDismiss(-50, 50, 300)).toBe(false);   // the wrong way
  });
  it("tells a sideways swipe from a scroll", () => {
    expect(isSwipe("left", -40, 5)).toBe(true);
    expect(isSwipe("left", -40, 60)).toBe(false);      // mostly vertical: a scroll
    expect(isSwipe("left", 40, 0)).toBe(false);        // rightward
    expect(isSwipe("down", 3, 50)).toBe(true);
    expect(isSwipe("down", 50, 20)).toBe(false);
  });
});
