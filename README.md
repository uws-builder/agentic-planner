# Agentic Media Planner (prototype)

A prototype of an agent that helps plan a streaming-TV media buy. A planner types a short
request ("build a plan for Summit Ridge, $800K, spring-summer 2027, here's the RFP") and the
system gathers everything relevant, reads it, asks for confirmation, and then produces a plan.

This is a learning project, not a product. Everything in `fixtures/` is made up, and the
plan numbers are placeholders. What is real is the shape of the system and how it is tested.

## Try the demo

The demo replays saved model replies, so it needs **no API key** and cannot spend one.

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/streamlit run app.py
```

Once that is running, open `http://localhost:8501` in your browser (it is a page on your own
computer, so it only works while the command above is running), pick an example case in the
sidebar and press **Build media plan**. To try it in the browser (Codespaces) or host a link for others, see
[docs/hosting.md](docs/hosting.md).

## The core idea: the model reads, the harness enforces

Media plans have rules that must never be broken: an advertiser's excluded publishers, a
required audience-data provider, committed spend on existing deals. The design rule is:

> The model sees everything relevant, but nothing correctness-critical depends on it.

- **The model** reads the chat message, the RFP (PDF) and the advertiser record, and writes a
  structured summary of what the planner wants. It also proposes audience segments from the
  catalog, and finds any alternative budgets the planner offered.
- **Plain code** reconciles that summary, composes the rules, allocates the budget and
  validates the final plan. Hard rules are enforced at the tool boundary and by a final
  validator, never by asking the model to comply.
- **Unknown is a warning, not a block.** Missing guidelines or a failed lookup warns the
  planner. Only a plan that breaks a *known* hard rule is blocked.

### Reconciliation

Extraction does not trust a single answer. For each field the model returns **candidates**,
each with its source (chat, RFP, advertiser record) and a verbatim quote. Code then checks
that every quote really appears in its source and classifies the field:

| Status | Meaning |
|---|---|
| settled | sources agree, or only one source speaks |
| conflict | sources disagree (e.g. chat says $800K, RFP says $750K) |
| ambiguous | one source gives several answers for a single-valued field (e.g. several goals) |
| missing | nobody said |

The Verify screen shows conflicts and gaps to the planner instead of silently picking one.

### Rule composition

Brand guidelines and agency rules share one format and combine by restriction, never by
loosening:

- publisher exclusions **union**; audience-provider allow-lists **intersect** (empty means blocked)
- rules are hard or soft: hard can never be overridden, soft can, with a warning
- existing commitments are budget **floors**: each committed publisher gets at least its
  remaining amount, and the plan is not limited to publishers with existing deals
- a commitment on a hard-excluded publisher, or floors that exceed the budget, are blockers

### Audience mapping

The audience catalog is loaded as context. The model is only shown segments from allowed
providers, and every segment id it returns is checked against the catalog afterward: anything
invented or from a disallowed provider is rejected. The mapper must also list every trait of the
audience description that no chosen segment covers, as structured data; the Verify screen warns
about each one and the plan screen repeats it, so a gap is never silent. The planner confirms the
mapping on the Verify screen.

### Publisher mapping

A request says "don't run on DNN or Hollow Peak"; the plan works with catalog entries. Mapping
is mostly plain code: an exact name or alias match ("DNN" is Dispatch Now News Network), and a
parent brings its properties (excluding a company excludes what it owns). Only the names left
over go to the model. Two properties hold whatever the model says: mapping can only **widen**
what is excluded (the names as given always stay excluded, so a wrong or failed mapping never
removes an exclusion), and every id it returns is checked against the catalog. The planner
confirms the result on the Verify screen.

### Rules from prose

Brand guidelines and agency rules arrive as prose. They are compiled into the structured rules
above at upload, with a person in the loop: the model **proposes**, code **validates** each
proposal (the quote must appear verbatim in the document, the names must appear there, the type
and strength must be known) and cross-checks hard vs soft against the wording, and a person
**reviews** every rule (keep, reject, edit) before it is saved. Code refuses to save until every
proposed rule has a decision. Statements that can't be expressed yet (brand safety, formats,
billing) are listed as "not captured" so they are not silently lost. When wording is genuinely
ambiguous ("any other provider needs written sign-off"), the model says so in a note for the
reviewer instead of guessing quietly.

## What works today

- Three-screen Streamlit UI: **Input** (chat + RFP) → **Verify** (summary, conflicts, audience
  segments, publisher restrictions, budget options, rules) → **Plan** (per publisher: buying model, budget, CPM,
  impressions, reach and frequency, plus totals with a blended CPM; one plan per budget option
  when several are offered).
- Context assembly from a chat message, a PDF, and fake services that serve commitments,
  brand guidelines, agency rules and an audience catalog, with fault injection for failures.
- Structured extraction using the Anthropic Messages API, with a separate small call for
  budget tiers.
- Reconciliation, quote checking, audience mapping and publisher mapping, both with id validation.
- Rule composition and a plan validator, including commitment floors.
- A dummy deterministic plan generator that honors the composed constraints; every line is
  labeled Guaranteed.
- A rules screen (sidebar: **Add rules from a document**): compile a document, review each
  proposed rule, save; the reviewed rules apply to plans for the rest of the session.
- A task-by-case eval grid with code-graded and judge-graded checks (below), and commit safeguards.
- An **Evals** panel at the bottom of the Input, Verify and Plan screens, collapsed by default:
  the selected example case's checks by task, every individual check with its result, and the
  right answers the case is graded against. It says who grades each check (plain code, or a
  judge model) and whether a model produces the output being graded. In demo mode it runs the
  code checks on saved replies (free) and lists the judge checks as "not run". In real-model mode,
  on a case's own request, it grades what the model just produced and shows the judge's verdicts.

