// Formulas in lesson answers: Claude writes LaTeX between \( … \) (inline) and \[ … \] (display), never $ … $ (prices).
// They are read by the markdown parser itself, like code, so markdown never touches what's inside (underscores, *,
// backslashes), and typeset by KaTeX in the browser: text colour, so light and dark both work, with MathML for
// screen readers.
import katex from "katex";
import "katex/dist/katex.min.css";
import DOMPurify from "dompurify";
import { Marked, type TokenizerAndRendererExtension } from "marked";

/** A formula as HTML. Square brackets are written as entities so the page's [n] citation markers, added after this,
 *  never land inside a formula. A formula KaTeX can't read is shown as its source, in the error colour. */
export function tex(src: string, display: boolean): string {
  const html = katex.renderToString(src, { displayMode: display, throwOnError: false, output: "htmlAndMathml",
    strict: "ignore", trust: false });
  return html.replace(/\[/g, "&#91;").replace(/\]/g, "&#93;");
}

type MathToken = { type: string; raw: string; text: string; display?: boolean };

const block: TokenizerAndRendererExtension = {
  name: "texBlock", level: "block",
  start: (src) => { const i = src.indexOf("\\["); return i < 0 ? undefined : i; },
  tokenizer(src) {
    const m = /^ {0,3}\\\[([\s\S]+?)\\\][ \t]*(?:\n+|$)/.exec(src);
    return m ? { type: "texBlock", raw: m[0], text: m[1].trim() } : undefined;
  },
  renderer: (t) => `<div class="math-display">${tex((t as MathToken).text, true)}</div>\n`,
};

const inline: TokenizerAndRendererExtension = {
  name: "texInline", level: "inline",
  start: (src) => { const i = src.search(/\\[([]/); return i < 0 ? undefined : i; },
  tokenizer(src) {
    const m = /^\\\(([\s\S]+?)\\\)/.exec(src) ?? /^\\\[([\s\S]+?)\\\]/.exec(src);
    return m ? { type: "texInline", raw: m[0], text: m[1].trim(), display: m[0].startsWith("\\[") } : undefined;
  },
  renderer: (t) => (t as MathToken).display
    ? `<span class="math-display">${tex((t as MathToken).text, true)}</span>` : tex((t as MathToken).text, false),
};

/** A markdown parser that knows formulas. Only lessons use it; other pages keep the plain one. */
export const mathMarked = new Marked({ extensions: [block, inline] });

/** Markdown with formulas, as sanitised HTML. */
export const mathHtml = (md: string) => DOMPurify.sanitize(mathMarked.parse(md, { async: false }) as string);
export const mathInline = (md: string) => DOMPurify.sanitize(mathMarked.parseInline(md, { async: false }) as string);
