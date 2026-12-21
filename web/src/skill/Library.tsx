import { useState } from "react";
import { api, type Row } from "../api";
import { go } from "../App";
import { toast, useAction, When } from "../ui";
import "./library.css";

/** The first sentence. */
export const first = (t: string) => /^.*?[.!?](?=\s|$)/s.exec((t ?? "").trim())?.[0] ?? t;

const times = (n: number) => (n === 1 ? "once" : n === 2 ? "twice" : `${n} times`);

/** A star you give a skill you use. Stars are the review: starred skills come first everywhere. */
export function Star({ s, onChange, size = 18 }: { s: Row; onChange?: (on: boolean) => void; size?: number }) {
  const [on, setOn] = useState<boolean>(s.favorite ?? !!s.favorite_at);
  const [busy, setBusy] = useState(false);
  const label = on ? `Remove ${s.name} from your favourites` : `Add ${s.name} to your favourites`;
  return (
    <button type="button" className={`star${on ? " on" : ""}`} aria-pressed={on} aria-label={label} title={on ? "In your favourites" : "Add to favourites"}
      disabled={busy} onClick={async (e) => {
        e.preventDefault(); e.stopPropagation();
        setBusy(true); setOn(!on);  // answer at once; undo if the server says no
        try { await api.post(`/skills/${s.id}/favorite`, { on: !on }); onChange?.(!on); }
        catch (err) { setOn(on); toast(String((err as Error).message ?? err), true); }
        finally { setBusy(false); }
      }}>
      <svg aria-hidden="true" width={size} height={size} viewBox="0 0 24 24" strokeWidth="1.8" strokeLinejoin="round">
        <path d="m12 3.2 2.7 5.6 6.1.8-4.5 4.2 1.1 6-5.4-2.9-5.4 2.9 1.1-6-4.5-4.2 6.1-.8z" /></svg>
    </button>
  );
}

/** What a skill has to show for itself, in words: the test, its use, and what it relies on. */
export function skillFacts(s: Row): string[] {
  const out: string[] = [];
  if (s.cases) out.push(`Passed ${s.passed} of ${s.cases} tests`);
  if (s.runs) out.push(`used ${times(s.runs)}${s.kept ? `, kept ${s.kept}` : ""}${s.dropped ? `, dropped ${s.dropped}` : ""}`);
  else if (s.state === "live") out.push("not used yet");
  return out;
}

const STATE: Record<string, [string, string]> = {
  testing: ["In its test", "info"], failed: ["Didn't pass its test", "muted"], retired: ["Retired", "muted"],
  waiting: ["Not tested yet", "muted"],
};

/** A skill in a list: what it does, how it did, where it comes from, and your star. */
export function SkillCard({ s, onChanged }: { s: Row; onChanged?: () => void }) {
  const tag = s.state !== "live" ? STATE[s.state] : s.dormant ? ["Dormant", "muted"] : s.new ? ["New", "accent"] : null;
  const pages: Row[] = s.pages ?? [];
  const facts = skillFacts(s);
  return (
    <li className={`lib-card state-${s.state}${s.dormant ? " dormant" : ""}`}>
      <a className="card" href={`#/${s.workspace_id}/skills/${s.id}`}>
        <span className="lib-top">
          <b>{s.name}</b>
          {tag && <span className={`lib-tag ${tag[1]}`}>{tag[0]}</span>}
        </span>
        {s.description && <span className="what">{first(s.description)}</span>}
        <span className="lib-meta">
          {facts.length > 0 && <span>{facts.join(" · ").replace(/^./, (c) => c.toUpperCase())}</span>}
          {pages.length > 0 && <span>From {pages[0].title}{pages.length > 1 ? ` and ${pages.length - 1} more ${pages.length === 2 ? "page" : "pages"}` : ""}</span>}
          {s.challenged > 0 && <span className="warn-text">{s.challenged === 1 ? "A claim it relies on is challenged" : `${s.challenged} claims it relies on are challenged`}</span>}
          {s.state === "retired" && s.retired_reason && <span>{s.retired_reason}</span>}
        </span>
      </a>
      {s.state !== "failed" && <Star s={s} onChange={() => onChanged?.()} />}
    </li>
  );
}

