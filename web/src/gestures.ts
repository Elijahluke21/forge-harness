// Swipe handling for the chat list and the sheets, the way iOS does it:
// the panel follows your finger, and letting go far or fast enough closes it.
import { useEffect, type RefObject } from "react";

export type Axis = "left" | "down";

/** Should a drag of `distance` px in `ms` close a panel `size` px across? */
export function shouldDismiss(distance: number, ms: number, size: number): boolean {
  if (distance <= 0) return false;
  const speed = distance / Math.max(ms, 1);          // px per ms
  return distance > size * 0.35 || (speed > 0.5 && distance > 30);
}

/** Is this the start of a swipe in `axis`, rather than a scroll the other way? */
export function isSwipe(axis: Axis, dx: number, dy: number): boolean {
  const along = axis === "left" ? -dx : dy;
  const across = axis === "left" ? Math.abs(dy) : Math.abs(dx);
  return along > 8 && along > across * 1.2;
}

/**
 * Drag `ref` toward `axis` to dismiss it. `enabled` turns it off while closed.
 * For "down" sheets the drag only starts when the sheet is scrolled to the top.
 */
export function useSwipeToDismiss(ref: RefObject<HTMLElement | null>, axis: Axis, onDismiss: () => void, enabled = true) {
  useEffect(() => {
    const el = ref.current;
    if (!el || !enabled) return;
    let x0 = 0, y0 = 0, t0 = 0, active = false, decided = false, distance = 0;

    const set = (px: number, animate: boolean) => {
      el.style.transition = animate ? "" : "none";
      el.style.transform = px ? (axis === "left" ? `translateX(${-px}px)` : `translateY(${px}px)`) : "";
    };
    const start = (e: TouchEvent) => {
      if (e.touches.length !== 1) return;
      if (axis === "down" && el.scrollTop > 0) return;
      x0 = e.touches[0].clientX; y0 = e.touches[0].clientY; t0 = e.timeStamp;
      active = true; decided = false; distance = 0;
    };
    const move = (e: TouchEvent) => {
      if (!active) return;
      const dx = e.touches[0].clientX - x0, dy = e.touches[0].clientY - y0;
      if (!decided) {
        if (Math.abs(dx) < 8 && Math.abs(dy) < 8) return;
        decided = true;
        if (!isSwipe(axis, dx, dy)) { active = false; return; }
      }
      distance = Math.max(0, axis === "left" ? -dx : dy);
      set(distance, false);
      if (e.cancelable) e.preventDefault();
    };
    const end = (e: TouchEvent) => {
      if (!active) return;
      active = false;
      const size = axis === "left" ? el.offsetWidth : el.offsetHeight;
      if (decided && shouldDismiss(distance, e.timeStamp - t0, size)) {
        onDismiss();
        // Let the closed state take over from where the finger let go.
        requestAnimationFrame(() => set(0, true));
      } else {
        set(0, true);
      }
    };
    el.addEventListener("touchstart", start, { passive: true });
    el.addEventListener("touchmove", move, { passive: false });
    el.addEventListener("touchend", end);
    el.addEventListener("touchcancel", end);
    return () => {
      el.removeEventListener("touchstart", start);
      el.removeEventListener("touchmove", move);
      el.removeEventListener("touchend", end);
      el.removeEventListener("touchcancel", end);
      el.style.transform = "";
      el.style.transition = "";
    };
  }, [ref, axis, onDismiss, enabled]);
}

/** Swipe right from the left edge of `ref` to open the chat list. */
export function useEdgeSwipe(ref: RefObject<HTMLElement | null>, onOpen: () => void, enabled = true) {
  useEffect(() => {
    const el = ref.current;
    if (!el || !enabled) return;
    let x0 = -1, y0 = 0, t0 = 0;
    const start = (e: TouchEvent) => {
      const t = e.touches[0];
      x0 = e.touches.length === 1 && t.clientX < 28 ? t.clientX : -1;
      y0 = t.clientY; t0 = e.timeStamp;
    };
    const end = (e: TouchEvent) => {
      if (x0 < 0) return;
      const t = e.changedTouches[0];
      const dx = t.clientX - x0, dy = t.clientY - y0;
      if (isSwipe("left", -dx, dy) && shouldDismiss(dx, e.timeStamp - t0, 240)) onOpen();
      x0 = -1;
    };
    el.addEventListener("touchstart", start, { passive: true });
    el.addEventListener("touchend", end);
    return () => {
      el.removeEventListener("touchstart", start);
      el.removeEventListener("touchend", end);
    };
  }, [ref, onOpen, enabled]);
}

/** Escape closes the topmost panel on a keyboard. */
export function useEscape(onEscape: () => void, enabled = true) {
  useEffect(() => {
    if (!enabled) return;
    const key = (e: KeyboardEvent) => { if (e.key === "Escape") onEscape(); };
    window.addEventListener("keydown", key);
    return () => window.removeEventListener("keydown", key);
  }, [onEscape, enabled]);
}
