# Intelligence

A local, single-owner learning system: research with Claude Code agents, publish reviewed knowledge, turn it into
tested skills, learn from how those skills perform, and keep every change explainable and reversible.
Interface design notes: `DESIGN.md`. Runtime feasibility checks: `phase0/run_phase0.py`.

## Setup

```sh
conda env create -f environment.yml      # or: conda env update -n intelligence -f environment.yml
conda activate intelligence
createdb intelligence                    # an empty database (or point INTELLIGENCE_DSN at another)
python -m intelligence migrate           # all tables, empty; the extensions need pgvector installed
python -m intelligence seed              # 3 validation workspaces + synthetic evaluation library; starts no jobs
(cd web && npm install && npm run build) # web UI → web/dist, served by the API
```

You need the Claude Code CLI at `~/.local/bin/claude`, logged in with your Claude subscription. You also need
Postgres 15 with pgvector, pg_trgm and pgcrypto, and Node 20 or later to build the UI.

### Painted banners (optional)

The 15 painterly banner styles need a local image model: FLUX.1 [schnell] (Apache 2.0), in its own `flux` env so its
ML stack stays out of the app. Black Forest Labs gates the download: accept the terms on the model's Hugging Face page and
log in first. There are two ways to run it, and the app uses whichever is installed (mflux if both are).

