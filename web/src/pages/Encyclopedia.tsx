import { useState } from "react";
import { api, type Row } from "../api";
import type { PageProps } from "../App";
import { Badge, Empty, Modal, money, PageHead, Tabs, useAction, useLoad, usePoll, When } from "../ui";
import "../wiki/wiki.css";

/** The Engine room's view of the encyclopedia: the rebuild, the page types, and Ask's test sets. */
export default function Encyclopedia({ ws, id }: PageProps) {
  const tab = id === "types" || id === "ask-tests" ? id : "rebuild";
  return (
    <div className="page encyclopedia">
      <nav className="crumbs small"><a href={`#/${ws.id}/engine`}>Engine room</a> › <span className="muted">Encyclopedia</span></nav>
      <PageHead title="Encyclopedia" sub="Your encyclopedia of typed pages, how it was built, and how well Ask finds what is in it." />
      <Tabs value={tab} onChange={(v) => { window.location.hash = `/${ws.id}/encyclopedia${v === "rebuild" ? "" : `/${v}`}`; }}
        tabs={[["rebuild", "Pages and rebuild"], ["types", "Page types"], ["ask-tests", "Ask tests"]]} />
      {tab === "rebuild" && <Rebuild ws={ws.id} />}
      {tab === "types" && <PageTypes ws={ws.id} />}
      {tab === "ask-tests" && <AskTests />}
    </div>
  );
}

// --------------------------------------------------------------------------- rebuild

const STAGES: [string, string][] = [["seed", "Pages for each research question"], ["place", "Every claim placed"],
  ["shape", "Pages split, merged and grouped"], ["articles", "Articles written"], ["switch", "Switched over"]];

function Rebuild({ ws }: { ws: string }) {
  const s = useLoad(() => api.get("/encyclopedia"), []);
  const { run, busy } = useAction();
  const d = s.data, job: Row | null = d?.rebuild ?? null, out: Row = job?.output ?? {};
  const active = !!job && ["queued", "running", "paused"].includes(job.status);
  usePoll(s.reload, 10000, active);
  if (!d) return <Empty>{s.error ?? "Loading…"}</Empty>;
  const at = STAGES.findIndex(([k]) => k === out.stage);
  const done = out.stage === "done";
  const start = () => {
    if (!confirm("Rebuild the wiki as one encyclopedia?\n\nNew pages are built as drafts beside the current wiki, "
      + "which stays as it is until the end. Then every old page redirects to its new home, with your progress, review "
      + "questions and skills carried over. This takes many organiser sessions on your subscription; the articles go "
      + "through the Batch API if the month's API budget covers them, else through the subscription too.")) return;
    run(() => api.post("/encyclopedia/rebuild"), "Rebuild queued").then(s.reload);
  };
  return (
    <>
      <section className="card enc-status">
        <div className="enc-counts">
          <div><b>{d.pages.live ?? 0}</b><span>live pages</span></div>
          <div><b>{d.pages.draft ?? 0}</b><span>drafts</span></div>
          <div><b>{d.pages.redirect ?? 0}</b><span>redirects</span></div>
          <div><b>{d.old_pages}</b><span>pages of the old wikis</span></div>
          <div><b>{d.types}</b><span>page types</span></div>
        </div>
        {!job ? (
          <div className="row"><p className="grow">{d.old_pages > 0
            ? "Some pages still come from the old wikis. A rebuild makes one encyclopedia from all your claims, organised the way Wikipedia is."
            : "No rebuild has run."}</p>
            <button className="primary" disabled={busy} onClick={start}>Rebuild as one encyclopedia</button></div>
        ) : (
          <>
            <div className="row">
              <p className="grow"><b>Rebuild</b> {job.status === "completed" ? "finished" : job.status === "failed" ? "failed" : job.status}
                {" · started "}<When at={job.created_at} />{job.notional_cost_usd > 0 && ` · ${money(job.notional_cost_usd)} notional`}</p>
              <a className="button small" href={`#/${ws}/studio/${job.id}`}>Open the run</a>
              {!active && <button disabled={busy} onClick={start}>Rebuild again</button>}
            </div>
            {job.status_reason && <p className="small muted">{job.status_reason}</p>}
            <ol className="enc-stages">
              {STAGES.map(([k, label], i) => (
                <li key={k} className={done || i < at ? "done" : i === at ? "now" : ""}>
                  <span className="n">{done || i < at ? "✓" : i + 1}</span><span>{label}</span>
                  <span className="small muted">{stageNote(k, out)}</span></li>))}
            </ol>
          </>
        )}
      </section>
    </>
  );
}

