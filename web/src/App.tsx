import { useCallback, useEffect, useRef, useState } from "react";
import { api, ApiError, getToken, setToken, stream, type Meta, type Profile, type Project, type VoiceSettings } from "./api";
import { Chat } from "./Chat";
import { useEdgeSwipe, useEscape, useSwipeToDismiss } from "./gestures";
import { ArrowUpIcon, ClockIcon, ComposeIcon, FolderIcon, GearIcon, MenuIcon, MicIcon, PaperclipIcon, StopIcon, WaveIcon } from "./icons";
import { JobsPanel, ProjectsPanel } from "./Panels";
import { currentEnv, dismissInstallHint, shouldShowInstallHint } from "./install";
import { loadPrefs, savePrefs, type Prefs } from "./settings";
import { Sheet } from "./sheet";
import { afterWakeWord, apply, build, empty, MODE_NAMES, waitingApprovals, type Timeline } from "./timeline";
import { HandsFree, micAvailable, PushToTalk, say, SpeechBlocked, stopSpeaking, unlockAudio } from "./voice";

type Gate = "loading" | "token" | "ready" | "down";

const ACCENTS: Record<string, string> = { b: "British", a: "American" };

/** "bm_george" -> "George · British male" */
function voiceLabel(id: string): string {
  const m = /^([ab])([mf])_(\w+)$/.exec(id);
  if (!m) return id;
  const name = m[3].charAt(0).toUpperCase() + m[3].slice(1);
  return `${name} · ${ACCENTS[m[1]]} ${m[2] === "m" ? "male" : "female"}`;
}