## What is not built yet

- Real planning: the plan is deterministic dummy data. There is no optimizer or real inventory.
- Choosing inventory (which publishers and placements) beyond the dummy catalog.
- Saving reviewed rules permanently: they last for the session; fixtures stand in as the system of record.
- Rule types beyond publisher exclusions and approved audience providers (brand safety, formats).

## Evals

The system is broken into 16 tasks (read the RFP, load guidelines, extract candidates, resolve
the goal, map the audience, compose constraints, confirm the summary, and so on). Every check
is tagged to one task, so the eval grid is a task-by-case table:

```bash
.venv/bin/python scripts/run_evals.py          # free: canned model replies, no API
.venv/bin/python scripts/run_evals.py --live   # the real model (uses your API key)
```

The free run proves the code around the model (reconciliation, rules, floors, summary). Only
`--live` measures the model. Cases live in `cases/`, one folder each: inputs, expected values,
and canned replies for the free run. `compile_cases/` holds prose documents with the rules they
should compile to; they appear in the grid as `compile:<name>` columns. Tests include planted faults (an invented segment id, a
plan below a commitment floor, a model that silently picks one of two goals) to prove the
checks can actually fail.

### Judge-graded checks

Some questions are judgments code can't grade: is this audience mapping *relevant*, is this
extracted text *supported by its quote*. A judge model grades those against an explicit rubric
and adds `[judge]` checks **beside** the code-graded ones, never instead of them:

```bash
.venv/bin/python scripts/run_judge_calibration.py     # check the judge itself first
.venv/bin/python scripts/run_evals.py --live --judge  # then grade real outputs with it
```

A judge is a model, so it is checked before it is trusted. `judge_cases/` holds good outputs and
planted-bad ones, each with a label a person gave; the calibration run measures agreement, **false
passes** (a bad output the judge let through, the dangerous kind) and consistency across repeats.
A judge that always says pass, or always says fail, is caught. The judge fails closed: a reply
that skips a criterion is an error, never a pass. Set `PLANNER_JUDGE_MODEL` to grade with a
different model than the one being graded, since a model tends to like its own work.

## Run it

Needs Python 3.11+.

```bash
python3 -m venv .venv
.venv/bin/pip install -e ".[dev,ui]"
```

```bash
.venv/bin/streamlit run app.py
```

The UI starts in **demo mode**, which replays a saved model reply and costs nothing; it lists
every case that has one. To use the real model, copy `.env.example` to `.env`, put your
Anthropic API key in it, and switch to real mode in the UI. `.env` is gitignored. The server
binds to localhost only, because real mode spends your key.

If the page shows an import error after you change code, restart the server: Streamlit keeps
old copies of modules it has already loaded.

Run the tests (no API key needed):

```bash
.venv/bin/pytest
```

## Layout

```
app.py                    launcher so Streamlit reloads edits under src/
src/planner/
  ingest/pdf.py           PDF to text (swappable extractor)
  context.py              bundles chat, PDF, advertiser, commitments, guidelines, agency rules
  schema.py, summarize.py extraction schema, extraction call, reconcile, render
  tiers.py                budget tiers: their own small model call
  audiences.py            audience mapping with the boundary filter and id validation
  publishers.py           publisher mapping: name, alias and parent matching, then the model
  compile.py              prose rules -> proposed rules, validation, and the review step
  judge.py                judge-graded checks and the calibration that earns the judge trust
  model.py                model client interface, scripted client, Anthropic client
  rules.py                rule composition and plan validator
  commitments.py, guidelines.py, agency.py, services.py
                          rule and data models; fake services with fault injection
  plan.py                 dummy plan generator with commitment floors
  tasks.py, checks.py     the task registry and the checks tagged to it
  evals.py, cases.py      scoring and case loading
  eval_report.py          a case's checks laid out for the UI's Evals panel
  ui/streamlit_app.py     the three screens
scripts/run_evals.py      the eval grid
cases/                    eval cases: inputs, expected values, canned replies
compile_cases/            prose rule documents and the rules they should compile to
judge_cases/              labeled good and planted-bad outputs for calibrating the judge
fixtures/                 made-up advertisers, commitments, guidelines, agency rules, catalogs
tests/                    unit, UI (Streamlit AppTest) and safeguard tests
githooks/                 pre-commit and pre-push checks
```

## Design choices worth knowing

- **Raw Messages API, not an agent SDK.** The loop is small and explicit so each step can be
  tested on its own. Backends are swappable behind small interfaces (PDF extractor, model
  client, services).
- **Structured outputs, not forced tool calls.** Replies are enforced through the API's
  JSON-schema output format.
- **One schema per call, kept small.** The API rejects a structured-output schema that is too
  large. The main extraction schema is already at that limit, which a live run found when a
  tenth field was added; tiers therefore have their own call. Always run `--live` after a
  schema change, because scripted tests cannot catch this.
- **Fakes first, evals from day one.** Deterministic fake services stand in for real systems,
  so tests never depend on an LLM to simulate data, and real backends can be swapped in one at
  a time.
- **Streamlit tested with `AppTest`**, so UI flows run in the normal test suite.

## Safeguards

`githooks/` holds a pre-commit hook (blocks secret files, key-shaped text, personal-provider
emails, and non-noreply author addresses) and a pre-push hook (blocks outgoing commits with a
non-noreply author). Turn them on per clone:

```bash
git config core.hooksPath githooks
```

## Notes

Built iteratively with Claude Code as a pairing tool; commit trailers show where.