function stageNote(k: string, o: Row): string {
  if (k === "seed" && o.seeded) return `${o.seeded.length} questions`;
  if (k === "place" && o.place) return `${o.place.placed ?? 0} placed, ${o.place.new_pages ?? 0} new pages${o.unplaced ? `, ${o.unplaced} left over` : ""}`;
  if (k === "shape" && o.shape) return Object.entries(o.shape as Row).map(([a, n]) => `${n} ${a.replace("_", " ")}`).join(", ");
  if (k === "articles" && o.articles_via) return `${o.articles_total - (o.articles_left ?? o.articles_total)} of ${o.articles_total} through the ${
    o.articles_via === "batch" ? `Batch API (about ${money(o.articles_estimate_usd)})` : "subscription"}`;
  if (k === "switch" && o.switch) return `${o.switch.redirects} old pages redirect`;
  return "";
}

// --------------------------------------------------------------------------- page types

function PageTypes({ ws }: { ws: string }) {
  const t = useLoad(() => api.get("/page-types"), []);
  const [edit, setEdit] = useState<Row | null>(null);
  const { run, busy } = useAction();
  if (!t.data) return <Empty>{t.error ?? "Loading…"}</Empty>;
  const types: Row[] = t.data.types, blocks: Record<string, string> = t.data.blocks;
  const name = (k: string) => types.find((x) => x.key === k)?.name ?? k;
  return (
    <>
      <p className="muted type-intro">Every page has a type. It sets the fact box, the usual sections and the learning blocks. The organiser
        proposes new types when a kind of page keeps coming up, always as a kind of a built-in one; your edits are never overridden.</p>
      <div className="type-grid">
        {types.map((x) => (
          <article key={x.key} className="card type-card">
            <header className="row baseline">
              <h3 className="grow">{x.name}</h3>
              {x.builtin ? <Badge tone="muted">built in</Badge> : <Badge tone="info">a kind of {name(x.extends)}</Badge>}
              {x.edited_by_owner && <Badge tone="good">edited by you</Badge>}
            </header>
            {x.purpose && <p className="small muted">{x.purpose}</p>}
            <dl className="type-facts small">
              <dt>Fact box</dt><dd>{x.infobox.length ? x.infobox.join(" · ") : <span className="muted">none</span>}</dd>
              <dt>Sections</dt><dd>{x.sections.length ? x.sections.join(" · ") : <span className="muted">chosen per page</span>}</dd>
              <dt>Learning</dt><dd>{x.blocks.map((b: string) => <span key={b} className="lchip" title={blocks[b]}>{blocks[b]?.split(":")[0] ?? b}</span>)}</dd>
            </dl>
            <p className="small">{x.pages.length === 0 ? <span className="muted">No pages yet</span> : <>
              {x.pages.length} {x.pages.length === 1 ? "page" : "pages"}: {x.pages.slice(0, 6).map((p: Row, i: number) => (
                <span key={p.id}>{i > 0 && ", "}<a href={`#/${ws}/wiki/${p.id}`}>{p.title}</a>{p.status === "draft" && " (draft)"}</span>))}
              {x.pages.length > 6 && ` and ${x.pages.length - 6} more`}</>}</p>
            <div className="row">
              <button className="small" onClick={() => setEdit(x)}>Edit</button>
              {!x.builtin && <select className="small" value="" disabled={busy} aria-label={`Merge ${x.name} into another type`}
                onChange={(e) => e.target.value && confirm(`Every ${x.name} page becomes a ${name(e.target.value)} page, and ${x.name} is removed. Go on?`)
                  && run(() => api.post(`/page-types/${x.key}/merge`, { into: e.target.value }), `Merged into ${name(e.target.value)}`).then(t.reload)}>
                <option value="">Merge into…</option>
                {types.filter((o) => o.key !== x.key).map((o) => <option key={o.key} value={o.key}>{o.name}</option>)}
              </select>}
            </div>
          </article>))}
      </div>
      {edit && <EditType t={edit} blocks={blocks} onClose={() => setEdit(null)} onSaved={t.reload} />}
    </>
  );
}

