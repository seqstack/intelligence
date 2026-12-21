# Plan: the wiki as one encyclopedia

Status (2026-12-12): steps 1–7 built and tested; the rebuild has not been run yet. Step 8 was built on 2026-12-11.

## What changes for you

- **One encyclopedia.** All subjects share one wiki. A fact learned while researching Jura can appear on the
  "Vin jaune" page that your wine tasting research also reads. A broad page such as "Wine" can sit above "Jura wine"
  and "Wine tasting".
- **Subjects become entry points**, not walls. Each subject keeps its front page, reading path and research
  history, but opens into the shared encyclopedia.
- **Pages exist because the subject deserves one.** No page is created, split or merged because of how many claims
  it has. A study, an article or a dataset is evidence on the page of the subject it informs, not a page of its own,
  unless it is a landmark people look up by name (the Human Genome Project, AMP v. Myriad).
- **Pages are written like Wikipedia articles.** Each has a lead, a fact box where the type has one, sections, and
  short summaries of its subpages that link on with "Main article: …". "See also" links connect pages in other
  branches.
- **Each page has a type** (winery, wine region, concept, method, sequencer, court case, …). The type gives it a
  standard outline and fact box. It also decides which learning blocks fit: a tasting exercise for a wine style,
  a worked example for a method, open questions for science.
- **The existing wikis are rebuilt** this way. Old page addresses redirect to their new homes, and your progress,
  recall questions and skill links follow them.

## How Wikipedia organises knowledge, and the rule each gives us

| Wikipedia practice | Rule for our organiser |
|---|---|
| Notability: a subject gets an article when people would look it up on its own | A page exists for a subject a reader would look up by name. Facts about it that nobody would look up separately are a section, not a page. |
| Summary style: a parent article keeps a short section on each subtopic, linked with "Main article: X" | When a section grows into a subject of its own, it becomes a page. The parent keeps a summary of it and links on. |
| An article has one home, but many categories and "See also" links | A page has one place in the tree (where it is read), plus categories and see-also links (where else it is found). AXELIOS 1 is one page, listed under both "DNA sequencers" and "Roche". |
| Broad-concept and overview articles ("Wine", "Outline of wine") | When several pages share a broader subject that has no page, the organiser creates the broad page above them, even across subjects. |
| WikiProject conventions: articles of one type share an outline and an infobox | Page types give the outline, the fact box and the learning blocks (see below). |
| Redirects and merges | A merged or renamed page leaves a redirect. Nothing silently disappears. |
| Article size prompts a look at splitting, but the split follows subject lines | Length only prompts the organiser to look: "is a section here a subject on its own?" It is never a reason by itself. |
| The lead summarises the whole article | The lede becomes a real lead: what the subject is and why it matters, in 2–4 sentences. |

## Page types (mixed approach)

**Built-in types**, each with a default outline, fact box fields and learning blocks:

| Type | For | Fact box | Sections (default) |
|---|---|---|---|
| Overview | broad subjects ("Wine", "DNA sequencing") | none | one summary section per subpage |
| Concept | ideas, phenomena, theories | none | Overview, How it works, Evidence, Debates |
| Method | procedures, techniques, practices | Purpose, Inputs, Outputs | Purpose, How to do it, Choices and trade-offs |
| Place | regions, sites | Location, Area, Climate, Known for | Geography, History, Economy, Notable … |
| Organisation | companies, estates, labs, agencies | Founded, Based in, People, Size, Status | History, What it does, Products, Reception |
| Person | people | Born, Known for, Affiliations | Life, Work, Legacy |
| Product | instruments, devices, products | Maker, Launched, Key specs, Price | Design, Performance, Adoption |
| Event | cases, mergers, breaches, rulings | Date, Parties, Outcome | Background, What happened, Outcome, Significance |
| Controversy | open disputes | Positions | The question, Positions and evidence, Where it stands |

**Types the organiser adds.** When a built-in type fits only loosely, the organiser proposes a type that extends one.
For example: Wine region (a kind of Place), Winery (a kind of Organisation), Grape variety, Wine style,
Sequencing platform (a kind of Product). A proposed type has a name, what it is for, its fact box fields and its
sections. It is saved once, and every later page of that kind uses it, so all wineries look alike. A new type is
always an extension of a built-in one, so it inherits sensible learning blocks.

