# Intelligence: design notes

Why the interface looks and moves the way it does. Read this before you add a page or a component, so new work stays consistent.

## Brief

- **Subject:** a personal research and knowledge engine. Agents research questions, a separate verifier re-reads every source, and only claims you accept reach the wiki.
- **Audience:** one owner, who reads, learns from and challenges their own knowledge.
- **Job of the interface:** let the owner ask and keep asking, learn from the wiki, and see at any time what the agents are doing, what they did and how each fact was checked.

## Concept card

```
Idea:        Every sentence carries its evidence in the margin, and you can question any of it.
Metaphor:    margin notes in a well-kept research notebook
Signature:   select any sentence in the wiki, and a popover offers ask about it, dig deeper,
             copy with citation, or "something wrong with it?", which marks it and starts a re-check
Emotion:     calm, and nothing hidden
Motion verb: settle (things rise a few pixels and fade in, like a note laid on a page)
Screenshot:  an Ask conversation with answer passages on the left and their claims as margin notes
```

## Information architecture: five places

| Place | Route | What it is for |
|---|---|---|
| Today | `home` | What changed, what needs a decision, recent conversations |
| Ask | `ask` | Conversations with follow-ups. Each turn cites claims; new citations show as margin notes |
| Wiki | `wiki` | Lessons built only from accepted claims. Select text to ask, dig deeper or challenge it |
| Research | `studio` | Ask a question, then watch it split: the prism stage, with The run, Findings, Report and Details |
| Engine room | `engine` | Every agent by role, its runs, the live stage, the learning loop and the parts (Knowledge, Skills, Memory, Wisdom, Graph, Status) |

On phones, the top navigation becomes a five-icon tab bar at the bottom. Within list-and-detail pages, an open item replaces its list and shows a back link.

## Logo and top bar

- **Logo (`logo.tsx`):** light through the i. The letter takes the prism's place and colours leave along its stem. One shape, two states: **violet when nothing runs, the full spectrum while an agent works.** It fades between them in 500 ms and never loops, because runs last minutes and this is a reading tool. Colour means work is happening.
- **Drawing:** a 32 grid. The five bands have equal visible area. The fan must not pinch to a point, or the mark reads as a K. The tile is `#111114`, or `#2d2f3c` on dark, with no outline. At tab size a separate cut has three bands on whole pixels.
- **Browser tab (`useTab`):** the same two states, plus an orange dot while a decision waits (the same count as the badge on Today). During a check the title starts with "Checking 4 of 11". `favicon.svg`, `favicon-32.png` and `apple-touch-icon.png` are the still, violet version.
- **Top bar:** one marker for the current place, an underline on the bar's edge. Status is a quiet "Idle"; a problem gets a filled label in words (Worker off, Limited until, No connection). "Ask a new question" (⌘K) always starts a new conversation. Theme is one button with a menu.
- **Narrow:** the ask field becomes an icon at 1100 px, and the name goes at 900 px. Phones keep logo, name and status, because Ask is in the tab bar.

## The live rule

Live output appears **only while an agent runs**. When everything is idle:

- the top bar shows a quiet "Idle", and the logo is violet
- the running pill and the Engine room live stage render nothing, so they leave no empty space

While something runs:

- the logo and the tab icon are in full colour
- the pill shows the agent, how far a check is ("4 of 11") and its elapsed time
- the stage shows the agent, its current action ("reading developers.google.com"), its output as it is written (with a caret) and a Stop button

All of it comes from one SSE stream (`/api/live/stream`), consumed once in `LiveProvider`.

## Trust surfaces

