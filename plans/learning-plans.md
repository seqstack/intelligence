# Plan: project pages and learning plans

Status (2026-12-13): agreed with the owner; layout A ("Workbench") of the mockups:
https://claude.ai/artifact/NeR5n1iUiixiw1MhC5ywhm

## What changes for you

- **A project page you can work from.** At the top: where you are, in one line, and the next thing to do. Then three
  cards (progress, up next, what it added to your encyclopedia), the plan, resources and how you'll study. Notes,
  research and the conversation sit in a side column. How the conversation started is folded away at the bottom.
- **Learning plans.** When a conversation sets up learning something, Save this keeps it as a learning plan: stages
  with a state (done, now, later, optional) and links to the encyclopedia pages each one covers.
- **Pages are built as you go, one stage ahead.** The plan doesn't need all its knowledge at the start. When a stage
  becomes the current one, research starts for that stage (if it has none yet) and for the next one, so its pages
  are ready when you get there. Each stage shows its pages: built when you get close, being built, or ready.
  Research builds on what the encyclopedia already holds, as all research does.
- **Each stage has its own lesson, on the project page.** The main button opens the current stage's lesson. A lesson
  is a conversation of its own: it knows the plan in brief, what earlier stages taught, your notes, this stage's pages
  and its own questions. It doesn't know the planning conversation, which stays for changing the plan. So a lesson
  answer costs what a lesson needs (about 9¢ at low effort, against about 30¢ in an 8-question planning
  conversation). The lesson teaches in parts, with worked examples and short exercises. Its buttons are Next part,
  Quiz me, Another example and Draw it. Answers stream, as in Ask. Marked text comes from the stage's checked claims.
- **Figures, only when a picture explains better than words.** Claude writes a figure as a fenced block in its answer,
  and the page draws it. A plot is a formula and a range: the page computes the curve, so it is exact. A diagram is
  boxes and arrows in Mermaid. A sketch is plain SVG with anything but shapes and labels stripped out. Figures follow
  the light or dark theme. Lessons draw at most one per part, never for definitions or decoration. Draw it asks for
  one.
- **Formulas are typeset.** Lessons write formulas in LaTeX between `\( … \)` and `\[ … \]` (never `$`, which prices
  use), and KaTeX typesets them in the page, in light and dark. The markdown parser reads formulas like code, so
  markdown never touches what's inside; citation markers never land in a formula; a formula KaTeX can't read shows
  as its source. Only lessons use it so far (`web/src/math.ts`).
- **Quizzes are cards in the lesson.** "Quiz me so far" asks Claude for a quiz (one structured call): questions with
  their right answers, an explanation each and the checked claims each tests. Four kinds: choice, number (typed as a
  number or an expression, "pi/2"), formula (typed with a live "reads as" preview; any equivalent form counts, checked
  at sample points) and in your words (marked by Claude at low effort). The first three are marked by the server at
  once, without a call. The right answers stay on the server until a question is answered or the quiz is finished.
  Quizzes stay in the lesson where they were taken; a finished one folds to a summary. "Retry the ones I missed" is a
  new quiz of fresh questions on the same ideas; the old one stays. The lesson's answers see the results and come
  back to what was missed; the plan shows each stage's latest score.
- **Marking a stage done keeps what its lesson taught** (a short summary in the stage, `learned`, which now includes
  what its quizzes showed was hard). When the lesson has taught something and had no quiz on the whole stage, Mark
  done offers one first ("Quiz me, then mark it done" or "Just mark it done"). Later lessons build on it, and the next
  stage becomes current.
- **Notes taken from a question are marked.** Save this marks a note it inferred from a question rather than heard
  you say. The page asks whether it is really your view: Keep or Fade.

## The pieces

| Piece | Where |
|---|---|
| `project.kind` (`plan` \| `learning`), `project.parts` (status, next steps, resources, method, open questions, background); table `project_stage`; `owner_note.inferred` | `db/migrations/017_learning_plans.sql` |
| Save this writes the parts and stages; saving again keeps your progress (a stage only moves forward) | `jobs/converse.py` (`save`) |
| A stage becomes current: research for it and one ahead (`input.purpose = stage_pages`, mode `research`) with a brief of the plan, your notes and the questions you asked | `jobs/converse.py` (`set_stage`, `build_stage`) |
| Pages of a stage: picked at save from the subject's pages, plus the pages its research's claims landed on | `jobs/converse.py` (`get_project`) |
| Ask knows each project's status and current stage | `jobs/ask_api.py` (`owner_notes`) |
| The page (layout A), the projects list | `web/src/pages/Project.tsx` |
| A stage's lesson: a conversation with `ask_thread.stage_id` (one per stage, not listed in Ask); `project_stage.learned` | `db/migrations/018_stage_lessons.sql` |
| Lesson answers: the tutor's instructions and figure rules, the lesson brief, the stage's pages as context; Mark done writes `learned` | `jobs/lesson.py`, branch in `jobs/ask_api.py` (`answer`) |
| The lesson view at `#/<subject>/project/<id>/lesson/<stage>` | `web/src/pages/StageLesson.tsx` |
| Figures: plots, diagrams (Mermaid, loaded only when needed), sketches (sanitised SVG) | `web/src/figures.tsx` |
| Formulas in one variable, read without eval: the plots and the quiz preview (and LaTeX for "reads as"); the server's copy marks answers | `web/src/formula.ts`, `services/formula.py` |
| Quizzes: tables `quiz` (scope so_far, stage or retry) and `quiz_question` (the key, and the owner's answer and result) | `db/migrations/019_quizzes.sql` |
| Writing, marking, finishing and retrying quizzes; results for the lesson and its summary | `jobs/quiz.py`, `/api/threads/{id}/quiz`, `/api/quiz-questions/{id}/answer`, `/api/quizzes/{id}/finish` |
| The quiz card | `web/src/quiz.tsx` |

## Later

- Missed quiz questions coming back later, on the wiki's recall schedule (Review).
- Editing stages by hand (add, remove, reorder).