**You can see and adjust types.** The wiki gets a small "Page types" view listing each type, its pages and its
outline. You can rename a type, merge two types or edit its fields; the organiser never overrides your edits. In
line with the no-approval rule, new types are used straight away. You correct them afterwards if you want to.

Example fact boxes:

```
Domaine Tissot (Winery)                  AXELIOS 1 (Sequencing platform)
Location     Montigny-lès-Arsures        Maker        Roche
Owner        Stéphane Tissot             Launched     …
Vineyards    32–50 ha (sources vary)     Read length  …
Farming      organic, biodynamic         Accuracy     …
Appellations Arbois, Château-Chalon, …   Price        … per genome
Key wines    …
```

Every value cites its claim. When sources disagree, the box shows the range and cites each source, so there is no
need for a "mistake" entry. A field with no claim is left empty and becomes a "Not yet checked" item.

## The organiser: seed, place, shape

Today one prompt sees every claim of a subject and rebuilds all assignments. That doesn't scale: genomics alone
has 369 claims, and the whole encyclopedia has 751. It also produces the fragmentation we saw. It becomes three
steps, each with a narrow job.

**1. Seed: a new research question.** When a question opens a subject the encyclopedia doesn't cover yet, the
organiser drafts its page from the question. It picks the type and the outline, for example "Jura wine": Geography
and geology, Climate, Grapes, Wine styles, Appellations, History, Producers. The question shapes the first page;
later research extends it.

**2. Place: new claims.** Claims arrive in batches. For each claim the organiser sees the candidate pages: pages
whose titles and outlines match, found by search across the whole encyclopedia, not one subject. It then
chooses one of:

- **A section on an existing page.** This is the usual case.
- **A fact box field.**
- **A second page that summarises this subject.** Some claims also go into the parent's summary section.
- **"Needs a page",** with the subject named and a reason. A claim is never forced onto a page that doesn't fit.

**3. Shape: when pages change.** For each page that gained claims, and its neighbours, the organiser looks at
the page's outline and section contents and asks the Wikipedia questions:

- **Spin out:** is a section now a subject a reader would look up on its own? Then it becomes a page, with a
  summary and "Main article" link left behind.
- **Split:** does the page cover two different subjects?
- **Merge:** is the page not a subject on its own, so it belongs as a section of another page (merge, with a
  redirect)?
- **Broader page:** do several pages lack a broader page that should sit above them? This works across subjects,
  e.g. "Wine".
- **Duplicates:** do two pages cover the same thing (the four PacBio pages)?
- **Naming:** is a page named after a source rather than a subject?

Naming rules: a page is named the way Wikipedia would title it ("Vin jaune", "Domaine Tissot",
"Opened wine preservation"), never after a study, an article or a run.

Owner choices stay binding, as now: owner-edited titles, assignments and removals.

## Articles

The article writer gets the page's type and outline. For a parent page it also gets the subpages' leads and key
claims. It writes:

- **Lead:** 2–4 sentences on what the subject is and why it matters.
- **Fact box:** the type's fields, each value citing its claim.
- **Sections:** following the outline, with "Main article: …" summaries for subpages.
- **Links:** inline links to other pages, written as `[[slug]]` and checked so they always resolve, plus a
  "See also" list.
- **Learning blocks** for its type (below).

The rule that facts come only from claims, and the independent fact check, stay as they are.

## Learning blocks by type

