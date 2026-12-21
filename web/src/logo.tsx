import { useEffect, useState } from "react";
import { titlePrefix } from "./ui";

/* Light through the i. One shape, two states: violet when nothing runs, the full spectrum while an agent works.
   Drawn on a 32 grid. Bands leave along the whole stem (from a point it read as a K), and their heights give each
   colour the same visible area. The small cut has three bands and sits on whole pixels at 16. */
const SPECTRUM = ["#ff6b4a", "#ffb52e", "#2fd09a", "#4a97ff", "#a56bff"];
const VIOLET = ["#d3ccff", "#b4a9ff", "#9688fc", "#7867f3", "#5d4be6"];
const SMALL = { on: ["#ff6b4a", "#2fd09a", "#a56bff"], off: ["#cbc3ff", "#9688fc", "#6655ec"] };

/** Each band runs on to the lower edge and the next one covers it, so no hairlines show between them. */
function bands(x: number, [a, b]: number[], [c, d]: number[], heights: number[]): string[] {
  let t = 0;
  return heights.map((h) => {
    const p = `M${x} ${+(a + (b - a) * t).toFixed(2)}L33 ${+(c + (d - c) * t).toFixed(2)}V${d}L${x} ${b}Z`;
    t += h;
    return p;
  });
}
const FAN = bands(16.4, [13, 27], [-3, 37], [.209, .181, .181, .181, .248]);
const FAN_SMALL = bands(14, [12, 28], [-4, 38], [.329, .296, .375]);

export function Logo({ on = false, size = 32 }: { on?: boolean; size?: number }) {
  return (
    <svg className={`logo${on ? " on" : ""}`} aria-hidden="true" width={size} height={size} viewBox="0 0 32 32">
      <rect className="tile" width="32" height="32" />
      {FAN.map((d, i) => <path key={i} d={d} fill={VIOLET[i]} />)}
      <g className="lit">{FAN.map((d, i) => <path key={i} d={d} fill={SPECTRUM[i]} />)}</g>
      <path d="M9 13h6v14H9z" fill="#fff" /><circle cx="12" cy="8" r="3.3" fill="#fff" />
    </svg>
  );
}

/** The tab icon. The tile follows the system's scheme, because the browser's tabs do, not the app's theme. */
function tabIcon(on: boolean, waiting: boolean, dark: boolean): string {
  const fan = FAN_SMALL.map((d, i) => `<path d="${d}" fill="${SMALL[on ? "on" : "off"][i]}"/>`).join("");
  return `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 32 32"><clipPath id="c"><rect width="32" height="32" rx="7.5"/></clipPath>`
    + `<mask id="m"><path d="M0 0h32v32H0z" fill="#fff"/>${waiting ? '<circle cx="26" cy="26" r="8.2"/>' : ""}</mask>`
    + `<g mask="url(#m)"><g clip-path="url(#c)"><path d="M0 0h32v32H0z" fill="${dark ? "#2d2f3c" : "#111114"}"/>${fan}`
    + `<path d="M6 12h6v16H6z" fill="#fff"/><circle cx="9" cy="7" r="3.4" fill="#fff"/></g></g>`
    + `${waiting ? '<circle cx="26" cy="26" r="5.8" fill="#f9591f"/>' : ""}</svg>`;
}

const scheme = window.matchMedia("(prefers-color-scheme: dark)");

/** Keeps the browser tab in step with the header: lit while an agent works, a dot while a decision waits. */
export function useTab(on: boolean, waiting: boolean, progress?: { done: number; total: number; doing?: string } | null) {
  const [dark, setDark] = useState(scheme.matches);
  useEffect(() => {
    const f = () => setDark(scheme.matches);
    scheme.addEventListener("change", f);
    return () => scheme.removeEventListener("change", f);
  }, []);
  useEffect(() => {
    const link = document.querySelector<HTMLLinkElement>('link[rel="icon"][type="image/svg+xml"]');
    if (link) link.href = `data:image/svg+xml,${encodeURIComponent(tabIcon(on, waiting, dark))}`;
  }, [on, waiting, dark]);
  const prefix = progress ? `${progress.doing ?? "Checking"} ${progress.done} of ${progress.total}` : "";
  useEffect(() => titlePrefix(prefix), [prefix]);
}