- **Claim trail:** a numbered timeline that answers "How we know this". It covers the research run (with a replay link), the source quote, the verifier's verdict and note, your decision, later versions, and where the claim is used.
- **Flags:** a claim can be marked wrong, doubtful, out of date or needing new research. Each open flag gets a dotted citation marker in lessons and a "challenged" tag. A re-check agent returns a verdict, and you keep, revise or withdraw the claim.
- **What an answer is missing (Ask):** answers are never rewritten, so the box beside one says what happened since: not in your knowledge yet (dashed), being researched, waiting for review, or in your knowledge now (solid, with "Ask again"). Research on a close rewording counts too, and the box says so.
- **Prism stage (Research):** the question enters the prism as one beam and leaves as one line per agent (several agents), per page opened (one agent) or per finding (after the check). Lines are data, never decoration: each ends at its own row.
  - Colour: the lead is ink and helpers spread over the spectrum, `oklch(var(--ray-l) .15 hue)`. Pages use `--g-paper`, `--g-official` and `--g-web`. Grey (`--g-dead`) is a page not reached or a finding kept out.
  - Findings share one rainbow, red to violet (`rainbow`), in the order they are listed. They are grouped by agent, or by kind of source, so each has its own stretch; the key under the stage shows which. Kept-out findings are dark lines in it. A few findings are separate lines; from about 83 the lines close up into one sheet of light. The line you follow is then drawn on top in ink, and a bar marks the rows in sight, so the rainbow never fades. Text uses the same hue at `--ray-l`, which passes AA; lines go up to `--ray-max`.
  - Markers on findings: solid held as written, hollow held in narrower wording, grey was kept out.
  - The check is the second stage of a run, on the same page (Findings). A line is grey while it waits, takes its colour in the rainbow when the source is opened, and gets its marker with the verdict. The row being checked is marked, and the list and details follow it until you pick another. Rows keep their order while the check runs. A finished check can be replayed.
  - A source goes by its title. The abstract, HTML and PDF of one paper are one source.
  - There is no cap on agents. Rows go from tall to mid to one line each (26 px), then the stage grows. Past 32 pages or 18 findings the list scrolls and the lines become its map.
  - **A note is light you add yourself (`Notes.tsx`).** While a run waits or works, a stub of a second, thinner beam stands at the left edge above "Add a note". One value, `reach`, moves it: out a little when you go near, longer with every word, almost there when sent, into the glass when the agent has read it. The prism then lights up once. The beam you write is the beam that goes in, and it stays in the replay.
  - The words stand under the beam without a box: when the note was read, the note, and what the agent said it would do. On the Lead's line a diamond marks the moment: hollow on its way, filled once read. With one agent, what it is doing moves beside the note, under the prism. A note that came too late offers a follow-up, and a half-written one keeps you on the run when it ends.
  - Headings are sized to the room above the prism (`Headline`). At 1000 px and below the stage becomes a band with cards under it.
  - Motion: lines draw once (700 ms). Light travels along a line only while that agent works or during a replay. A finished run is still.
- **Filing (Research):** the question comes before the subject. The start page belongs to no subject: "Claude decides" is the default beside the depth, and runs and open questions of all subjects are listed with their dot. The run's bar says where it is filed, and the same control moves it or renames the subject. If Claude can't tell, the page asks; it never falls back to an existing subject.
- **The wiki is a book (Wiki):** the subject's name, a shelf of chapters, then the contents. At most three levels: chapter, page, detail.
  - The shelf is the signature: one book is open, the others show a spine and a strip of their banner. Pointing or focus opens a book, and books only slide. A click picks it: only that chapter's pages show under the shelf, as cards, until "Show all chapters", also after coming back from a page. It needs two real chapters and stops at 16. Phones show each chapter's banner above its name instead, with the pages folded away.
  - Pages in the top two levels with pages under them get a banner by themselves (`services/outline.py`). Any other page offers "Create a banner", so the owner can make a topic stand out. A banner that exists is always shown: on the page, on its card and as a thumbnail in the lists. A page without one has a large title and its chapter's picture in the trail.
  - Cards (one chapter) say what a page is about; the list (all chapters) stays titles only, to scan. A card with pages of its own is wide, with its picture at the side; other cards have their picture on top. Cards widen to fill their row (`widths` in `Cards.tsx`), so there are no holes and no reordering.
  - Colour means learned: dots, the chapter line and the edge of a spine fill in the chapter's hue, in spectrum order. The one exception is a chapter without a banner, whose book has a pale tint of that hue.
  - A gap stands in the chapter it belongs to, with a dashed dot. More than two pages without a chapter share one list, "More pages".
- **Learning path (Wiki):** one 44 px line, sticky under the top bar, whatever the number of topics. Each topic is a segment in path order. Grey is not learned; a learned topic takes its own hue, so a finished path is a full spectrum. The current segment is longer and fills as you read (a CSS scroll timeline; browsers without it show it full). Pointing at a segment names it. "Learning path 9 of 20" opens the list, which carries the same links for the keyboard, screen readers and touch, so the line itself is `aria-hidden`.
- **Above a lesson (Wiki):** one line, no box. It leads with what is particular to this lesson, the fact check, and its corrections open as Was and Now. "How to read this" opens on request. No standing legends: a page does not explain its own marks every time.
- **Run story (Engine room):** the events of any job, shown as readable steps (searched, read, asked, noted, result). "Replay the run" plays them back at 320 ms per step, or instantly under reduced motion.

## The skill page: one question

A proposed version opens as a question ("Replace version 1 with version 2?"), in this order:

1. **The reason**, in two plain sentences.
2. **What changes.** The same report in both layouts, with a line from each part to its new place. Before the test,
   version 1's real report is arranged by version 2's own template and the page says so. After it, both are real
   reports from one test. "The instructions" lists every changed rule as Was and Now; rules that can change a result
   come first and carry that label. If the layout did not change, the page opens on Was and Now.
3. **The test.** One main button. Two rows of squares, one per test, with the tests that have to pass first. A missed
   test is an outlined square with a cross, so it never depends on colour. Below it: what only one version passes.