| Block | Today | Proposed |
|---|---|---|
| The idea in one minute | every page | concept, method, overview, controversy |
| Example | "Worked example" on every page, often contrived (Tissot: "checking a wine-shop listing") | Fits the type, or is left out: **Worked example** (method), **Case in point** (concept, event), **Try it**, a hands-on exercise such as tasting vin jaune next to a fino and noting the differences (wine style, grape, sensory), **Compare**, a table against similar pages (winery, product, region) |
| Common mistakes, with a "fix" | a list at the end; often about checking sources, not the subject | **Misconceptions:** "Often thought…" / "In fact…", with a citation and one line on why it's easy to get wrong. Shown as a callout beside the section it corrects, and listed in the page contents. For methods: **Pitfall** / "Do this instead". Only things a reader of the subject might believe; never advice on checking sources. |
| What we don't know yet | every page; mixes the field's unknowns with our own research gaps | Split in two. **Open questions** are things the field hasn't settled (concept, method, controversy, science pages). **Not yet checked** covers what we haven't verified ("Which body certifies Tissot's biodynamics?"): a small note by the fact box with a "Research this" button. Most winery and product pages will have only the second. |
| Check yourself, reference card, sources disagree, learning path | every page | Kept. The reference card is dropped where the fact box already does that job (winery, place, person). |

## Subjects as entry points

- **Subject home:** each subject's home shows its main page or pages, a reading path through the pages relevant to
  it, and its research.
- **Page links:** pages are reached from any subject. The address keeps the subject only as context, so you return
  to where you were.
- **Starting a run:** research still starts from a subject.
- **Matching and search across subjects:** the repeat/update matcher and the researcher's knowledge search look
  across all subjects. A finding in wine tasting can then confirm or update a claim learned in Jura instead of
  duplicating it.
- **Encyclopedia-wide wiki:** search and the contents list cover the whole encyclopedia, with a filter for the
  current subject.

## Data model (outline)

- **`topic`:** becomes encyclopedia-wide, with slugs unique across the encyclopedia. It gains:
  - `type_key`
  - `outline` (section headings in order, each optionally pointing to a subpage)
  - `status` (draft, live or redirect)
  - `redirect_to`
- **`claim_topic`:** gains `section`, saying which section or fact box field the claim informs.
- **New `page_type`:** key, name, extends, purpose, fact box fields, sections, learning blocks, built-in or
  proposed, and owner-edited.
- **New `topic_category` and `topic_link`:** categories and see-also links.
- **New `subject_page`:** the pages that belong to a subject's front page and reading path.
- **Unchanged:** claims keep their subject (where they were researched), which keeps provenance and run history
  intact.
- **Lesson JSON:** gains `infobox`, `misconceptions` (each tied to a section), `not_yet_checked` and a typed
  `example`. Old lessons still render until they are rewritten.

## Companion fixes (these cause the bad pages, so they belong in this plan)

1. **Claims written as facts about the subject.** The researcher states each claim about the subject, with the
   source in the evidence rather than in the sentence. Today 13 claims start "Goode reports that in Coates's
   study…", which is why the organiser made a page for the study. Process notes ("results could not be obtained")
   become limitations or "Not yet checked" items, never claims, and the publish step rejects them.
2. **The checker reads PDFs.** A local tool downloads a cited PDF, extracts its text and goes to the cited page.
   Official documents (the appellation rules, CIVJ guides) then stop knocking out whole subjects. In 10 of the 16
   rejected Jura findings, the checker's note says a cited PDF couldn't be read.
3. **"Couldn't read the source" means try again later, not rejected.** Such findings are deferred and rechecked
   later.
4. **Gaps become stable.** A gap stays until a claim fills it, isn't capped at five, and has "Research this".

## Ask

Based on the research in `reports/Knowledge base question answering patterns.md`.

**It moves to the Claude API.** Ask and the wiki writing jobs call the Claude API directly instead of the Agent SDK.
That gives:
- streamed answers without starting a Claude Code process;
- documented prompt caching;
- the Batch API for bulk work.

API usage is billed separately from the subscription, under a monthly spend limit set in the Console. Research
runs stay on the Agent SDK, because they need its web tools. The model is chosen by evaluation (below), starting
with Opus 5.5 at low effort.

### What Ask is actually used for

Of the 19 questions asked so far, 11 came back "partly" or "not answered", and most were not plain fact lookups.
Ask is a conversation about your knowledge and your research, with six kinds of question:

| Kind | Example from the logs | What a good answer needs |
|---|---|---|
| Fact | "Did the critics claim shotgun sequencing cannot work for large genomes?" | Cited claims |
| Overview | "What do we know about PacBio and Oxford Nanopore…?" | Page leads and fact boxes, with links to the pages |
| Coverage | "Have we done a deep dive into what happens after a bottle is opened?" | Research history: runs, what they found, unconfirmed findings, gaps, "Not yet checked" |
| Planning | "Let's do a deep dive into DNA sequencing. What do you suggest?" | Coverage plus judgement, ending in a ready-to-start research draft |
| Challenge | "But he was the developer of the whole-genome shotgun method." | Check the claims; if they don't settle it, offer a recheck or research and record the challenge |
| Follow-up | "And does it change clicks?" | The previous turn and its cited claims |

Facts still come only from claims, with citations. Suggestions and judgements are allowed, but are marked as
Claude's view, never presented as knowledge.

### Tools, run by our own loop on the Messages API

Ask runs as a short tool loop on the Claude Messages API. The app runs the loop and the tools; every tool reads the
local database. Anthropic's Managed Agents could host the loop instead. Because every tool is local and the loop is
at most a few turns, our own loop is simpler and faster.

- **Knowledge:** `search`, `read_page`, `fact`. In Whole mode the knowledge is already in the cached prompt, and
  these tools matter once Focused takes over.
- **Research history:** `research_history(topic)` returns:
  - matching runs, with dates and what they published;
  - what was rejected and why;
  - open gaps and "Not yet checked" items.
- **Actions, always confirmed with one click in the UI:**
  - `draft_research` (a research question with scope, ready to start);
  - `challenge_claim` (records a challenge on a claim and offers a recheck).
  
  Ask never starts research or changes knowledge by itself.

### One entry point, three ways to answer

Ask always takes a question (plus an optional subject filter and the conversation so far). It returns cited
sentences, an answerability verdict (answered, partly answered, not answered) and what is missing. How it
gathers the knowledge depends on the size of the encyclopedia and on what the question needs:

1. **Whole.** The prompt holds the entire encyclopedia: every page with its type, fact box, sections and claims,
   each claim with its ID and subject. It is cached, and the question goes last.
   - **Cost:** measured on 2026-12-11, the whole encyclopedia is about 150k tokens: 751 claims with their
     limitations, 202 pages and the research log. On Opus 5.5 a question that hits the cache costs about 4–5¢;
     the first question after a five-minute gap pays the cache write, about 75¢. Sonnet 5.5 costs about half.
   - **Scope:** nothing can be missed by search, and cross-subject questions just work.
   - **Subject filter:** a subject filter sends only that subject's pages, plus the overview pages above them.
2. **Focused.** Search picks the relevant pages and sections, and the prompt holds those, typically 5–15k tokens:
   - whole sections, not single claims, so context stays intact;
   - each page's lead and fact box;
   - the overview pages above them.
   
   Search combines three ranked lists, merged by rank fusion:
   - full-text search;
   - trigram similarity;
   - meaning-based search over embeddings of "page title — section: claim" and of page leads.
3. **Explore.** Claude gets three tools and at most three turns, used when Focused answers "partly" or "not
   answered", or the question needs several hops:
   - `search` (a few short queries at once);
   - `read_page`;
   - `fact` (a fact box field with its cited claim).

**Broad questions scale through the structure.** "What do I know about wine?" is answered from the leads and
summaries of the overview pages, and goes deeper only where the question does. The organiser keeps those
summaries current, so Ask never has to summarise thousands of claims at question time.

### Strategy for growth: measure, then switch

The point where Whole stops being the right default can't be guessed reliably. Published studies put the
quality drop somewhere past 32–64k tokens of context, depending on the model. So the switch is measured:

