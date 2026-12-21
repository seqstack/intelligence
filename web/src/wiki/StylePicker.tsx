import { Fragment, useEffect, useRef } from "react";
import type { Row } from "../api";

/** The style for a page's next banner: every style as a small owl drawn in it, grouped by period, oldest first. */
export function StylePicker({ styles, value, onPick, onDraw, onClose, drawLabel, disabled }: {
  styles: Row[]; value: string; onPick: (key: string) => void; onDraw: () => void; onClose: () => void;
  drawLabel: string; disabled: boolean;
}) {
  const panel = useRef<HTMLElement>(null);
  useEffect(() => {
    panel.current?.scrollIntoView({ block: "nearest", behavior: "smooth" });
    panel.current?.querySelector<HTMLElement>(".sp-grid [aria-pressed=true], .sp-surprise")?.focus({ preventScroll: true });
  }, []);
  const periods: { name: string; span: string; styles: Row[] }[] = [];
  for (const s of styles) {
    const last = periods[periods.length - 1];
    const name = s.period ?? "All styles";
    if (last?.name === name) last.styles.push(s);
    else periods.push({ name, span: s.period_span ?? "", styles: [s] });
  }
  const chosen = value ? styles.find((s) => s.key === value) : undefined;
  const painted = styles.filter((s) => s.renderer === "image").length;

  return (
    <section ref={panel} className="style-picker" aria-label="Choose a style for the next banner"
      onKeyDown={(e) => { if (e.key === "Escape") { e.stopPropagation(); onClose(); } }}>
      <header className="sp-head">
        <div>
          <h3>Choose a style</h3>
          <p className="muted small">{styles.length} styles, oldest first, each shown as an owl, the old symbol of wisdom. Point at one to read about it.
            {painted > 0 && <> Styles marked <span className="sp-mark" aria-hidden="true" /> are painted by an image model on this Mac.</>}</p>
        </div>
        <button type="button" className="sp-surprise" aria-pressed={!value} onClick={() => onPick("")}
          title="A style picked at random, avoiding ones that nearby pages already use">
          <svg viewBox="0 0 24 24" width="16" height="16" aria-hidden="true"><path d="M3 17h3.5c2 0 3.2-1 4.3-2.8L13 10.8C14.1 9 15.3 8 17.3 8H21m0 0-3-3m3 3-3 3M3 7h3.5c1.5 0 2.5.6 3.4 1.6M21 17h-3.7c-1.5 0-2.6-.6-3.5-1.7M21 17l-3-3m3 3-3 3" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" /></svg>
          Surprise me
        </button>
        <button type="button" className="ghost sp-close" onClick={onClose} aria-label="Close the style picker">
          <svg viewBox="0 0 16 16" width="16" height="16" aria-hidden="true"><path d="M4 4l8 8M12 4l-8 8" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" /></svg>
        </button>
      </header>

      <div className="sp-body">
        <div className="sp-grid">
          {periods.map((p) => (
            <Fragment key={p.name}>
              <div className="sp-period" role="presentation"><b>{p.name}</b><span>{p.span}</span></div>
              {p.styles.map((s) => (
                <Tile key={s.key} on={value === s.key} onClick={() => onPick(s.key)} name={s.name}
                  title={`${s.name} · ${s.era}\n${s.about}${s.available ? "" : "\n(Needs the image model, which is not installed.)"}`}
                  painted={s.renderer === "image"} disabled={!s.available}>
                  {s.swatch ? <img src={s.swatch} alt="" loading="lazy" /> : <span className="sp-none" aria-hidden="true">{s.name.slice(0, 1)}</span>}
                </Tile>
              ))}
            </Fragment>
          ))}
        </div>
      </div>

      <footer className="sp-foot">
        <div className="sp-chosen">
          {chosen ? <><b>{chosen.name}</b><span className="muted"> · {chosen.era}</span><p className="small muted">{chosen.about}</p></>
            : <><b>Surprise me</b><p className="small muted">A random style, avoiding ones that nearby pages already use.</p></>}
        </div>
        <button type="button" onClick={onClose}>Cancel</button>
        <button type="button" className="primary" disabled={disabled} onClick={onDraw}>{drawLabel}</button>
      </footer>
    </section>
  );
}

function Tile({ on, onClick, name, title, painted, disabled, children }: {
  on: boolean; onClick: () => void; name: string; title: string; painted?: boolean; disabled?: boolean;
  children: React.ReactNode;
}) {
  return (
    <button type="button" className="sp-tile" aria-pressed={on} onClick={onClick} disabled={disabled} title={title}>
      <span className="sp-art">{children}{painted && <span className="sp-mark" aria-label="painted" />}</span>
      <span className="sp-name">{name}</span>
    </button>
  );
}
