// Projects and scheduled jobs, as sheets over the chat.
import { useCallback, useEffect, useState } from "react";
import { api, type Job, type JobInput, type Project, type Scorecard } from "./api";

function errorText(e: unknown): string {
  return e instanceof Error ? e.message : String(e);
}

export function ProjectsPanel({ onClose, onChanged, onStart }: {
  onClose: () => void; onChanged: () => void; onStart: (project: string) => void;
}) {
  const [list, setList] = useState<Project[]>([]);
  const [templates, setTemplates] = useState<string[]>(["blank"]);
  const [folder, setFolder] = useState("");
  const [name, setName] = useState("");
  const [template, setTemplate] = useState("blank");
  const [editing, setEditing] = useState<string | null>(null);
  const [text, setText] = useState("");
  const [saved, setSaved] = useState("");
  const [error, setError] = useState("");
  const [scores, setScores] = useState<Record<string, Scorecard>>({});
  const [note, setNote] = useState("");

  const load = useCallback(async () => {
    const r = await api.projects();
    setList(r.projects);
    setTemplates(r.templates);
    setFolder(r.projects_dir);
    const cards = await Promise.all(r.projects.map((p) => api.scorecard(p.name).catch(() => null)));
    const next: Record<string, Scorecard> = {};
    r.projects.forEach((p, i) => { if (cards[i]) next[p.name] = cards[i]!; });
    setScores(next);
  }, []);

  const score = async (p: string) => {
    setError("");
    try {
      const r = await api.runScorecard(p);
      setNote(`Scoring ${r.questions} questions in ${p}. Each one runs as its own chat; results land in ${p}/scores.`);
      await load();
    } catch (e) {
      setError(errorText(e));
    }
  };

  useEffect(() => {
    load().catch((e) => setError(errorText(e)));
  }, [load]);

  const open = async (p: string) => {
    setError("");
    setSaved("");
    try {
      setText(await api.instructions(p));
      setEditing(p);
    } catch (e) {
      setError(errorText(e));
    }
  };

  const create = async () => {
    setError("");
    try {
      const p = await api.createProject(name.trim(), template);
      setName("");
      await load();
      onChanged();
      await open(p.name);
    } catch (e) {
      setError(errorText(e));
    }
  };

  const save = async () => {
    if (!editing) return;
    try {
      await api.saveInstructions(editing, text);
      setSaved("Saved. New chats in this project use it.");
      await load();
    } catch (e) {
      setError(errorText(e));
    }
  };

  return (
    <div className="sheet-bg" onClick={onClose}>
      <div className="sheet wide" onClick={(e) => e.stopPropagation()}>
        {editing ? (
          <>
            <h2>{editing} · instructions</h2>
            <p className="hint">Jarvis reads this at the start of every chat in {editing}, like a CLAUDE.md. Keep passwords and account numbers out of it.</p>
            <textarea className="instructions" value={text} spellCheck={false}
              onChange={(e) => { setText(e.target.value); setSaved(""); }} aria-label="Project instructions" />
            {saved && <p className="hint ok">{saved}</p>}
            {error && <p className="error-text">{error}</p>}
            <div className="sheet-actions">
              <button className="ghost" onClick={() => setEditing(null)}>Back</button>
              <span className="spacer" />
              <button className="ghost" onClick={() => onStart(editing)}>New chat here</button>
              <button onClick={save}>Save</button>
            </div>
          </>
        ) : (
          <>
            <h2>Projects</h2>
            <p className="hint">Each project is a folder in {folder || "the projects folder"} with its own instructions. Chats started in a project work in its folder.</p>
            <div className="rows">
              {list.length === 0 && <div className="hint">No projects yet.</div>}
              {list.map((p) => (
                <div className="row-item" key={p.name}>
                  <span className="row-title">{p.name}{scoreLine(scores[p.name]) && <span className="hint"> · {scoreLine(scores[p.name])}</span>}</span>
                  {scores[p.name]?.exists && !scores[p.name]?.error && (
                    <button className="ghost small" disabled={scores[p.name].running} onClick={() => score(p.name)}>Score</button>
                  )}
                  <button className="ghost small" onClick={() => open(p.name)}>Instructions</button>
                  <button className="small" onClick={() => onStart(p.name)}>New chat</button>
                </div>
              ))}
            </div>
            <form className="inline-form" onSubmit={(e) => { e.preventDefault(); create(); }}>
              <input value={name} onChange={(e) => setName(e.target.value)} placeholder="New project name" aria-label="New project name" />
              <select value={template} onChange={(e) => setTemplate(e.target.value)} aria-label="Template">
                {templates.map((t) => <option key={t} value={t}>{t === "blank" ? "Blank" : t[0].toUpperCase() + t.slice(1)}</option>)}
              </select>
              <button type="submit" disabled={!name.trim()}>Create</button>
            </form>
            {note && <p className="hint ok">{note}</p>}
            {error && <p className="error-text">{error}</p>}
            <div className="sheet-actions"><span className="spacer" /><button onClick={onClose}>Done</button></div>
          </>
        )}
      </div>
    </div>
  );
}