- **Shadow search from day one.** While Whole is the default, every question also runs the Focused search in the
  background. That costs no model call, only SQL and one embedding. The claims the Whole answer actually cited
  serve as free labels, so search recall is measured continuously on real questions ("did search find the claims
  the full answer needed?").
- **A size check after every rebuild of the cache.** When the encyclopedia passes a token budget (initially 60k,
  adjusted by evaluation), or the evaluation shows Whole getting worse, Focused becomes the default.
- **The switch condition.** Focused replaces Whole when two things hold:
  - shadow search finds at least 95% of the claims Whole cited;
  - Focused scores within noise of Whole on the test set.
  
  Until then Whole stays, even above the budget, unless cost says otherwise.
- **Explore is always the escalation path.** It is also the main path for multi-hop questions once the
  encyclopedia is large.
- **At tens of thousands of claims:**
  - an approximate vector index (HNSW) once exact search slows, around 50k claims;
  - a reranker if the evaluation shows precision loss;
  - link-based expansion (personalised PageRank over page links) for cross-subject questions;
  - category-level summaries for "compare all X" questions.
  
  Each is added only when the evaluation shows the need.
- **Never built:** LLM-extracted knowledge graphs, RAPTOR trees, agent teams. The research found they don't beat
  this design for fact questions, and the encyclopedia's own structure already gives what they approximate.

### Citations and gaps

- **Two citation methods, compared on the test set:**
  - (a) Anthropic's native Citations, with each claim sent as its own block, so citations point to exact claims
    and quoted spans;
  - (b) claim numbers in a structured answer, checked in code.
- **Answerability comes separately with (a).** Native Citations can't be combined with structured output. With
  (a), the verdict and "what is missing" come from a short follow-up call.
- **An offline fact check** samples answers and verifies that each cited claim supports its sentence.
- **"What is missing"** names the missing aspect and proposes a research question, and links to "Not yet checked"
  items where they exist.

### Follow-ups and subjects

- **Follow-ups:** a follow-up is rewritten into a standalone question for search. The answer step still sees the
  previous turn and the claims it cited.
- **Same term in several subjects:** claims carry their subject. When a question matches several subjects and
  doesn't pick one, the answer gives a short part per subject under a heading. It asks a clarifying question
  only when the readings would lead to different follow-up work.

### Embeddings

The provider is chosen by the evaluation:
- **Local:** Qwen3-Embedding-0.6B (free and private).
- **API:** OpenAI or Voyage. Anthropic has no embedding model.

Vectors are stored as `halfvec`. Search is exact until about 50k claims. A claim is re-embedded when it
changes, or when its page or section is renamed.

### Evaluation

- **Retrieval set:** 300–600 questions generated from the claims and pages, with their gold claim IDs known.
  It compares search variants at no model cost.
- **Answer set:** 100–150 hand-checked questions covering every question type:
  - fact lookup;
  - broad;
  - cross-subject;
  - unanswerable;
  - partly answerable (made by hiding one gold claim);
  - follow-ups.
- **Designs compared:** today's Ask, Whole, Focused, and Focused + Explore. Each design is run on the same items
  and compared pairwise (McNemar's test). With about 100 items, differences under ~9 points count as ties, and
  the decision then goes on cost and speed.
- **Real usage:** questions and their outcomes are logged, including follow-ups, flags and "Research this"
  clicks. Questions that went wrong join the test set.

## The rebuild

1. **Snapshot** the database (`pg_dump`) so it can be restored.
2. **Build the new encyclopedia as drafts beside the old wikis.** Nothing you're reading changes until the
   switch.
   1. Seed from the 11 original research questions.
   2. Place all 751 claims in batches.
   3. Run shape passes until they stop proposing changes, with at most three rounds.
3. **Write articles** for the new pages, keeping each article's fact check. Pages that map to an old page keep
   its banner; new pages get one under the existing banner rule.
4. **Switch.**
   - New pages go live.
   - Old pages become redirects to the page that took most of their claims.
   - Progress (3), recall items (14) and skill links (4) move with them.
   - Old article versions stay readable from the redirect's history.
5. **Timing.** Organising runs as ordinary jobs. Articles and their fact checks (roughly 80–120 pages) go through
   the Claude API's Batch API at half price, outside the subscription's limits. Expect it to take hours, not
   minutes.

## Order of work

Ask, part 1 doesn't depend on the encyclopedia, so it can be built first or alongside the rest. It works with
today's topics and gets better as the rebuild lands.

1. **Companion fixes 1–3:** claim writing, PDF reading, retry instead of reject. They are small, independent, and
   improve every later run.
2. **Data model:** page types with the built-in set, the encyclopedia-wide pages, redirects.
3. **The organiser's seed, place and shape steps,** with tests built from today's actual problems:
   - the Coates claims end up on a subject page;
   - AXELIOS becomes one page;
   - Jura and wine tasting get a "Wine" page above them;
   - a winery gets the Winery type.
4. **Article writer and learning blocks;** the UI for the fact box, "Main article" summaries, see-also,
   misconception callouts and "Not yet checked".
5. **Subjects as entry points** in the UI; matching and search across subjects.
6. **Ask, part 1:**
   - the Claude API client and spend tracking;
   - Whole mode with caching;
   - the answerability and "what is missing" output;
   - the test sets;
   - shadow search with embeddings.
7. **The rebuild,** with articles through the Batch API.
8. **Ask, part 2:**
   - Focused and Explore modes;
   - the citation comparison;
   - the switch rule.
   
   Built now, and made the default when the measurements say so.

   **Status (2026-12-11):** built, and the default. The owner chose search-first at the measured 150k tokens.
   - `INTELLIGENCE_ASK_MODE`: `auto` uses Whole below about 50k tokens (`INTELLIGENCE_ASK_WHOLE_MAX_TOKENS`) and
     Focused above; `whole` and `focused` force a mode.
   - Search runs on local embeddings (Qwen3-Embedding-0.6B) in table `search_unit`, refreshed by text hash before
     each Focused question and at startup; `python -m intelligence index [--search Q]` also refreshes it.
   - Measured size: the cached map plus research log is about 21.6k tokens; each question's context is about
     10.5k. That comes to about 19¢ for the first question after a gap and about 8¢ for one inside the cache window
     (Whole: 75¢ / 4–5¢).
   - Each answer records how many cited claims came from the first context and how many from Explore (output
     `shadow`). That stands in for the citation comparison until the test sets exist.
   - Not built yet: the `fact` tool (fact boxes don't exist yet), sections, and lead/fact box in the context.

**Status of steps 1–7 (2026-12-12):** built, with tests in `tests/test_encyclopedia.py`. The full suite passes.
- Companion fixes: `services/claim_text.py` (process notes refused, source-framed claims restated by the verifier),
  `services/pdfs.py` and the `read_pdf` tool for verifiers and re-checks. A source that can't be read is set aside
  and checked again a day later, up to 3 times (`finding.source_retries`). Coverage gaps stay put unless covered.
- Data model: migration `015_encyclopedia.sql`; `services/encyclopedia.py`.
- Organiser: `jobs/organiser.py`. Research started from a page's "Not yet checked" is offered that page first.
- Articles: `services/articles.py`, lesson v2. UI: fact box, "Main article" hatnotes, callouts beside their section,
  See also, Categories, Not yet checked, redirects, a *This subject / Whole encyclopedia* switch, type in Edit.
- Engine room › Encyclopedia: rebuild status and start, Page types (edit, merge), Ask tests.
- Ask: live pages only; leads and fact boxes are in the context; `fact` tool. The test sets are in `jobs/ask_eval.py`.
- Rebuild: `jobs/rebuild.py`. Articles go through the Batch API only when the estimate fits within 90% of the
  month's remaining API budget; otherwise they go through the subscription. Ordinary article rewrites after the
  rebuild also stay on the subscription for now.

Tests are written with each step. The existing test suite must stay green.

## Decided (2026-12-11)

1. **Existing claims:** leave them as they are. They are not reworded during the rebuild. Claims improve over
   time through matching and rechecks.
2. **Ask:** answers from the whole encyclopedia by default, with a subject filter.
3. **Reading path:** a subject's reading path follows the outline of its main page, with prerequisites shown as
   "Read first" links.
4. **API use:** Ask and the wiki writing jobs may use the Claude (or another provider's) API instead of the
   subscription. Research stays on the Agent SDK.
5. **Growth:** Ask must keep working as the wiki grows. Whole mode now; search-first once measurements show it
   holds up; tools as the escalation path.