function EditType({ t, blocks, onClose, onSaved }: { t: Row; blocks: Record<string, string>; onClose: () => void; onSaved: () => void }) {
  const [name, setName] = useState(t.name), [purpose, setPurpose] = useState(t.purpose ?? "");
  const [fields, setFields] = useState((t.infobox as string[]).join(", ")), [sections, setSections] = useState((t.sections as string[]).join(", "));
  const [on, setOn] = useState<string[]>(t.blocks);
  const { run, busy } = useAction();
  const list = (s: string) => s.split(",").map((x) => x.trim()).filter(Boolean);
  return (
    <Modal title={`Edit the ${t.name} type`} onClose={onClose}>
      <label className="small muted" htmlFor="ty-name">Name</label>
      <input id="ty-name" value={name} onChange={(e) => setName(e.target.value)} />
      <label className="small muted" htmlFor="ty-purpose">What it is for</label>
      <input id="ty-purpose" value={purpose} onChange={(e) => setPurpose(e.target.value)} />
      <label className="small muted" htmlFor="ty-fields">Fact box fields, separated by commas</label>
      <input id="ty-fields" value={fields} onChange={(e) => setFields(e.target.value)} />
      <label className="small muted" htmlFor="ty-sections">Usual sections, in reading order</label>
      <input id="ty-sections" value={sections} onChange={(e) => setSections(e.target.value)} />
      <fieldset className="type-blocks"><legend className="small muted">Learning blocks</legend>
        {Object.entries(blocks).map(([k, v]) => (
          <label key={k} className="small"><input type="checkbox" checked={on.includes(k)}
            onChange={(e) => setOn(e.target.checked ? [...on, k] : on.filter((x) => x !== k))} /> {v}</label>))}
      </fieldset>
      <p className="small muted">Pages are rewritten with the new shape the next time their claims change, or when you rewrite them.</p>
      <div className="row right">
        <button onClick={onClose}>Cancel</button>
        <button className="primary" disabled={busy || !name.trim()} onClick={async () => {
          const order = Object.keys(blocks).filter((k) => on.includes(k));
          if (await run(() => api.patch(`/page-types/${t.key}`, { name, purpose, infobox: list(fields), sections: list(sections), blocks: order }), "Type saved")) {
            onSaved(); onClose();
          }
        }}>Save</button>
      </div>
    </Modal>
  );
}

// --------------------------------------------------------------------------- Ask's test sets

const KIND_LABEL: Record<string, string> = { fact: "Fact", broad: "Broad", cross_subject: "Across subjects", unanswerable: "Not answerable",
  partial: "Partly answerable", follow_up: "Follow-up", claim: "One claim" };