function scoreLine(c?: Scorecard): string {
  if (!c || !c.exists) return "";
  if (c.error) return "scorecard has a problem: " + c.error;
  if (c.running) return "scoring now";
  if (!c.latest) return `scorecard: ${c.questions} questions, not run yet`;
  const day = new Date(c.latest.started * 1000).toLocaleDateString(undefined, { month: "short", day: "numeric" });
  return `scorecard ${c.latest.passed}/${c.latest.total} on ${day}`;
}

const LAST: Record<string, string> = { idle: "finished", running: "running", waiting: "running", error: "had a problem" };

const EXAMPLES = "daily 07:30 · weekdays 18:00 · weekly sun 19:00 · every 2 hours";

function when(ts: number | null, timeZone?: string): string {
  if (!ts) return "off";
  const opts: Intl.DateTimeFormatOptions = { weekday: "short", month: "short", day: "numeric", hour: "numeric", minute: "2-digit" };
  try {
    return new Date(ts * 1000).toLocaleString(undefined, { ...opts, timeZone: timeZone || undefined });
  } catch {
    return new Date(ts * 1000).toLocaleString(undefined, opts);   // unknown zone name
  }
}

function JobForm({ job, projects, onSave, onCancel }: {
  job?: Job; projects: Project[]; onSave: (j: JobInput) => Promise<void>; onCancel: () => void;
}) {
  const [form, setForm] = useState<JobInput>({
    name: job?.name ?? "", schedule: job?.schedule ?? "", prompt: job?.prompt ?? "",
    project: job?.project ?? "", enabled: job?.enabled ?? true, kind: job?.kind ?? "chat",
  });
  const scoring = form.kind === "scorecard";
  const set = (k: keyof JobInput, v: any) => setForm({ ...form, [k]: v });
  return (
    <form className="job-form" onSubmit={(e) => { e.preventDefault(); onSave(form); }}>
      <label>Name<input value={form.name} onChange={(e) => set("name", e.target.value)} placeholder="Weekly budget review" /></label>
      <label>When<input value={form.schedule} onChange={(e) => set("schedule", e.target.value)} placeholder="weekly sun 19:00" /></label>
      <p className="hint">{EXAMPLES}</p>
      <label>Project
        <select value={form.project} onChange={(e) => set("project", e.target.value)}>
          <option value="">No project</option>
          {projects.map((p) => <option key={p.name} value={p.name}>{p.name}</option>)}
        </select>
      </label>
      <label className="row"><input type="checkbox" checked={scoring}
        onChange={(e) => set("kind", e.target.checked ? "scorecard" : "chat")} /> Run this project's scorecard</label>
      {scoring ? (
        <p className="hint">Asks every question in the project's scorecard.yaml and grades the answers. Needs a project.</p>
      ) : (
        <label>What Jarvis should do<textarea rows={4} value={form.prompt} onChange={(e) => set("prompt", e.target.value)}
          placeholder="Do the weekly budget review." /></label>
      )}
      <label className="row"><input type="checkbox" checked={!!form.enabled} onChange={(e) => set("enabled", e.target.checked)} /> On</label>
      <div className="sheet-actions">
        <button type="button" className="ghost" onClick={onCancel}>Cancel</button>
        <button type="submit" disabled={!form.name?.trim() || !form.schedule?.trim()
          || (scoring ? !form.project : !form.prompt?.trim())}>Save</button>
      </div>
    </form>
  );
}

