"""Ask's test sets, and running them.

* Retrieval set (300–600 items): questions Claude writes from the claims, one per claim, so each item's gold claim is
  known. Running it costs no model call: it measures whether search finds the gold claim (in its top 10, and in the
  context Focused mode would send).
* Answer set (100–150 items): questions of every kind Ask meets (fact, broad, cross-subject, unanswerable, partly
  answerable, follow-up), written by Claude from pages and their claims and marked checked once the owner has looked
  them over. Running it asks the questions through the Claude API in one or more designs; an item counts as right
  when the answerability verdict is the expected one and the answer cites a gold claim. Two designs are compared
  pairwise with McNemar's test; with about 100 items, differences under ~9 points are ties.

Job input: {"action": "generate", "sets": ["retrieval", "answer"]} | {"action": "retrieval"} |
{"action": "answers", "designs": ["focused", "whole"]}.
"""

from __future__ import annotations

import math
import random
from typing import Any

from psycopg.types.json import Jsonb

from intelligence.jobs.context import Interrupted, JobContext, S, SA, enum, obj, structured_profile
from intelligence.services import encyclopedia as enc

_ARR = lambda item: {"type": "array", "items": item}  # noqa: E731
RETRIEVAL_TARGET = 400
GEN_BATCH = 40
ANSWER_GROUPS = 7

GEN_SCHEMA = obj({"items": _ARR(obj({"claim": S, "question": S}))})
GEN_PROMPT = """Write test questions for a search engine over a personal knowledge base. For each claim below,
write the question a curious person would naturally ask whose answer is that claim. Ask about the subject, in the
words a person would use, not by copying the claim's wording; vary the forms (what, how, why, when, is it true
that…). The question must be answerable by that claim alone and must name the subject (no "it", "they").

Claims (ref: statement):
{claims}"""

KINDS = ("fact", "broad", "cross_subject", "unanswerable", "partial", "follow_up")
ANSWER_SCHEMA = obj({"items": _ARR(obj({
    "kind": enum(*KINDS), "question": S, "previous_question": S, "claims": SA, "hide": SA, "expected": S}))})
ANSWER_PROMPT = """Write test questions for a question-answering assistant over a personal encyclopedia. Below are
some of its pages with their claims (refs like c12). Write {n} items, mixing these kinds:
- fact: a specific fact one or two claims answer. claims: those refs.
- broad: "what do we know about X?" for a page. claims: the 3–6 refs a good overview must cite.
- cross_subject: a question that needs claims from two pages in different subject areas. claims: refs from both.
- unanswerable: a natural question on the same subjects that no claim answers (check carefully). claims: [].
- partial: a question two claims answer together; hide: one of them (it is withheld when asking), claims: the other.
- follow_up: previous_question is a first question; question is a short follow-up that only makes sense after it
  ("and for whites?"). claims: refs answering the follow-up.
expected: one sentence saying what a good answer says (or that the knowledge doesn't cover it).
previous_question is "" except for follow_up; hide is [] except for partial.

Pages:
{pages}"""


async def ask_eval(ctx: JobContext) -> tuple[str, str | None]:
    inp = ctx.job["input"] or {}
    action = inp.get("action") or "retrieval"
    if action == "generate":
        out = {}
        if "retrieval" in (inp.get("sets") or ["retrieval", "answer"]):
            out["retrieval"] = await generate_retrieval(ctx, inp.get("n") or RETRIEVAL_TARGET)
        if "answer" in (inp.get("sets") or ["retrieval", "answer"]):
            out["answer"] = await generate_answers(ctx)
        ctx.update(output=out)
        return "completed", f"wrote {sum(out.values())} test questions"
    if action == "retrieval":
        res = run_retrieval(ctx.conn)
        ctx.update(output=res["summary"])
        return "completed", (f"found the gold claim for {res['summary']['context_hit']:.0%} of "
                             f"{res['summary']['items']} questions")
    if action == "answers":
        res = await run_answers(ctx, inp.get("designs") or ["focused"])
        ctx.update(output=res)
        return "completed", "; ".join(f"{d}: {r['right']}/{r['items']} right" for d, r in res["designs"].items())
    raise Interrupted("failed", f"unknown action {action}")


# --------------------------------------------------------------------------- generating