function AskTests() {
  const e = useLoad(() => api.get("/ask-eval"), []);
  const { run, busy } = useAction();
  const d = e.data;
  const active = (d?.jobs ?? []).some((j: Row) => ["queued", "running", "paused"].includes(j.status));
  usePoll(e.reload, 8000, active);
  if (!d) return <Empty>{e.error ?? "Loading…"}</Empty>;
  const answer: Row[] = d.answer, checked = answer.filter((x) => x.checked).length;
  const start = (action: string, designs?: string[]) => run(() => api.post("/ask-eval", { action, designs }), "Queued").then(e.reload);
  const last = (set: string) => (d.runs as Row[]).filter((r) => r.set_name === set);
  return (
    <>
      <p className="muted type-intro">Questions with known answers, to measure Ask before and after a change. The search test is free and runs
        locally. The answer test asks Claude through the API and counts against the month's API budget.</p>
      <div className="test-cards">
        <section className="card">
          <h3>Search</h3>
          <p className="small muted">{d.retrieval.length} questions, each written from one claim. Does search find that claim, and does Focused mode show it to Claude?</p>
          {last("retrieval").slice(0, 3).map((r) => (
            <p key={r.id} className="small"><When at={r.created_at} />: found in the top 10 for <b>{pct(r.summary.recall_at_10)}</b>,
              shown to Claude for <b>{pct(r.summary.context_hit)}</b> (MRR {r.summary.mrr})</p>))}
          <div className="row">
            <button disabled={busy || active || !d.retrieval.length} onClick={() => start("retrieval")}>Test search</button>
          </div>
        </section>
        <section className="card">
          <h3>Answers</h3>
          <p className="small muted">{answer.length} questions in six kinds, {checked} checked by you. Only checked questions are asked; Whole and Focused are compared on the same ones.</p>
          {last("answer").slice(0, 4).map((r) => (
            <p key={r.id} className="small"><When at={r.created_at} />: <b>{r.design === "whole" ? "Whole" : "Focused"}</b> right on {r.summary.right} of {r.summary.items} ({pct(r.summary.share)})</p>))}
          <div className="row">
            <button disabled={busy || active || !checked} onClick={() => start("answers", ["whole", "focused"])}>Compare Whole and Focused</button>
          </div>
        </section>
        <section className="card">
          <h3>Test questions</h3>
          <p className="small muted">Claude writes them from your claims: one question per claim for search, and grouped questions of every kind for answers. Check the answer questions before they count.</p>
          <div className="row"><button disabled={busy || active} onClick={() => start("generate")}>{d.retrieval.length ? "Write more" : "Write test questions"}</button></div>
          {(d.jobs as Row[]).slice(0, 2).map((j) => <p key={j.id} className="small muted">{j.input?.action}: {j.status}{j.status_reason ? ` · ${j.status_reason}` : ""}</p>)}
        </section>
      </div>
      {answer.length > 0 && (
        <section className="ask-items">
          <h3>Answer questions</h3>
          <ul>
            {answer.map((it) => (
              <li key={it.id} className={it.checked ? "checked" : ""}>
                <label className="row baseline">
                  <input type="checkbox" checked={it.checked} disabled={busy}
                    onChange={(ev) => run(() => api.patch(`/ask-eval/${it.id}`, { checked: ev.target.checked })).then(e.reload)} />
                  <span className="grow"><Badge tone="muted">{KIND_LABEL[it.kind] ?? it.kind}</Badge> {it.question}
                    {it.history?.length > 0 && <span className="small muted"> (after: {it.history.map((h: Row) => h.question).join(" → ")})</span>}</span>
                </label>
                <p className="small muted">Expected: {it.expected || "—"}{it.gold.length > 0 && ` · from ${it.gold.length} ${it.gold.length === 1 ? "claim" : "claims"}`}
                  {it.hidden.length > 0 && ` · ${it.hidden.length} hidden`}
                  {" · "}<button className="link-button" disabled={busy} onClick={() => run(() => api.del(`/ask-eval/${it.id}`), "Removed").then(e.reload)}>Remove</button></p>
              </li>))}
          </ul>
        </section>)}
    </>
  );
}

const pct = (x: number) => `${Math.round((x ?? 0) * 100)}%`;