4. **Your choice.** Approve unlocks when the server's gate passes. Every choice asks for a reason and suggests one.
   With automatic skills on (the default) there is no choice to make: this column becomes **The test decides**, which states
   the rule (every must-pass test, and at least as many tests as what it would replace) and that the reason is kept.

While the test runs, the box in the top bar shows the same squares, the test it is on and its step (version 2 answers,
version 1 answers, a grader compares), with the time left. For every other agent the box shows its count and what it
writes, and nothing at all while it has not written yet.

With nothing to decide, running the skill comes first. Everything else is behind Details. The view is picked once, when
the page loads, so a new proposal never replaces the page while you type. Below 1100 px the lines give way to a
Version 1 / Version 2 switch. The page is still at rest: the lines draw once and answer to hover and focus.

## The skill library: stars instead of approval

- **Found where you read.** *Skills for this page* leads a lesson's side column, above "On this page", in a card with an
  accent outline. It lists the page's own skills first, then those of the pages under it ("From …"). With none, it says
  whether one is being written, why Claude wrote none, or when one will come, and offers *Write a skill from this page*.
- **The star is the review.** A star sits beside every skill (lists, lesson cards, the skill's title). It is outlined when
  off, filled violet when on, and answers at once. Favourites lead the list. Use ranks the rest; unused skills fade
  (dormant, retired and failed cards lose their panel and shadow) but are never hidden from search.
- **Groups, not filters:** Your favourites, then everything else ranked; in their test; then dormant, didn't pass and
  retired, folded. A search shows one ranked list. The subject switch sits beside the search: this subject or all.

## Palette (light / dark)

| Role | Light | Dark |
|---|---|---|
| Ground | `#f6f6f8` | `#0c0d11` |
| Panel | `#ffffff` | `#15161c` |
| Ink | `#111114` | `#ecedf2` |
| Muted | `#5c5e6b` | `#9a9dab` |
| Line | `#e3e3ea` | `#2a2c36` |
| Accent (violet) | `#5644e6`, with text `#4535d0` | `#a29aff`, with text `#b9b3ff` |

- **Status colours:** good `#16794a`, warn `#a86411`, bad `#c0392b`.
- **Subject colours:** six of them (`--ws-0` to `--ws-5`). Each subject keeps its colour as a dot everywhere.
- **Theme:** Light, Dark or System, from a menu in the top bar. All colours come from variables on `<html>`.

## Type

- **Geist** for everything; Geist Mono only for code and ids. No serif faces anywhere.
- **Page titles:** 28 to 40 px, tracking −0.02em.
- **Claim and turn titles:** 20 to 24 px.
- **Body:** 16 to 17 px at 1.55 leading. Margin notes and meta text: 12.5 to 14 px.
- Durations and counts use tabular numerals.

## Shape and space

- **Radius:** 16 px for panels and cards, 999 px for pills and chips. Inner tiles use 12 px.
- **Spacing:** a 4 px base. Panels pad 18 to 24 px.
- **Ask column:** answer passages flow at normal paragraph spacing beside a 300 px margin (`--margin-w`).
  - **Sidenotes:** `useSidenotes` sets each note level with its passage and only pushes it down when the note above is in the way, as in a printed book.
  - **Citation numbers:** they follow first use in the answer.
  - **Narrow screens:** below 900 px, notes follow their passage in the flow.

## Motion

- **One ease:** `--ease: cubic-bezier(.2,.7,.2,1)`.
- **Settle:** 220 to 400 ms, rising 4 to 8 px and fading in. It is used on new turns, margin notes, popovers and the run detail.
- **Primary targets:** they answer by moving, not only changing colour. Run rows grow an accent bar, tiles lift by 2 px, and the back link nudges left.
- **Buttons:**
  - **Secondary:** fill violet-soft with violet text and lift 1 px.
  - **Primary:** darken and gain a violet glow.
  - **Pressed:** buttons press in at 98% scale.
  - **Link buttons:** draw their underline from the left.
- **Between places:** moving between the five places uses a View Transition. The top bar holds still, the old page fades out in 160 ms, and the new one settles in over 340 ms. Moving within a place (opening a claim, say) updates in place.
- **Live text:** written on with a blinking caret.
- **At rest:** the page is still when nothing runs. That is deliberate: this is a reading tool. The only motion at rest is the live dot and caret, and those appear only while an agent works.
- **Reduced motion:** turns off settle, caret blink and replay animation. All content stays visible.

## Accessibility

- A skip link comes first, and content sits in `<main id="main">`.
- Each page has one `<h1>`. The prism is `aria-hidden`; the list beside it carries the same facts.
- Focus shows as a 2 px accent outline everywhere.
- The selection popover also opens from the keyboard (keyup) and on touch (touchend), and it is clamped to the viewport.
- Each page sets its own title (lesson, claim, research job, conversation).