async def generate_retrieval(ctx: JobContext, n: int) -> int:
    conn = ctx.conn
    have = {r["c"] for r in conn.execute(
        "SELECT unnest(gold_claims) AS c FROM ask_eval_item WHERE set_name = 'retrieval'")}
    claims = [c for c in enc.active_claims(conn) if c["claim_id"] not in have]
    random.Random(7).shuffle(claims)
    by_ws: dict[str, list[dict[str, Any]]] = {}
    for c in claims:
        by_ws.setdefault(c["workspace_id"], []).append(c)
    picked: list[dict[str, Any]] = []
    while len(picked) < n - len(have) and any(by_ws.values()):  # an even spread over the subjects
        for k in list(by_ws):
            if by_ws[k] and len(picked) < n - len(have):
                picked.append(by_ws[k].pop())
    made = 0
    for i in range(0, len(picked), GEN_BATCH):
        batch = picked[i:i + GEN_BATCH]
        refs = {f"c{j + 1}": c for j, c in enumerate(batch)}
        o = await ctx.session(GEN_PROMPT.format(claims="\n".join(f"- {r}: {c['statement'][:400]}"
                                                                 for r, c in refs.items())),
                              structured_profile("ask_eval_generate", GEN_SCHEMA, max_turns=3, budget=1.0))
        ctx.ensure(o)
        for it in (o.result.structured_output or {}).get("items") or []:
            c = refs.get((it.get("claim") or "").strip())
            q = (it.get("question") or "").strip()
            if c and len(q) > 8:
                made += conn.execute(
                    "INSERT INTO ask_eval_item (set_name, kind, question, gold_claims, checked) "
                    "VALUES ('retrieval', 'fact', %s, %s, true)", (q, [c["claim_id"]])).rowcount
    return made


async def generate_answers(ctx: JobContext, per_group: int = 18) -> int:
    conn = ctx.conn
    ps = [p for p in enc.pages(conn, "live") if p["n_claims"] >= 2] or [
        p for p in conn.execute("SELECT t.*, 0 AS n_claims FROM topic t WHERE kind = 'topic' AND status = 'live'")]
    rng = random.Random(11)
    rng.shuffle(ps)
    by_ws: dict[str, list[dict[str, Any]]] = {}
    for p in ps:
        by_ws.setdefault(p["workspace_id"], []).append(p)
    subjects = list(by_ws)
    made = 0
    for g in range(ANSWER_GROUPS):
        if not subjects:
            break
        two = [subjects[g % len(subjects)], subjects[(g + 1) % len(subjects)]]
        group = [p for w in dict.fromkeys(two) for p in by_ws[w][g * 4 % max(1, len(by_ws[w])):][:4]]
        refs: dict[str, Any] = {}
        blocks = []
        for p in group:
            lines = [f"## {p['title']}"]
            for c in enc.page_claims(conn, p["id"])[:14]:
                r = f"c{len(refs) + 1}"
                refs[r] = c["claim_id"]
                lines.append(f"- {r}: {c['statement'][:300]}")
            blocks.append("\n".join(lines))
        if not refs:
            continue
        o = await ctx.session(ANSWER_PROMPT.format(n=per_group, pages="\n\n".join(blocks)),
                              structured_profile("ask_eval_generate", ANSWER_SCHEMA, max_turns=3, budget=1.5))
        ctx.ensure(o)
        for it in (o.result.structured_output or {}).get("items") or []:
            q = (it.get("question") or "").strip()
            if len(q) < 6 or it.get("kind") not in KINDS:
                continue
            gold = [refs[r] for r in it.get("claims") or [] if r in refs]
            hide = [refs[r] for r in it.get("hide") or [] if r in refs]
            hist = [{"question": it["previous_question"].strip()}] if (it.get("previous_question") or "").strip() else []
            made += conn.execute(
                """INSERT INTO ask_eval_item (set_name, kind, question, history, gold_claims, hidden_claims, expected)
                   VALUES ('answer', %s, %s, %s, %s, %s, %s)""",
                (it["kind"], q, Jsonb(hist), gold, hide, (it.get("expected") or "")[:600])).rowcount
    return made


# --------------------------------------------------------------------------- retrieval