**Apple silicon: [mflux](https://github.com/filipstrand/mflux)** (MLX).

```sh
conda create -n flux -c conda-forge python=3.12 pip && ~/bin/miniforge3/envs/flux/bin/pip install mflux
~/bin/miniforge3/envs/flux/bin/hf auth login
~/bin/miniforge3/envs/flux/bin/mflux-save --model schnell --quantize 8 --path ~/models/flux-schnell-8bit
```

**Linux and other machines: [diffusers](https://github.com/huggingface/diffusers)** (PyTorch). Install the torch build
for your hardware first (CUDA for NVIDIA, ROCm for AMD, XPU for Intel, or CPU only; see pytorch.org), then:

```sh
conda create -n flux -c conda-forge python=3.12 pip && conda activate flux
pip install diffusers transformers accelerate sentencepiece protobuf   # + bitsandbytes on NVIDIA for quantizing
hf auth login
hf download black-forest-labs/FLUX.1-schnell --local-dir ~/models/flux-schnell \
  --exclude flux1-schnell.safetensors ae.safetensors   # skip the single-file copies (24 GB) diffusers does not use
```

Set `INTELLIGENCE_FLUX_PYTHON` to that env's `python` if it is not at `~/bin/miniforge3/envs/flux/bin/python`. How fast it
runs depends on the hardware:

| Hardware | Setting | A banner takes about |
|---|---|---|
| NVIDIA with 24 GB or more | none | seconds |
| NVIDIA with 8–24 GB | `INTELLIGENCE_FLUX_QUANTIZE=4` (or `8` from 16 GB) | tens of seconds |
| AMD (ROCm) or Intel (XPU) GPU | none; under 24 GB the model is moved to the GPU in parts, slowly | tens of seconds to minutes |
| CPU only, 32 GB of memory or more | `INTELLIGENCE_FLUX_TIMEOUT=3600` if renders time out | several minutes or more |

The device is chosen automatically (NVIDIA or AMD, then Intel, then the CPU); `INTELLIGENCE_FLUX_DEVICE` forces one. On a Mac
use mflux: PyTorch's Apple GPU backend ran out of memory in testing.

Override the paths with `INTELLIGENCE_FLUX_BIN` and `INTELLIGENCE_FLUX_MODEL` (mflux) or `INTELLIGENCE_FLUX_DIFFUSERS_MODEL`
(diffusers), pick a runner with `INTELLIGENCE_FLUX_RUNNER=mflux|diffusers`, and turn painting off with `INTELLIGENCE_FLUX=off`.
Without a model the painterly styles are simply not offered. Renders run one at a time, since each loads a model of 17 GB or
more: with mflux about 30 s each once the files are in the disk cache, up to 3 minutes cold. Each PNG is decoded and
re-encoded as WebP before it is stored.

## Run

```sh
python -m intelligence up                # web app on http://127.0.0.1:8770 plus one worker
# or separately:
python -m intelligence serve [--port 8770]
python -m intelligence worker
```

The API binds to 127.0.0.1 and has no authentication. It is meant for one person on one machine.
For UI development, run `npm run dev` in `web/`; it proxies `/api` to port 8770.

## The five places

The top bar (a tab bar on phones) has five places:

- **Today:** what changed, decisions waiting for you, and conversations to continue.
- **Ask:** conversations with follow-ups, either from your encyclopedia or open (Claude's own knowledge and the web), which you can save or take deeper.
- **Wiki:** lessons you can question sentence by sentence.
- **Research:** ask a question, watch every agent at work, then read and challenge the findings.
- **Engine room:** every agent, what it is doing and what it did, plus Knowledge, Skills, Memory, Wisdom, Graph, Status and Encyclopedia.

While an agent runs, a pill in the top bar shows which agent it is and its elapsed time. The Engine room shows its
current output as it is written. When nothing runs, neither appears.

## How it works

| Area | What happens | Who decides |
|---|---|---|
| **Research** | A job runs Claude Code (`claude-opus-5-5`). **The run** draws the question through a prism: one coloured line per agent, with its searches, pages and waits over time, or one line per page when a single agent works. Pick an agent to follow it, or move the slider to replay the run. **Findings** shows each finding as a line, with its source, what the checker did, and your decision or challenge beside it. In `auto` mode (the default) the lead decides whether to split the question among researcher, challenger and verifier workers, and how many, with no cap on agents, turns or spend; it writes its decision as a "Plan:" line. `quick` is always one agent. `research` and `evidence_review` allow workers within fixed limits. Agents stage findings with evidence through an MCP tool, and you watch events live (SSE). A separate verification job then checks every finding against its cited sources and records each verdict as soon as it is decided, so you can follow it live on the same page. A check that is stopped keeps its verdicts and publishes nothing. Its verdicts are supported, partially supported (with narrower wording), unsupported, contradicted or source unavailable. | Agents can only *stage* findings. Nothing they produce is published automatically. |
| **Today** | The start screen, built around what's new in what you know, what to learn next and how the encyclopedia is growing. A greeting sums up the week (verified facts added, findings kept out), above the ask bar (⌘K from anywhere goes to Ask) and chips to pick up recent conversations (the same question asked twice shows once). Decisions waiting for you and work in hand appear only when there are some. **Fact of the day**: one verified claim, word for word, with the figure it turns on shown large and the banner of its page. Once a day a small job (*Facts of the day*) has Claude pick the most memorable from a shortlist of high-confidence claims with a figure in them; until it has run, a rule picks. *Another fact* steps through the day's list; *Quiz me on it later* saves it for spaced review, asking for the figure. **Keep learning**: your learning plan's stages and its next step, pages learned and review questions due. **Fresh in your encyclopedia**: pages written in the last two days, as banner cards. Verified facts per day and per area for the last seven days, three gaps worth researching next (with *Research this*), and one line *behind the scenes* (research runs, live skills and the best one's test result, lessons from experience, runs booked for later). | You |
| **Ask** | Conversations, not single questions. Each answer comes **only from your reviewed claims**, cites them, and arrives in a few seconds. A follow-up ("and does it change clicks?") is resolved against the conversation: the answer says how it read the question (*Read as*) and suggests follow-ups. Retrieval uses the new question plus the previous one, and claims cited earlier stay available (the last 8, at most 16 claims in total). Newly cited claims appear as margin notes beside the passage that uses them. What an answer was missing can be researched from a box beside it; the box then follows that research and, once its claims are in, offers to ask again. Conversations are grouped by Today, Yesterday, This week and Earlier. They can be copied with citations or deleted. A gap the claims cannot answer offers *Research this*. Each turn is recorded as an `ask` job; when nothing matches, no session runs. | You |
| **Wiki** | **One encyclopedia** of everything you have researched (see *One encyclopedia* below), organised the way Wikipedia is. A page exists because its subject deserves one, never because of how many claims it has. Every page has a **type** (Overview, Concept, Method, Place, Organisation, Person, Product, Event, Controversy, plus types the organiser proposes, such as Winery, which extend them). The type sets the page's **fact box**, its usual sections and its learning blocks. A parent page summarises each subpage in a section headed *Main article: X*; an overview whose subpages hold no claims themselves is written from the key claims further down, and until it is written it lists its subpages. Besides shaping the branches that changed, each organise run looks at the top level as a whole (when it changed, or when the rules for it changed). The top level is the shelf of chapters, so it is kept to broad areas of knowledge of about equal breadth, which the organiser names and creates itself the way Wikipedia's main contents are (History, Life sciences, Food and drink, Technology…). Every narrower page is filed under one, directly or through a broader page (Product structured data under Search engine optimisation under Technology; Jura wine and Rioja under Wine). An area may start with one page. A top-level page named after one aspect of its subject is renamed (History of DNA sequencing becomes DNA sequencing when its pages cover the whole subject). A move that would nest the tree deeper than six levels (an area being the first), or put a page under its own branch, is refused. Merged or replaced pages become **redirects**, and your progress, review questions and skills move with them. The Wiki opens on the areas as a shelf, and search covers every page. Misconceptions and pitfalls sit beside the section they belong to. Fact box fields that no claim gives yet are marked *Not yet checked*, with *Research*. Before the rebuild, each subject has its own book, described next. Reviewed claims are organised into pages that read like a book: **chapters** in reading order, the pages in them, and one more level where a page has details of its own. The wiki opens with the chapters on a shelf, then the contents; picking a chapter shows its pages as cards that say what each is about. Subjects that are not covered yet stand in the chapter they belong to. Each page is a **lesson** Claude writes from that topic's claims: every fact cites a claim [n], and everything else is explanation, clearly separated. A lesson has learning goals, "the idea in one minute" (the mental model), an in-depth explanation, a worked example with numbered notes, common mistakes, check-yourself questions, a reference card and "what we don't know yet". Facts a lesson needs but lacks become open questions; *Research this* starts a job, and accepted findings rewrite the lesson. Topics in a family form a **learning path** (ordered by level and prerequisites), shown as one line that stays in view, fills as you read and takes colour as you learn. *Mark as learned* or rating a question schedules it for **spaced review** (3 days, 1 week, 1 month, 3 months, 6 months; a miss comes back tomorrow) in Wiki › Review. Pages in the top two levels that have pages under them get a banner by themselves. *Create a banner* has one drawn for any other page, so that topics you care about stand out. Every banner that exists is shown; a page without one has a large title. Banners come in a randomly picked style: 60 historical and modern movements, in time order from cave painting, Roman mosaic and Gothic stained glass to Bauhaus, psychedelic posters and 8-bit pixel art. For 45 graphic styles Claude draws the SVG itself; for 15 painterly ones (Rembrandt, Van Gogh, ebru marbling and others) Claude writes a prompt and FLUX.1 [schnell] paints it on this Mac (see *Painted banners* below). "About this banner" explains the style, what the motifs stand for and how banners are made, and for a painted banner shows the prompt. A pick avoids styles the topic or its neighbours already use. You can regenerate a banner, lock it, or restore an earlier one. *Style* opens a picker with all 60 styles as one timeline, oldest first, each shown as a small owl drawn in that style (the owl, symbol of wisdom, is the same subject everywhere, so only the style changes); point at one to read about it. The owls ship with the app in `src/intelligence/static/swatches/`; `python -m intelligence banner-swatches` draws any that are missing (`--redo key` draws one again). `python -m intelligence banner-gallery TOPIC DIR` draws one page in every style into a folder, to compare them, without touching the page's banners. **Select any sentence** (mouse, keyboard or touch) to get a popover. From it you can ask about the sentence, dig deeper (a research job), copy it with its citation, or say *something's wrong with it*. That marks the claim as wrong, doubtful, out of date or needing new research, and starts a re-check. Challenged citations show as dotted markers. When claims are accepted or revised, the affected lessons are marked stale and an organise job is queued (debounced 3 min; turn off with *Keep the wiki organised automatically*). | Agents propose topics. Your renames, assignments and removals are never overridden. No fact enters a lesson without a claim. |
| **Knowledge** | Accepting a finding publishes a versioned claim with its evidence links. Every claim opens on **How we know this**, a timeline that runs from the research run (with a replay link) to the source quote, the verifier's verdict and note, your decision and later versions. It also shows where the claim is used (lessons, skills, answers) and its earlier challenges. You can revise or withdraw a claim, and skills that depend on it are then flagged for impact review. | You |
| **Source labels** | Each source on a claim is labelled *supports*, *challenges* or *context*, always against that claim's own wording, never against a popular view the claim corrects. The researcher sets a first label; the verifier, which reads every source, sets the final one. A finding is published only if at least one source backs it. A one-off `relabel` job (queued by `migrate`/`up` the first time) re-read the claims published before the verifier did this and had no backing source. | The verifier |
| **Challenges and re-checks** | A flag (`claim_flag`) marks a claim as wrong, doubtful, outdated or *research again*, with an optional note and the quoted sentence. Each claim has at most one open flag. A `recheck` job (web search and fetch, up to $1.50) re-reads the claim's sources and looks for newer ones and for retractions. It returns *still supported*, *narrower*, *contradicted*, *outdated* or *source unavailable*, with a suggested wording, and the result arrives in your inbox. You then **keep** the claim (recorded as a no-change decision), **revise** it (the suggested wording is the default), **withdraw** it, or remove the mark. | The re-check proposes; you decide |
| **Engine room** | Agents grouped by role: researchers, verifiers (verifier, re-checker), organiser, writers (lesson writer, banner artist), answerer, skills and reflection. Each role shows its runs with a one-line result. Opening a run shows its story. While an agent works, a live stage at the top shows the agent, what it is doing now ("reading developers.google.com"), its output as it is written, and a Stop button. Below it: the queue, the learning loop for the week, and the parts (Knowledge, Skills, Memory, Wisdom, Graph, Status, Encyclopedia). Encyclopedia shows the pages by status and the rebuild's stages, lets you rename, edit and merge page types, and holds Ask's test sets. The search test is free; the answer test compares Whole and Focused on questions you have checked. | You can stop any run |
| **Skill Factory** | Skills are written three ways: by themselves from a wiki page, from a page's *Write a skill from this page*, or on request (*Write a new skill*). While nothing else waits or runs, the worker picks a page with a lesson, at least 6 current claims and no skill yet (pages you learned first, then the fullest), at most 4 a day (`INTELLIGENCE_AUTO_SKILLS_PER_DAY`). The writer grounds every step in the page's claims and records which ones; it can also answer *no skill* (loose facts are not a procedure, and the page remembers why) or reuse an existing skill, which then belongs to the page too. A page is looked at again once it has 5 more claims. A second agent writes test cases blind, without seeing the instructions. Workspace library cases are attached by capability tag. | The test |
| **Evaluation** | The candidate runs against a baseline (the version in use, or no skill) on every case. Literal checks plus a blind rubric grader score each output. The **publication gate** requires a completed evaluation of the exact content hash, with no critical failure and no critical regression. It cannot be overridden. **The test decides** (automatic skills, the default): a version that passes the gate and at least as many tests as what it would replace is used at once; anything else is set aside with its reason, and the version in use stays. There is no approval step; every decision is recorded with `decided_by = gate`. Turn *Write skills from wiki pages and let their tests decide* off on the Skills page to approve each version yourself, as before. | The gate |
| **Skill library** | Every wiki page shows *Skills for this page* at the top of its side column: the skills written from it, chosen for it, or relying on its claims, with those of the pages under it. Skills (Engine room › Skills) are searched by name, purpose, tags and pages. Your **star** and your use are the review: favourites come first, then skills ranked by runs in the last 90 days and results kept, down for results dropped and challenged claims. A live skill nobody has run is *new* for 14 days. One with no star and no run for 90 days is **dormant**: out of the ranking, still found by search. When a claim a skill relies on is revised or withdrawn, the skill is rewritten from the current claims and the rewrite goes through its test. After a withdrawal, a rewrite with nothing left or that fails retires the skill. Retired skills are never offered but keep their history, and *Restore it* brings one back. | Your stars and use |
| **Execution & Memory** | Only approved versions run outside evaluation. Each run pins its version, content hash, model and a snapshot of its claim dependencies. Corrections, rejections, low ratings and comments become workspace-scoped experience memories and suggest a reflection. | You give feedback |
| **Wisdom** | A reflection weighs the experience, attributes the cause and proposes an action, which may be *no change*. Acting on it creates a candidate (which still goes through the gate), adds regression cases, proposes a principle, or records a no-change decision. Principles are tested as an experiment (skill alone vs. skill + principle) and only their statements are shared across workspaces, never their evidence. | You |
| **Reviews** | One inbox for findings, candidates, finished evaluations, impact flags, reflections, principles, finished re-checks and failed jobs. | — |
| **Graph / Status** | The graph links claims, sources, skills, memories, decisions and principles, with search across all of them (and wiki topics). Status shows rate limits, the queue, workers, notional cost and domain watches. | — |

Every decision (created, adopted, rejected, deferred, no change, rolled back, withdrawn) is stored with a rationale
and the evidence available at the time. Rolling back moves the active-version pointer and never rewrites history.

## Open conversations, projects and reports

**Open conversations.** Ask's switch picks *From my encyclopedia* (the default above) or *Open conversation*. An open conversation talks the way a knowledgeable friend would, from Claude's own knowledge plus a web search when the question needs one (*Search the web* can be turned off per conversation). Every statement shows where it came from: [n] a checked claim, [wN] a web page, [oN] something you said earlier (a decision or preference, never treated as fact); anything unmarked is Claude's own knowledge and is shown as unchecked. A conversation keeps its mode. Open conversations need the Claude API key.

**Save this.** One click turns a conversation into a **project**: a summary and a written-up plan you can edit, your decisions, preferences and judgements as **notes** (Ask cites them later as [oN], in both modes), and the conversation's factual statements sent to a research run that checks them, so the true ones become claims. Saving again adds only what is new. Projects are listed under Ask and found by search. Deleting a project fades its notes.

**Dive deeper.** Claude proposes two to four questions the conversation leaves open, with why each matters. You pick or edit one, choose the research mode (auto, quick, research, evidence_review), and the run starts with a brief of the conversation, so the researchers know the background. The run shows in the conversation; when its report is ready, it appears there and in Today's decisions as *Read*.

The plan is in `plans/conversations.md`.

## One encyclopedia

Everything is filed in one place. Research never asks where it belongs: the organiser places what it finds on the
right pages, under the encyclopedia's areas (History, Life sciences, Food and drink…), which it makes and reshapes
itself. The areas are the only way the wiki is organised; Today counts the week's growth and picks its gaps by area.

Older versions kept separate subjects (workspaces). When the app starts (`up` or `migrate`), `subjects.unify` folds
them into one workspace, `main`, once: every claim, source, page, run, skill and setting moves over. A source kept in
two subjects is kept once; where two subjects used the same name for a skill, the later one gets the subject's id on
the end. Each subject's source policy is kept in the merged one ("For Wine & Sensory Analysis: …"), and a switch you
turned off in any subject (such as automatic publishing) stays off. The `workspace_id` columns stay, holding `main`.

## Notes to a run

While a research run waits or works, you can add a note on its page ("Also look at Illumina"). It reaches the Lead, or
the only agent, between two steps; helpers carry on. The agent says in one line what it will do about it, and the run
does not end while a note is on its way. A note written before the run starts goes in with the question. A run that
pauses or is tried again starts with all its notes. A note that arrives after the last step is marked as missed, and you
can start a follow-up with it.

Notes are rows in `run_note`. `runtime/claude_runtime.py` sends each one under its own id, and Claude Code repeats the
message when the model gets it (`--replay-user-messages`): that is the read receipt.

## Live output

Sessions run with partial messages on. `runtime/live.py` turns the stream into a small snapshot of the run:
the agent, what it is doing, the readable text so far (string values pulled from partial structured output), the
word count and the elapsed seconds. That snapshot is written to `research_job.live` at most every 0.7 s and
announced with `pg_notify('job_live')`. `/api/live/stream` is one SSE stream that sends the running jobs whenever
they change. The web app opens it once. When a job ends, `live` is cleared.

## API additions

| Endpoint | What it does |
|---|---|
| `POST /api/ask` `{question, workspace_id?, thread_id?}` | Asks, or continues a conversation |
| `GET /api/threads?ws=` · `GET /api/threads/{id}` · `DELETE /api/threads/{id}` | Conversations |
| `POST /api/ask` … `{talk: knowledge\|open, web?}` · `PATCH /api/threads/{id}` `{web?, mode?}` | Start an open conversation; turn web search on or off |
| `POST /api/threads/{id}/save` | Save a conversation as a project, notes and a fact check |
| `POST /api/threads/{id}/deeper/questions` `{hint?, effort?}` · `POST /api/threads/{id}/deeper` `{prompt, mode?}` · `POST /api/threads/{id}/seen` | Dive deeper: suggest questions, start the run, mark its report read |
| `GET /api/projects` · `GET/PATCH/DELETE /api/projects/{id}` · `POST /api/notes/{id}/fade` `{faded}` | Projects and your notes |
| `POST /api/claims/{id}/flags` `{kind, note?, quote?, topic_id?, recheck?}` · `GET /api/claims/{id}/flags` | Challenge a claim |
| `GET /api/flags?ws=&all=` · `POST /api/flags/{id}/resolve` `{action: keep\|revise\|withdraw\|dismiss, statement?, note?}` · `POST /api/flags/{id}/recheck` | Challenges and their outcome |
| `GET /api/claims/{id}/trail` | How we know a claim |
| `GET /api/jobs/{id}/story` | A job's agents, plans, notes and events as readable steps |
| `POST /api/jobs/{id}/notes` `{text}` | A note to a research run that is waiting or working. 409 once it has ended |
| `GET /api/workspaces/{ws}/open-questions` | Questions earlier runs left open |
| `GET /api/open-questions` · `GET /api/jobs?kind=&ws=` | The same, and all runs |
| `POST /api/research` `{prompt, mode?}` | Research a question, filed in the encyclopedia |
| `GET /api/agents?role=&ws=&limit=` · `GET /api/live` · `GET /api/live/stream` (SSE) | Agents, their runs, and what is running now |

Unknown `/api/...` paths return a JSON 404. Any other unknown path serves the app's not-found page with status 404.

## Rate limits and cost

Every `RateLimitEvent` from Claude Code is recorded (`rate_limit_snapshot`) and gates the work:

- Near a limit (`allowed_warning`), new multi-agent jobs are refused.
- At a limit, or if continuing would use **overage**, the running job is interrupted and *paused* until the
  limit resets. It then resumes automatically. A pause does not count as a failed attempt.
- While a limit is active, the worker claims no new jobs, and domain watches do not schedule any.

Costs shown in the UI are **notional**: what the API would have charged. The subscription covers them.
For scale: organising 7 claims, writing 3 articles and drawing 3 banners came to about $0.45 notional; rewriting the 3 topics as lessons cost $0.36.

Domain watches re-research a topic periodically. They are **disabled by default** because scheduled research
uses subscription usage. Turn them on under Status.

## CLI

```sh
python -m intelligence enqueue ecommerce-seo                   # the workspace's initial research prompt
python -m intelligence enqueue ecommerce-seo "question"        # auto; or --mode quick | research | evidence_review
python -m intelligence jobs | show <job> | cancel <job> | ratelimits | fixtures
```

## Layout

```
src/intelligence/
  runtime/      Claude Code adapter: isolation, hooks, events, RateLimitMonitor, cancellation,
                live (partial-message snapshots of a running session)
  jobs/         handlers per job kind: research, verification, skill_author, eval_author, evaluation,
                skill_apply, reflection, wiki (organise, article, banner), ask (conversations), recheck,
                converse (save a conversation, dive deeper), relabel (one-off: re-read source labels)
                (JobContext: sessions, cost, pause/retry policy)
  services/     governance rules: knowledge, skills (gate), memory, reflections, principles, inbox, graph,
                wiki, outline (chapters, reading order, which pages get a banner), lessons (learning paths, progress, spaced recall), banners (SVG sanitizer), banner_styles (the style catalogue), image_render (local FLUX for painted banners),
                flags (challenges and re-checks), notes (to a running research run), trail (claim trails, run stories, agents by role, what is running)
  db/           migrations (001 core, 002 learning, 003 wiki, 004 ask, 005 consent inbox, 006 lessons,
                007 conversations, claim flags and live output, 008 auto mode, 009 wiki chapters,
                010 and 011 banners on request, 012 notes to a run, … 016 open conversations, projects and notes)
                and repository functions
  seed/         workspaces.json and the synthetic evaluation library (fixtures.py)
  api.py        FastAPI app + SSE; worker.py job dispatcher + watch scheduler
web/            React + TypeScript UI (Vite), Prism design: five places in the top bar (tab bar on phones), Geist type,
                Light / Dark / System theme (top right), design tokens in src/style.css; see DESIGN.md.
                pages/Ask (conversations), conversation.tsx (open mode, Save this, Dive deeper), Project, Claim (trail), Story (run story and replay), Engine (Engine room);
                research/ (the prism stage: Start, Run, Agents, Check, FanList, Prism);
                live.tsx (one SSE stream, running pill, live stage); challenge.tsx (selection popover, flags)
```

## Tests

```sh
pytest                                   # unit, service, API tests (resets database intelligence_test only)
python phase0/run_phase0.py checks       # live runtime checks against the CLI (uses the subscription)
```

Troubleshooting: if `import fastapi` fails with an OpenTelemetry error, the pip and conda copies of
`opentelemetry-api` don't match. Fix it with `pip uninstall opentelemetry-api && conda install -c conda-forge
--force-reinstall opentelemetry-api opentelemetry-sdk`.
