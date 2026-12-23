import { describe, expect, it } from "vitest";
import { isAppleMobile, shouldShowInstallHint } from "./install";

const IPHONE = "Mozilla/5.0 (iPhone; CPU iPhone OS 18_2 like Mac OS X) AppleWebKit/605.1.15 Mobile/15E148";
const MAC = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 Safari/605.1.15";

describe("install hint", () => {
  it("knows iPhones and iPads, not Macs", () => {
    expect(isAppleMobile(IPHONE, 5)).toBe(true);
    expect(isAppleMobile(MAC, 5)).toBe(true);    // iPadOS
    expect(isAppleMobile(MAC, 0)).toBe(false);
    expect(isAppleMobile("Mozilla/5.0 (Linux; Android 15)", 5)).toBe(false);
  });
  it("shows once, only in the browser, until dismissed", () => {
    const base = { userAgent: IPHONE, maxTouchPoints: 5, standalone: false, dismissed: false };
    expect(shouldShowInstallHint(base)).toBe(true);
    expect(shouldShowInstallHint({ ...base, standalone: true })).toBe(false);
    expect(shouldShowInstallHint({ ...base, dismissed: true })).toBe(false);
  });
});