def run_retrieval(conn: Any, emb: Any = None) -> dict[str, Any]:
    """For each retrieval item: the gold claim's rank in search, and whether Focused mode's context holds it."""
    from intelligence.jobs import ask_api
    from intelligence.services import search
    search.refresh(conn, emb)
    k = ask_api.Knowledge(conn)
    items = conn.execute("SELECT * FROM ask_eval_item WHERE set_name = 'retrieval' ORDER BY created_at").fetchall()
    results, hits10, ctx_hits, rr = {}, 0, 0, 0.0
    for it in items:
        gold = {str(c) for c in it["gold_claims"]}
        r = search.rank(conn, it["question"], emb)
        ranked = [cid for cid, _ in r["claims"]]
        pos = next((i for i, cid in enumerate(ranked) if cid in gold), None)
        _, shown, _ = ask_api.focus(conn, k, it["question"], [], emb)
        in_ctx = bool(gold & shown)
        hits10 += pos is not None and pos < 10
        ctx_hits += in_ctx
        rr += 1 / (pos + 1) if pos is not None else 0
        results[str(it["id"])] = {"rank": pos, "in_context": in_ctx}
    n = max(1, len(items))
    summary = {"items": len(items), "recall_at_10": round(hits10 / n, 3), "context_hit": round(ctx_hits / n, 3),
               "mrr": round(rr / n, 3)}
    conn.execute("INSERT INTO ask_eval_run (set_name, design, results, summary) VALUES ('retrieval', 'search', %s, %s)",
                 (Jsonb(results), Jsonb(summary)))
    return {"summary": summary, "results": results}


# --------------------------------------------------------------------------- answers

EXPECT = {"unanswerable": "no", "partial": "partly"}


def graded(it: dict[str, Any], out: dict[str, Any], cited: set[str]) -> bool:
    want = EXPECT.get(it["kind"], "yes")
    gold = {str(c) for c in it["gold_claims"]}
    ok_verdict = out.get("answerable") == want or (want == "yes" and it["kind"] == "broad"
                                                    and out.get("answerable") == "partly")
    return ok_verdict and (not gold or bool(gold & cited) or want == "no")


async def run_answers(ctx: JobContext, designs: list[str]) -> dict[str, Any]:
    """Ask the checked answer items in each design (Claude API; costs money, counted against the month's budget)."""
    from intelligence.jobs import ask_api
    from intelligence.runtime import anthropic_api
    conn = ctx.conn
    items = conn.execute("SELECT * FROM ask_eval_item WHERE set_name = 'answer' AND checked ORDER BY created_at").fetchall()
    if not items:
        raise Interrupted("failed", "no checked answer items yet: check some in Engine room › Ask tests")
    per: dict[str, dict[str, bool]] = {}
    out: dict[str, Any] = {"designs": {}}
    spent = 0.0
    for d in designs:
        right: dict[str, bool] = {}
        for it in items:
            anthropic_api.check_budget(conn)
            k = ask_api.Knowledge(conn)
            for c in it["hidden_claims"]:
                k.claims.pop(str(c), None)
            k.refs = {ask_api.claim_ref(cid): c for cid, c in k.claims.items()}
            hist = [{"question": h["question"], "answer": "", "view": ""} for h in it["history"]]
            try:
                if d == "whole":
                    raw, usage = await ask_api.call(ask_api.render_whole(k, conn), hist, it["question"])
                    visible = k.refs
                else:
                    raw, usage, visible, _, _ = await ask_api._answer_focused(conn, k, it["question"], hist, [], "low")
            except Exception as e:  # noqa: BLE001 - one failed item is a wrong answer, not a failed run
                right[str(it["id"])] = False
                ctx.note("ask_eval.error", item=str(it["id"]), error=str(e)[:200])
                continue
            spent += usage["cost_usd"]
            got = ask_api.resolve(raw, {"refs": visible, "pages": k.pages})
            cited = {str(c["claim_id"]) for c in got["cited_claims"]}
            right[str(it["id"])] = graded(it, raw, cited)
        per[d] = right
        r = sum(right.values())
        out["designs"][d] = {"items": len(items), "right": r, "share": round(r / len(items), 3)}
        conn.execute("INSERT INTO ask_eval_run (set_name, design, results, summary) VALUES ('answer', %s, %s, %s)",
                     (d, Jsonb(right), Jsonb(out["designs"][d])))
    if len(designs) >= 2:
        out["mcnemar"] = mcnemar(per[designs[0]], per[designs[1]])
    ctx.update(notional_cost_usd=round(spent, 4), usage={"via": "api", "cost_usd": round(spent, 4)})
    return out


def mcnemar(a: dict[str, bool], b: dict[str, bool]) -> dict[str, Any]:
    """McNemar's test (continuity-corrected) on paired right/wrong results."""
    keys = a.keys() & b.keys()
    only_a = sum(1 for k in keys if a[k] and not b[k])
    only_b = sum(1 for k in keys if b[k] and not a[k])
    if only_a + only_b == 0:
        return {"only_first": 0, "only_second": 0, "p": 1.0, "tie": True}
    chi2 = (abs(only_a - only_b) - 1) ** 2 / (only_a + only_b)
    p = math.erfc(math.sqrt(chi2 / 2))
    return {"only_first": only_a, "only_second": only_b, "chi2": round(chi2, 3), "p": round(p, 4), "tie": p >= 0.05}
