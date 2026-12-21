// Formulas in one variable, read without evaluating anything as code: the lesson plots draw them, and a quiz shows
// what a typed answer reads as. The server reads the same language to mark answers (services/formula.py).
//
// Numbers, the variable, pi and e, + - * / ^, parentheses, the functions below, and implicit multiplication ("2x",
// "3sin(x)", "x(x+1)", "sinx" for sin(x)). "**" is ^, "π" pi, "√" sqrt, "²"/"³" powers, "·"/"×" *.

export type Node =
  | { k: "num"; v: number; src: string }
  | { k: "var" }
  | { k: "const"; name: "pi" | "e" }
  | { k: "add" | "sub" | "mul" | "div" | "pow"; a: Node; b: Node; implicit?: boolean }
  | { k: "neg"; a: Node }
  | { k: "fn"; f: string; a: Node; paren: boolean };

const FUNCS: Record<string, (v: number) => number> = {
  sin: Math.sin, cos: Math.cos, tan: Math.tan, asin: Math.asin, acos: Math.acos, atan: Math.atan, sinh: Math.sinh,
  cosh: Math.cosh, tanh: Math.tanh, exp: Math.exp, ln: Math.log, log: Math.log, log10: Math.log10, sqrt: Math.sqrt,
  abs: Math.abs, floor: Math.floor, ceil: Math.ceil, sign: Math.sign,
};
const CONSTS = { pi: Math.PI, e: Math.E };

export function normalise(formula: string): string {
  return formula.replace(/\s+/g, "").replace(/\*\*/g, "^").replace(/π/g, "pi").replace(/√/g, "sqrt")
    .replace(/²/g, "^2").replace(/³/g, "^3").replace(/[·×]/g, "*").replace(/÷/g, "/").replace(/[−–]/g, "-");
}