function TokenScreen({ onDone, wrong }: { onDone: () => void; wrong: boolean }) {
  const [value, setValue] = useState("");
  return (
    <div className="gate">
      <div className="orb big" />
      <h1>Jarvis</h1>
      <p>Enter the access token you set as FORGE_SERVER_TOKEN on the engine.</p>
      {wrong && <p className="error-text">That token didn't work.</p>}
      <form
        onSubmit={(e) => {
          e.preventDefault();
          setToken(value.trim());
          onDone();
        }}
      >
        <input type="password" autoFocus value={value} onChange={(e) => setValue(e.target.value)} placeholder="Access token" />
        <button type="submit" disabled={!value.trim()}>Connect</button>
      </form>
    </div>
  );
}

/** What Jarvis knows about the person, saved on the server and read at the start of each chat. */
function AboutYou() {
  const [profile, setProfile] = useState<Profile>();
  const [text, setText] = useState("");
  const [status, setStatus] = useState("");
  useEffect(() => {
    api.profile().then((p) => { setProfile(p); setText(p.text); }).catch(() => setStatus("Couldn't load this right now."));
  }, []);
  if (!profile) return status ? <p className="hint">{status}</p> : null;
  const changed = text.trim() !== profile.text;
  const save = async () => {
    setStatus("Saving…");
    try {
      const p = await api.saveProfile(text);
      setProfile(p); setText(p.text);
      setStatus("Saved. New chats will know this.");
    } catch (e) {
      setStatus(e instanceof Error ? e.message : "Couldn't save.");
    }
  };
  return (
    <div className="about-you">
      <label>About you{profile.name ? ` (${profile.name})` : ""}
        <textarea rows={5} maxLength={profile.max_chars} value={text}
          placeholder="Where you live, your family, your work, how you like answers…"
          onChange={(e) => { setText(e.target.value); setStatus(""); }} />
      </label>
      <div className="about-you-foot">
        <span className={status.startsWith("Saved") ? "hint ok" : "hint"}>{status || "Jarvis reads this at the start of every chat."}</span>
        <button className="ghost" disabled={!changed} onClick={save}>Save</button>
      </div>
    </div>
  );
}

function SettingsPanel({ prefs, setPrefs, voice, info, onClose, onSignOut }: {
  prefs: Prefs; setPrefs: (p: Prefs) => void; voice?: VoiceSettings; info?: Record<string, any>;
  onClose: () => void; onSignOut: () => void;
}) {
  const voices = voice?.voices ?? [prefs.voice];
  return (
    <Sheet onClose={onClose} label="Settings">
        <h2>Settings</h2>
        <label>Voice
          <select value={prefs.voice} onChange={(e) => setPrefs({ ...prefs, voice: e.target.value })}>
            {voices.map((v) => <option key={v} value={v}>{voiceLabel(v)}</option>)}
          </select>
        </label>
        <button className="ghost" onClick={() => { unlockAudio(); say("Good evening. All systems are ready.", prefs.voice).catch(() => {}); }}>Play a sample</button>
        <label>Wake word
          <input value={prefs.wakeWord} onChange={(e) => setPrefs({ ...prefs, wakeWord: e.target.value })} />
        </label>
        <AboutYou />
        <label className="row"><input type="checkbox" checked={prefs.autoSpeak} onChange={(e) => setPrefs({ ...prefs, autoSpeak: e.target.checked })} /> Read every answer aloud</label>
        <p className="hint">Answers to spoken questions are always read aloud. Hands-free listening starts from the ear button.</p>
        {info && (
          <div className="info">
            <div>Models: {Object.entries(info.models ?? {}).map(([job, m]) => `${job} ${m}`).join(" · ") || info.model}</div>
            <div>Requests at a time: {info.max_concurrent_requests} · waiting now: {info.waiting_requests}</div>
          </div>
        )}
        <div className="sheet-actions">
          <button className="ghost" onClick={onSignOut}>Forget token</button>
          <button onClick={onClose}>Done</button>
        </div>
    </Sheet>
  );
}

export default function App() {
  const [gate, setGate] = useState<Gate>("loading");
  const [wrongToken, setWrongToken] = useState(false);
  const [sessions, setSessions] = useState<Meta[]>([]);
  const [current, setCurrent] = useState<string | null>(null);
  const [timeline, setTimeline] = useState<Timeline>(empty);
  const [draft, setDraft] = useState("");
  const [prefs, setPrefsState] = useState<Prefs>(() => loadPrefs());
  const [voice, setVoice] = useState<VoiceSettings>();
  const [info, setInfo] = useState<Record<string, any>>();
  const [showSettings, setShowSettings] = useState(false);
  const [showList, setShowList] = useState(false);
  const sidebarRef = useRef<HTMLElement | null>(null);
  const mainRef = useRef<HTMLElement | null>(null);
  const closeList = useCallback(() => setShowList(false), []);
  const openList = useCallback(() => setShowList(true), []);
  useSwipeToDismiss(sidebarRef, "left", closeList, showList);
  useEdgeSwipe(mainRef, openList, !showList);
  useEscape(closeList, showList);
  const [showProjects, setShowProjects] = useState(false);
  const [showJobs, setShowJobs] = useState(false);
  const [projects, setProjects] = useState<Project[]>([]);
  const [pending, setPending] = useState<File[]>([]);
  const fileInput = useRef<HTMLInputElement | null>(null);
  const [newProject, setNewProjectState] = useState(() => localStorage.getItem("forge.project") ?? "");
  const [installHint, setInstallHint] = useState(() => shouldShowInstallHint(currentEnv()));
  const [recording, setRecording] = useState(false);
  const [listening, setListening] = useState(false);
  const [heard, setHeard] = useState("");
  const [notice, setNotice] = useState("");
  const [replay, setReplay] = useState<string | null>(null);   // an answer the phone wouldn't play yet
  const ptt = useRef<PushToTalk | null>(null);
  const hands = useRef<HandsFree | null>(null);
  const spokenTurn = useRef(false);
  const lastSpoken = useRef(0);
  const currentRef = useRef<string | null>(null);
  currentRef.current = current;

  const setPrefs = (p: Prefs) => {
    setPrefsState(p);
    savePrefs(p);
  };

  const refreshSessions = useCallback(async () => {
    setSessions(await api.sessions());
  }, []);

  const refreshProjects = useCallback(async () => {
    const r = await api.projects();
    setProjects(r.projects);
    setNewProjectState((p) => (p && !r.projects.some((x) => x.name === p) ? "" : p));
  }, []);

  const setNewProject = (p: string) => {
    setNewProjectState(p);
    if (p) localStorage.setItem("forge.project", p);
    else localStorage.removeItem("forge.project");
  };

  const startIn = (p: string) => {
    setNewProject(p);
    setCurrent(null);
    setShowProjects(false);
    setShowList(false);
  };

  const connect = useCallback(async () => {
    try {
      await api.health();
    } catch {
      setGate("down");
      return;
    }
    try {
      await refreshSessions();
      setGate("ready");
      setWrongToken(false);
      api.voice().then((v) => {
        setVoice(v);
        if (!localStorage.getItem("forge.prefs")) setPrefs(loadPrefs({ voice: v.voice, wakeWord: v.wake_word }));
      }).catch(() => {});
      api.info().then(setInfo).catch(() => {});
      refreshProjects().catch(() => {});
    } catch (e) {
      if (e instanceof ApiError && e.status === 401) {
        setWrongToken(!!getToken());
        setGate("token");
      } else setGate("down");
    }
  }, [refreshSessions, refreshProjects]);

  useEffect(() => {
    connect();
  }, [connect]);

  // Load a session, then follow it live.
  useEffect(() => {
    if (!current) {
      setTimeline(empty);
      return;
    }
    let stop: (() => void) | undefined;
    let alive = true;
    api.events(current).then((events) => {
      if (!alive) return;
      const t = build(events);
      lastSpoken.current = t.lastAnswer?.seq ?? 0;   // don't read old answers aloud
      setTimeline(t);
      stop = stream(current, t.lastSeq, (e) => {
        setTimeline((prev) => apply(prev, e));
        if (e.kind === "turn_end" || e.kind === "mode") refreshSessions().catch(() => {});
        if (e.kind === "approval_needed" && (spokenTurn.current || hands.current || loadPrefs().autoSpeak)) {
          say("I need your OK before I run that. It's on the screen.", loadPrefs().voice).catch(() => {});
        }
      });
    }).catch((e) => setNotice(String(e.message ?? e)));
    return () => {
      alive = false;
      stop?.();
    };
  }, [current, refreshSessions]);

  // Speak answers: always after a spoken question, or every answer if chosen.
  useEffect(() => {
    const a = timeline.lastAnswer;
    if (!a || a.seq <= lastSpoken.current) return;
    lastSpoken.current = a.seq;
    if (!(prefs.autoSpeak || spokenTurn.current)) return;
    spokenTurn.current = false;
    if (hands.current) hands.current.paused = true;
    setReplay(null);
    say(a.text, prefs.voice)
      .catch((e) => {
        if (e instanceof SpeechBlocked) setReplay(a.text);
        else setNotice("I couldn't reach the voice service.");
      })
      .finally(() => {
        if (hands.current) hands.current.paused = false;
      });
  }, [timeline.lastAnswer, prefs.autoSpeak, prefs.voice]);

  const send = useCallback(async (text: string, spoken = false) => {
    const words = text.trim();
    const files = spoken ? [] : pending;
    if (!words && !files.length) return;
    setNotice("");
    let sid = currentRef.current;
    try {
      if (!sid) {
        sid = (await api.create({ project: newProject || undefined })).id;
        currentRef.current = sid;
        setCurrent(sid);
        await refreshSessions();
      }
      spokenTurn.current = spoken;
      const paths: string[] = [];
      for (const f of files) {
        setNotice(`Uploading ${f.name}…`);
        paths.push((await api.upload(sid, f)).path);
      }
      setNotice("");
      await api.send(sid, words, paths);
      setDraft("");
      setPending([]);
    } catch (e) {
      if (e instanceof ApiError && e.status === 409) setNotice("Still working on the last message. Stop it first or wait.");
      else setNotice(e instanceof Error ? e.message : String(e));
    }
  }, [refreshSessions, newProject, pending]);

  const answerApproval = useCallback(async (id: string, allow: boolean) => {
    unlockAudio();
    if (!currentRef.current) return;
    try {
      await api.approve(currentRef.current, id, allow);
    } catch (e) {
      setNotice(e instanceof ApiError && e.status === 404 ? "That step isn't waiting anymore." : e instanceof Error ? e.message : String(e));
    }
  }, []);

  const changeMode = async (mode: string) => {
    if (!current) return;
    try {
      await api.setMode(current, mode);
      await refreshSessions();
    } catch (e) {
      setNotice(e instanceof Error ? e.message : String(e));
    }
  };

  const togglePtt = async () => {
    unlockAudio();
    const blocked = micAvailable();
    if (blocked) return setNotice(blocked);
    if (!recording) {
      stopSpeaking();
      setReplay(null);
      ptt.current = new PushToTalk();
      if (hands.current) hands.current.paused = true;   // don't hear the same words twice
      try {
        await ptt.current.start(hands.current?.micStream);
        setRecording(true);
      } catch {
        if (hands.current) hands.current.paused = false;
        setNotice("The microphone is blocked for this page.");
      }
      return;
    }
    setRecording(false);
    const audio = await ptt.current!.stop();
    if (hands.current) hands.current.paused = false;
    try {
      const text = await api.transcribe(audio);
      if (text) await send(text, true);
      else setNotice("I didn't catch that.");
    } catch (e) {
      setNotice(e instanceof Error ? e.message : String(e));
    }
  };

  const awaitingCommand = useRef(false);
  const toggleHandsFree = async () => {
    unlockAudio();
    if (hands.current) {
      hands.current.stop();
      hands.current = null;
      setListening(false);
      return;
    }
    const blocked = micAvailable();
    if (blocked) return setNotice(blocked);
    const hf = new HandsFree(async (audio) => {
      let text = "";
      try {
        text = await api.transcribe(audio);
      } catch {
        return;
      }
      if (!text) return;
      const wake = loadPrefs().wakeWord;
      const cmd = awaitingCommand.current ? text : afterWakeWord(text, wake);
      if (cmd === null) return;
      if (cmd === "") {
        awaitingCommand.current = true;   // "Jarvis." ... then the request
        setHeard(`Listening…`);
        return;
      }
      awaitingCommand.current = false;
      setHeard(cmd);
      await send(cmd, true);
    });
    try {
      await hf.start();
      hands.current = hf;
      setListening(true);
    } catch {
      setNotice("The microphone is blocked for this page.");
    }
  };

  useEffect(() => () => hands.current?.stop(), []);

  if (gate === "loading") return <div className="gate"><div className="orb big pulse" /></div>;
  if (gate === "down") return (
    <div className="gate">
      <div className="orb big dim" />
      <h1>Can't reach the engine</h1>
      <p>Check that <code>forge serve</code> is running and this device is on Tailscale.</p>
      <button onClick={connect}>Try again</button>
    </div>
  );
  if (gate === "token") return <TokenScreen wrong={wrongToken} onDone={connect} />;

  const running = timeline.status === "running";
  const meta = sessions.find((s) => s.id === current);
  const title = meta?.title ?? "New chat";
  const headerProject = meta ? meta.project : newProject;
  const waiting = waitingApprovals(timeline).length;

  return (
    <div className={`app ${showList ? "list-open" : ""}`}>
      <div className="scrim" onClick={closeList} aria-hidden="true" />
      <aside className="sidebar" ref={sidebarRef}>
        <div className="brand">
          <span className="orb small" /> <span className="brand-name">Jarvis</span>
          <button className="icon-btn" aria-label="New chat" title="New chat"
            onClick={() => { setCurrent(null); setShowList(false); }}><ComposeIcon /></button>
        </div>
        <div className="new-row">
          <select value={newProject} onChange={(e) => startIn(e.target.value)} aria-label="Project for new chats"
            title="Project for new chats">
            <option value="">No project</option>
            {projects.map((p) => <option key={p.name} value={p.name}>{p.name}</option>)}
          </select>
        </div>
        <nav>
          {sessions.map((s) => (
            <button key={s.id} className={`session ${s.id === current ? "active" : ""}`}
              onClick={() => { setCurrent(s.id); setShowList(false); }}>
              <span className={`dot ${s.status}`} />
              <span className="session-text">
                <span className="session-title">{s.title}</span>
                {(s.project || s.job) && <span className="session-sub">{[s.project, s.job && "scheduled"].filter(Boolean).join(" · ")}</span>}
              </span>
            </button>
          ))}
        </nav>
        <div className="side-row">
          <button className="list-btn" onClick={() => { setShowProjects(true); setShowList(false); }}><FolderIcon size={20} /> Projects</button>
          <button className="list-btn" onClick={() => { setShowJobs(true); setShowList(false); }}><ClockIcon size={20} /> Jobs</button>
          <button className="list-btn" onClick={() => { setShowSettings(true); setShowList(false); }}><GearIcon size={20} /> Settings</button>
        </div>
      </aside>

      <main ref={mainRef}>
        <header>
          <button className="icon-btn menu" onClick={() => setShowList(!showList)} aria-label="Chats"><MenuIcon /></button>
          <div className="title" title={title}>{title}{headerProject && <span className="project-tag">{headerProject}</span>}</div>
          {meta && !meta.unattended && (
            <select className="mode-select" value={meta.mode || info?.approval_mode || "full"} onChange={(e) => changeMode(e.target.value)}
              aria-label="What Jarvis may do in this chat" title={MODE_NAMES[meta.mode || "full"]}>
              <option value="full">Full access</option>
              <option value="ask">Ask first</option>
              <option value="read">Read only</option>
            </select>
          )}
          <button className={`icon-btn ear ${listening ? "on" : ""}`} onClick={toggleHandsFree}
            aria-pressed={listening} aria-label={listening ? "Stop listening" : `Listen for “${prefs.wakeWord}”`}
            title={listening ? "Stop listening" : `Listen for “${prefs.wakeWord}”`}>
            <WaveIcon />
          </button>
        </header>

        <Chat timeline={timeline} onApprove={answerApproval} empty={
          <div className="welcome">
            <div className={`orb big ${listening ? "pulse" : ""}`} />
            <h1>{newProject ? `${newProject}: how can I help?` : "How can I help?"}</h1>
            <p>Type below, hold the mic to talk, or turn on listening and say “{prefs.wakeWord}”.</p>
            {installHint && (
              <p className="install-hint">
                Add Jarvis to your Home Screen: tap Share, then Add to Home Screen.
                <button className="ghost small" onClick={() => { dismissInstallHint(); setInstallHint(false); }}>Got it</button>
              </p>
            )}
          </div>
        } />

        {replay && !notice && (
          <button type="button" className="notice replay" onClick={() => {
            unlockAudio();
            const text = replay;
            setReplay(null);
            say(text, prefs.voice).catch(() => setNotice("I couldn't play the answer."));
          }}>Tap to hear the answer</button>
        )}
        {(notice || (listening && heard)) && !(replay && !notice) && (
          <div className={`notice ${notice ? "warn" : ""}`} onClick={() => { setNotice(""); setHeard(""); }}>
            {notice || `Heard: ${heard}`}
          </div>
        )}

        {pending.length > 0 && (
          <div className="attachments">
            {pending.map((f, i) => (
              <span className="attachment" key={`${f.name}-${i}`}>
                {f.name}
                <button type="button" className="ghost small" aria-label={`Remove ${f.name}`}
                  onClick={() => setPending(pending.filter((_, j) => j !== i))}>✕</button>
              </span>
            ))}
          </div>
        )}
        <form className="composer" onSubmit={(e) => { e.preventDefault(); unlockAudio(); send(draft); }}>
          <input ref={fileInput} type="file" multiple hidden
            onChange={(e) => { setPending([...pending, ...Array.from(e.target.files ?? [])].slice(0, 10)); e.target.value = ""; }} />
          <div className="field">
          <button type="button" className="icon-btn attach" aria-label="Attach a file or photo"
            onClick={() => fileInput.current?.click()}><PaperclipIcon /></button>
          <textarea
            rows={1}
            value={draft}
            placeholder={waiting ? "Answer the approval above to continue" : running ? "Working… you can type the next message" : "Message Jarvis"}
            onChange={(e) => setDraft(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) {
                e.preventDefault();
                unlockAudio();
                if (!running) send(draft);
              }
            }}
          />
          <button type="button" className={`icon-btn mic ${recording ? "rec" : ""}`} onClick={togglePtt}
            aria-label={recording ? "Stop and send" : "Talk"}>{recording ? <StopIcon /> : <MicIcon />}</button>
          </div>
          {running
            ? <button type="button" className="round stop" onClick={() => current && api.cancel(current)} aria-label="Stop"><StopIcon size={18} /></button>
            : <button type="submit" className="round send" disabled={!draft.trim() && !pending.length} aria-label="Send"><ArrowUpIcon size={18} /></button>}
        </form>
      </main>

      {showProjects && (
        <ProjectsPanel onClose={() => setShowProjects(false)} onChanged={() => refreshProjects().catch(() => {})} onStart={startIn} />
      )}
      {showJobs && (
        <JobsPanel onClose={() => { setShowJobs(false); refreshSessions().catch(() => {}); }}
          onOpenSession={(id) => { refreshSessions().catch(() => {}); setCurrent(id); setShowJobs(false); setShowList(false); }} />
      )}
      {showSettings && (
        <SettingsPanel prefs={prefs} setPrefs={setPrefs} voice={voice} info={info}
          onClose={() => setShowSettings(false)}
          onSignOut={() => { setToken(""); setShowSettings(false); setGate("token"); }} />
      )}
    </div>
  );
}