export function JobsPanel({ onClose, onOpenSession }: { onClose: () => void; onOpenSession: (id: string) => void }) {
  const [jobs, setJobs] = useState<Job[]>([]);
  const [tz, setTz] = useState("");
  const [enabled, setEnabled] = useState(true);
  const [projects, setProjects] = useState<Project[]>([]);
  const [editing, setEditing] = useState<Job | "new" | null>(null);
  const [error, setError] = useState("");
  const [note, setNote] = useState("");

  const load = useCallback(async () => {
    const [j, p] = await Promise.all([api.jobs(), api.projects()]);
    setJobs(j.jobs);
    setTz(j.timezone);
    setEnabled(j.enabled);
    setProjects(p.projects);
  }, []);

  useEffect(() => {
    load().catch((e) => setError(errorText(e)));
  }, [load]);

  const save = async (input: JobInput) => {
    setError("");
    try {
      if (editing === "new") await api.createJob(input);
      else if (editing) await api.updateJob(editing.id, input);
      setEditing(null);
      await load();
    } catch (e) {
      setError(errorText(e));
    }
  };

  const run = async (j: Job) => {
    setError("");
    try {
      const r = await api.runJob(j.id);
      if (r.session) return onOpenSession(r.session);
      setNote(`${j.name} is starting.`);
      await load();
    } catch (e) {
      setError(errorText(e));
    }
  };

  const remove = async (j: Job) => {
    if (!window.confirm(`Delete the job “${j.name}”?`)) return;
    await api.deleteJob(j.id).catch((e) => setError(errorText(e)));
    await load();
  };

  return (
    <div className="sheet-bg" onClick={onClose}>
      <div className="sheet wide" onClick={(e) => e.stopPropagation()}>
        <h2>{editing ? (editing === "new" ? "New job" : `Edit ${editing.name}`) : "Scheduled jobs"}</h2>
        {editing ? (
          <JobForm job={editing === "new" ? undefined : editing} projects={projects} onSave={save} onCancel={() => setEditing(null)} />
        ) : (
          <>
            <p className="hint">Jobs run on their own, in {tz || "the engine's time zone"}. Nobody is there to approve admin steps, so a job skips them and says so in its chat.{!enabled && " The scheduler is turned off in the engine's config."}</p>
            <div className="rows">
              {jobs.length === 0 && <div className="hint">No jobs yet.</div>}
              {jobs.map((j) => (
                <div className="job" key={j.id}>
                  <div className="job-main">
                    <div className="row-title">{j.name}{j.project && <span className="tag">{j.project}</span>}</div>
                    <div className="hint">{j.when} · next {when(j.next_run, tz)}{j.last_status && ` · last run ${LAST[j.last_status] ?? j.last_status}`}</div>
                  </div>
                  <div className="job-actions">
                    {j.last_session && <button className="ghost small" onClick={() => onOpenSession(j.last_session!)}>Last run</button>}
                    <button className="ghost small" onClick={() => run(j)}>Run now</button>
                    <button className="ghost small" onClick={() => setEditing(j)}>Edit</button>
                    <button className="ghost small danger" onClick={() => remove(j)} aria-label={`Delete ${j.name}`}>✕</button>
                  </div>
                </div>
              ))}
            </div>
            {note && <p className="hint ok">{note}</p>}
            <div className="sheet-actions">
              <button className="ghost" onClick={() => setEditing("new")}>+ New job</button>
              <button onClick={onClose}>Done</button>
            </div>
          </>
        )}
        {error && <p className="error-text">{error}</p>}
      </div>
    </div>
  );
}