/** The formula as a tree. Throws on anything it can't read. */
export function parse(formula: string, variable = "x"): Node {
  const s = normalise(formula);
  if (!s) throw new Error("there is nothing to read");
  let i = 0;
  const fail = (): never => { throw new Error(`can't read “${formula.trim()}” at character ${i + 1}`); };
  const startsAtom = () => i < s.length && /[0-9.a-z(]/i.test(s[i]);
  const expr = (): Node => {
    let a = term();
    while (s[i] === "+" || s[i] === "-") { const k = s[i++] === "+" ? "add" : "sub"; a = { k, a, b: term() }; }
    return a;
  };
  const term = (): Node => {
    let a = unary();
    for (;;) {
      if (s[i] === "*" || s[i] === "/") { const k = s[i++] === "*" ? "mul" : "div"; a = { k, a, b: unary() }; }
      else if (startsAtom()) a = { k: "mul", a, b: power(), implicit: true };
      else return a;
    }
  };
  const unary = (): Node => {
    if (s[i] === "-") { i++; return { k: "neg", a: unary() }; }
    if (s[i] === "+") { i++; return unary(); }
    return power();
  };
  const power = (): Node => {
    const a = atom();
    if (s[i] !== "^") return a;
    i++;
    return { k: "pow", a, b: unary() };
  };
  const atom = (): Node => {
    const num = /^(?:\d+\.?\d*|\.\d+)/.exec(s.slice(i));
    if (num) { i += num[0].length; return { k: "num", v: Number(num[0]), src: num[0] }; }
    if (s[i] === "(") { i++; const a = expr(); if (s[i++] !== ")") fail(); return a; }
    const id = /^[a-z][a-z0-9]*/i.exec(s.slice(i));
    if (!id) return fail();
    const w = id[0].toLowerCase();
    // The longest known name the identifier starts with: "sinx" is sin(x).
    const fn = Object.keys(FUNCS).filter((k) => w.startsWith(k)).sort((a, b) => b.length - a.length)[0];
    if (fn && (s[i + fn.length] === "(" || w.length > fn.length)) {
      i += fn.length;
      const paren = s[i] === "(";
      return { k: "fn", f: fn, a: paren ? atom() : power(), paren };
    }
    if (variable && w.startsWith(variable)) { i += variable.length; return { k: "var" }; }
    const c = (["pi", "e"] as const).find((k) => w.startsWith(k));
    if (c) { i += c.length; return { k: "const", name: c }; }
    return fail();
  };
  const tree = expr();
  if (i !== s.length) fail();
  return tree;
}

export function evaluate(n: Node, x: number): number {
  switch (n.k) {
    case "num": return n.v;
    case "var": return x;
    case "const": return CONSTS[n.name];
    case "neg": return -evaluate(n.a, x);
    case "fn": return FUNCS[n.f](evaluate(n.a, x));
    case "add": return evaluate(n.a, x) + evaluate(n.b, x);
    case "sub": return evaluate(n.a, x) - evaluate(n.b, x);
    case "mul": return evaluate(n.a, x) * evaluate(n.b, x);
    case "div": return evaluate(n.a, x) / evaluate(n.b, x);
    case "pow": return Math.pow(evaluate(n.a, x), evaluate(n.b, x));
  }
}

/** A formula in x as a function. Throws if it can't be read. */
export function compile(formula: string, variable = "x"): (x: number) => number {
  const tree = parse(formula, variable);
  return (x) => evaluate(tree, x);
}

// --------------------------------------------------------------------------- as LaTeX, for "reads as"

const TEX_FN: Record<string, string> = {
  sin: "\\sin", cos: "\\cos", tan: "\\tan", asin: "\\arcsin", acos: "\\arccos", atan: "\\arctan", sinh: "\\sinh",
  cosh: "\\cosh", tanh: "\\tanh", ln: "\\ln", log: "\\log", log10: "\\log_{10}", floor: "\\operatorname{floor}",
  ceil: "\\operatorname{ceil}", sign: "\\operatorname{sign}",
};
const atomic = (n: Node) => n.k === "num" || n.k === "var" || n.k === "const";
const sum = (n: Node) => n.k === "add" || n.k === "sub" || n.k === "neg";
const wrap = (t: string) => `\\left(${t}\\right)`;
const PLAIN = ["sqrt", "abs", "exp"];
/** Whether a product's left side ends in a function whose argument has no parentheses ("2 sin x"). */
const endsBare = (n: Node): boolean =>
  n.k === "fn" ? !PLAIN.includes(n.f) && atomic(n.a) : n.k === "mul" ? endsBare(n.b) : false;

/** The tree as LaTeX, the way the formula would be written by hand. */
export function toTex(n: Node, variable = "x"): string {
  const t = (m: Node) => toTex(m, variable);
  switch (n.k) {
    case "num": return n.src;
    case "var": return variable;
    case "const": return n.name === "pi" ? "\\pi" : "e";
    case "neg": return "-" + (sum(n.a) ? wrap(t(n.a)) : t(n.a));
    case "add": return `${t(n.a)} + ${t(n.b)}`;
    case "sub": return `${t(n.a)} - ${sum(n.b) ? wrap(t(n.b)) : t(n.b)}`;
    case "div": return `\\frac{${t(n.a)}}{${t(n.b)}}`;
    case "pow": {
      const base = atomic(n.a) && !(n.a.k === "num" && n.a.v < 0) ? t(n.a) : wrap(t(n.a));
      return `${base}^{${t(n.b)}}`;
    }
    case "mul": {
      const l = sum(n.a) ? wrap(t(n.a)) : t(n.a);
      const r = sum(n.b) ? wrap(t(n.b)) : t(n.b);
      // A dot where juxtaposition would read wrong: before a number ("2 · 3", "x · 2²"), or after a function
      // written without parentheses ("sin x · x²").
      const dot = n.b.k === "num" || (n.b.k === "pow" && n.b.a.k === "num") || endsBare(n.a);
      return `${l}${dot ? " \\cdot " : n.b.k === "fn" ? "\\," : " "}${r}`;
    }
    case "fn": {
      if (n.f === "sqrt") return `\\sqrt{${t(n.a)}}`;
      if (n.f === "abs") return `\\left|${t(n.a)}\\right|`;
      if (n.f === "exp") return `e^{${t(n.a)}}`;
      const arg = atomic(n.a) ? ` ${t(n.a)}` : wrap(t(n.a));
      return `${TEX_FN[n.f] ?? n.f}${arg}`;
    }
  }
}

/** The formula in a typed answer: what follows the last "=", so "f'(x) = 2x" reads as "2x". */
export const answerPart = (typed: string) => typed.includes("=") ? typed.slice(typed.lastIndexOf("=") + 1).trim() : typed.trim();

/** What a typed answer reads as, in LaTeX, or why it can't be read. ``variable`` "" reads a plain number ("pi/2").
 *  "+ C" at the end of an integral is kept as written. */
export function reading(typed: string, variable = "x", plusC = false): { tex: string } | { error: string } {
  const part = answerPart(typed);
  const m = plusC ? /^(.*?)\+\s*c\s*$/i.exec(part) : null;
  const src = m ? m[1] : part;
  try {
    const body = toTex(parse(src, variable), variable);
    return { tex: m ? `${body} + C` : body };
  } catch {
    const word = /[a-z]{2,}/i.exec(normalise(src).replace(/(?:a?sinh?|a?cosh?|a?tanh?|exp|ln|log10|log|sqrt|abs|floor|ceil|sign|pi)/gi, " "));
    if (word && !(variable && word[0].toLowerCase() === variable)) return { error: `“${word[0]}” can't be part of a formula. Type one formula` };
    if (/[,;]/.test(src)) return { error: "That looks like more than one answer. Type one formula" };
    return { error: "Can't read this yet" };
  }
}

/** What a typed answer reads as, in LaTeX, or null while it can't be read. */
export function readsAs(typed: string, variable = "x", plusC = false): string | null {
  const r = reading(typed, variable, plusC);
  return "tex" in r ? r.tex : null;
}
