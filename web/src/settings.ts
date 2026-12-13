// Per-browser settings, so each person on each device picks their own voice
// and wake word until Forge has accounts.
export type Prefs = {
  voice: string;
  wakeWord: string;
  autoSpeak: boolean;
  handsFree: boolean;
};

const KEY = "forge.prefs";

export function loadPrefs(defaults: Partial<Prefs> = {}): Prefs {
  const base: Prefs = { voice: "bm_george", wakeWord: "jarvis", autoSpeak: false, handsFree: false, ...defaults };
  try {
    return { ...base, ...JSON.parse(localStorage.getItem(KEY) ?? "{}") };
  } catch {
    return base;
  }
}

export function savePrefs(p: Prefs): void {
  localStorage.setItem(KEY, JSON.stringify(p));
}
