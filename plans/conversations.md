# Plan: open conversations, Save this and Dive deeper

Status (2026-12-12): steps 1–4 built and tested.

## What changes for you

- **Two ways to talk in Ask.** *My encyclopedia* works as before: answers come only from checked claims. *Open
  conversation* lets Claude answer the way it would in a chat. It uses your encyclopedia first, then its own
  knowledge and the web, and it gives opinions and recommendations. Every answer shows where each part comes from:
  - a numbered marker for a checked claim (as now),
  - a "web" marker for a page Claude found while answering,
  - a "your note" marker for something you decided earlier,
  - no marker: Claude's own knowledge or judgement, which nobody has checked.
- **Save this** turns a conversation into three things, because they deserve different treatment:
  - **Facts** ("Paul Bara was a founder of the Special Club in 1971") go to a research run. It finds a source for
    each one and stages it, and the usual checker and gate decide what enters the encyclopedia. Nothing Claude
    said in a chat becomes a claim without a source.
  - **Your decisions and preferences** ("Vilmart is out: I've visited and was never impressed") are saved as
    your notes, with your reasons. They are yours, so nobody checks them.
  - **The plan itself** (the lineup, its flights, the budget, prices with their date) is saved as a **project**,
    a short document linked to the conversation and the subject.

  Saving again later updates the project, adds only new notes and sends only new facts.
- **Dive deeper** starts by agreeing the question. Claude reads the conversation and offers two to four sharp
  research questions, each with why it matters and its scope. You pick one, edit it or write your own, and pick
  the research mode. The run gets a brief of the conversation (what was established, your constraints and
  preferences), so you don't repeat yourself. When it finishes, its report appears in the conversation and an
  item on Today says it's ready.
- **Found later.** Projects are listed above the conversations in Ask. Ask, in both modes, knows your notes and
  projects: "what did I decide about Vilmart?" gets an answer that cites your note. The ask bar's search finds
  projects too.

## Why it is built this way

- The wiki stays claims-only, as before. A chat is where ideas start, not where facts are proven. Save this sends
  the facts through the same research → check → gate path as everything else, with no new approval step.
- Your own judgements are not facts about the world, so they are never sent to be checked, and they are never shown
  as encyclopedia facts.
- A tasting plan is not an encyclopedia page. Projects are a small new kind of thing that *links to* subjects and
  pages, so the encyclopedia doesn't fill up with plans.

## The pieces

| Piece | Where |
|---|---|
| `ask_thread.mode` (`knowledge` \| `open`), `ask_thread.web`, `ask_thread.brief`; tables `project` and `owner_note`; inbox kind `report` | `db/migrations/016_conversations.sql` |
| Open mode: a web search call (server-side `web_search`, at most 5 searches, or 8 at high effort and above) gathers notes with numbered sources. The answer call then writes the structured answer with `[c…]`, `[wN]` and `[o…]` markers. These are two calls because structured output can't carry search citations. | `jobs/ask_api.py` |
| Your notes and projects as a cached block after the knowledge, in both modes | `jobs/ask_api.py` (`render_notes`) |
| Streamed answers (both modes): `POST /api/ask/stream` sends each step (web searches with their queries, the encyclopedia read, Explore steps), the answer's text as Claude writes it, then the finished turn. The answer runs in its own task, so it finishes and is saved even if the page goes away. The page falls back to `POST /api/ask` on a server without it. | `jobs/ask_api.py` (`PROGRESS`, `_relay`, `partial_string`), `api.py`, `web/src/pages/Ask.tsx` (`PendingTurn`) |
| Save this: one structured call sorts the conversation into project, notes and facts; facts become a research run (`input.purpose = check_facts`) | `jobs/converse.py`, `POST /api/threads/{id}/save` |
| Dive deeper: `POST /api/threads/{id}/deeper/questions` (brief + questions), `POST /api/threads/{id}/deeper` (starts the run with the brief) | `jobs/converse.py`, `services/subjects.py`, `profiles.build_prompt` |
| Runs from a conversation: `research_job.input.from_thread`; the thread shows them with their report; a finished run opens a `report` inbox item | `jobs/ask.py`, `jobs/research.py` |
| Projects: list, read, edit the text, fade a note, delete | `GET/PATCH/DELETE /api/projects…`, `POST /api/notes/{id}/fade` |
| UI: mode switch and web toggle in the composer, source markers, Save and Dive deeper in the conversation header, runs and reports in the thread, projects in the Ask sidebar and on their own page | `web/src/pages/Ask.tsx`, `web/src/pages/Project.tsx` |

## Cost

Open mode uses the Claude API, as Ask already does, within the same monthly budget
(`INTELLIGENCE_API_MONTHLY_USD`). A web search costs $0.01 on top of tokens, and each answer records its searches
and cost. Turning the web off for a conversation skips the search call entirely. Save this and Dive deeper make one
small API call each. The research runs they start use the subscription, like all research.

## Steps

1. Migration, open mode with web search, notes in Ask's context. Tests with a stubbed API.
2. Save this: sorting, project, notes, the fact-checking run. Tests.
3. Dive deeper: questions, brief, the run, its report in the thread, the inbox item. Tests.
4. UI: mode switch, markers, Save, Dive deeper, runs, projects page. Screenshots in light and dark.

## Later

- **Import a conversation.** Paste a chat from elsewhere (like the champagne one) as a conversation, then Save or
  Dive deeper from it.
- Projects on Today, with the runs they are waiting on.
