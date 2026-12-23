// A sheet over the app: a card on wide screens, a bottom sheet on phones that
// you can swipe down (or tap outside, or press Escape) to close.
import { useRef, type ReactNode } from "react";
import { useEscape, useSwipeToDismiss } from "./gestures";

export function Sheet({ onClose, wide, children, label }: {
  onClose: () => void; wide?: boolean; children: ReactNode; label: string;
}) {
  const ref = useRef<HTMLDivElement | null>(null);
  useSwipeToDismiss(ref, "down", onClose);
  useEscape(onClose);
  return (
    <div className="sheet-bg" onClick={onClose}>
      <div ref={ref} className={`sheet ${wide ? "wide" : ""}`} role="dialog" aria-modal="true" aria-label={label}
        onClick={(e) => e.stopPropagation()}>
        <div className="grabber" aria-hidden="true" />
        {children}
      </div>
    </div>
  );
}