/** Beside a lesson: the skills a reader can run with what the page teaches, best first. Pages under this one
 *  lend theirs. If there is none, the page says whether one is being written or why there is none, and offers to
 *  write one now. */
export function PageSkills({ ws, topic, reload }: { ws: string; topic: Row; reload: () => void }) {
  const { run, busy } = useAction();
  const skills: Row[] = topic.skills ?? [];
  const work: Row = topic.skill_work ?? {};
  const check: Row | null = work.check ?? null;
  const own = skills.filter((s) => !s.from_page);
  const said = check?.outcome === "none" && check.note && !work.writing && own.length === 0;
  return (
    <section className="page-skills" aria-labelledby="page-skills-h">
      <h4 id="page-skills-h">Skills for this page</h4>
      {skills.length > 0 && (
        <ul>{skills.map((s) => (
          <li key={s.id}>
            <a href={`#/${s.workspace_id}/skills/${s.id}`}>
              <b>{s.name}</b>{s.new && <span className="lib-tag accent">New</span>}
              <span>{first(s.description ?? "")}</span>
              <span className="small muted">{[s.from_page && `From ${s.from_page.title}`, ...skillFacts(s)].filter(Boolean).join(" · ")}</span>
            </a>
            <Star s={s} size={16} onChange={reload} />
          </li>))}</ul>)}
      {work.writing ? (
        <p className="small"><span className="pulse" /> {work.writing.kind === "skill_author" ? "A skill is being written from this page." : "A skill from this page is in its test."}{" "}
          <a href={`#/${ws}/studio/${work.writing.id}`}>Watch</a></p>
      ) : own.length === 0 && (<>
        {said && <p className="small muted">Claude looked at this page <When at={check!.at} /> and wrote no skill: {check!.note}</p>}
        {check?.outcome === "failed" && <p className="small muted">The skill written from this page didn't pass its test, so it isn't offered.</p>}
        {skills.length === 0 && !said && check?.outcome !== "failed" && <p className="small muted">No skill uses this page yet.{work.auto
          ? work.enough ? " Claude writes one by itself when nothing else is running." : " Claude writes one by itself once the page has a few more claims." : ""}</p>}
        {work.can_write ? (
          <button className="link-button small" disabled={busy} onClick={async () => {
            const r = await run(() => api.post(`/topics/${topic.id}/skill`), "A skill is being written from this page. Its test decides whether it is used.");
            if (r) reload();
          }}>{skills.length ? "Write a skill from this page itself" : "Write a skill from this page"}</button>
        ) : skills.length === 0 && <p className="small muted">A skill is written from a page once it has a few claims.</p>}
      </>)}
    </section>
  );
}

/** Retire or restore a skill: retired skills are never offered, but stay searchable with their history. */
export function RetireButton({ s, onDone }: { s: Row; onDone: () => void }) {
  const { run, busy } = useAction();
  if (s.retired_at) return (
    <button className="link-button" disabled={busy} onClick={() => run(() => api.post(`/skills/${s.id}/restore`), `${s.name} is offered again`).then((r) => r && onDone())}>Restore it</button>);
  return (
    <button className="link-button" disabled={busy} onClick={() => {
      const why = prompt(`Retire ${s.name}? It won't be offered on pages or in the list, and you can restore it. Why?`, "I don't use it.");
      if (why?.trim()) run(() => api.post(`/skills/${s.id}/retire`, { reason: why.trim() }), `${s.name} is retired`).then((r) => { if (r) { onDone(); go({ section: "skills", id: undefined }); } });
    }}>Retire it</button>
  );
}
