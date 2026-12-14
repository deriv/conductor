---
name: usability-review
description: Steve Krug Don't Make Me Think usability lens run on staging bug hunts in the same pass as functional testing. Use when reviewing staging or production UX, writing hunt findings for #announce_release_review, running a trunk test, or distinguishing usability findings from functional bugs, kayak problems, and taste.
type: workflow
inputs: screens and flows under test (critical path plus landing and one deep URL), viewport (desktop or mobile)
outputs: a hunt write-up — scope, overall, 3–7 ranked findings, trunk-test line, low-hanging fruit, worth-a-usability-test
best_for: catching places a hurried non-expert has to stop and think, and reporting them so a developer can reproduce from Where + What happened
source: Your Org QA Krug checklist (paraphrased from Steve Krug, Don't Make Me Think, Revisited)
---

# Usability review (Krug lens)

Run this **while** executing functional flows, not as a separate design critique. The most useful
observations come the first time you meet a screen.

Audience: PMs, developers, and QA reading your release-review channel.

## Two lenses, same pass

| Lens | What it is |
|---|---|
| Functional bug | Something that is supposed to work and doesn't |
| Usability finding | Something that works but makes a hurried, non-expert person stop and think |

Both belong on the hunt. Do not collapse UX severity and the hunt bug bar (C / H / M / L) into one
number. A checkout-path High on this lens still uses the hunt bar when you **file**.

People don't read pages — they scan. They don't pick the best option — they pick the first
reasonable one. They don't figure out how things work — they muddle through. Every screen's job is
to be self-evident. This review catches every place it isn't.

## Hard rules

- **Report behaviour, not taste.** Never write "the carousel is annoying", "this colour scheme is
  dated", or "mega menus are bad". Anchor every finding to a concrete user with a concrete goal on
  a specific page, and describe the friction you observed or confidently predict.
- **Propose the smallest tweak, not a redesign.** Prefer removing the thing that obscures over
  adding explanation, tooltips, banners, or extra steps.
- **Kayak problems are not findings.** A brief wrong turn you noticed instantly, recovered from
  unaided, and that wouldn't bother a real user. If the second guess is reliably right, that's good
  enough. Escalate only when the task failed, needed help, required a third attempt, or you were
  confidently wrong without realising.
- **Grade on a curve for domain knowledge.** If confusion might only exist because you lack
  product jargon every real customer knows, still record it, but mark it "may be fine for target users".
- Treat checks as **smells with reasoning**, not pass/fail gates. Don't run every check on every
  page. Pick critical-path screens of the flows you were asked to test, plus the landing page and
  one deep page for the trunk test.

Each finding must be reproducible from **Where** and **What happened** alone.

## Think-aloud while you walk

At every step, before you act: what am I trying to do, what do I expect to see, which control am I
about to use and why, and did it turn out to be right? Log a candidate whenever any of these happen:

- You hesitated between two or more plausible controls, or weren't sure what a label meant.
- The first thing that looked right led somewhere wrong (a satisficing trap).
- You had to read body copy or instructions to proceed — scanning headings, links and buttons
  wasn't enough.
- After clicking, the destination didn't confirm your choice (heading doesn't match link text,
  terminology shifts).
- You weren't sure whether something was clickable / tappable until you tried.
- You had to reformat input (spaces, dashes, date format) or hit an error you could not have
  anticipated.
- You couldn't tell where you were, or how to get back.

On mobile, anything that only exists on hover is a finding. Test at a realistic viewport with touch,
not a desktop window shrunk narrow. Report the gesture sequence, not just the resulting screen.

On each distinct screen type (landing / home, list, detail, form, checkout / wizard, dashboard,
error state), apply the matching sections in [heuristics.md](references/heuristics.md).

## How findings are written

Same shape every time:

- **Where** — page / URL, element, viewport (desktop or mobile).
- **What happened** — what you were trying to do, what you expected, what you saw and did.
- **Why it matters** — the principle at stake, in one line (e.g. "users satisfice — the first
  plausible button gets clicked").
- **Smallest fix** — the tweak you'd try first.
- **Confidence** — `confident`, or `hypothesis` (worth watching real users on).
- **Cause** — pick one:

| Cause | Meaning | Typical fix |
|---|---|---|
| Doesn't get the concept | User doesn't know what the page/feature is, or thinks they know and is wrong | Clearer statement of what this is, at the point of entry |
| The words aren't there | The label the user is scanning for doesn't appear; team's vocabulary, not the user's | Rename. Use the user's words. |
| Too much going on | The thing exists but is lost in noise or a flat hierarchy | Lower the noise, or make the important thing louder. Do not add more. |

**Example.** A first-time user on `/checkout` trying to place an order sees two buttons, "Place order"
and "Save draft", side by side with no explanation. I picked "Save draft" first and landed on a draft
page; the intended path was "Place order". Likely to cause wrong turns and a support question.
Cause: the words aren't there. Smallest fix: one verb for the checkout path; drop or rename the decoy.

Distinguish **confident** findings from **hypotheses**. Just wrong: missing page name, link text
that doesn't match the destination heading, search hidden behind a link, invisible "you are here",
placeholder-only labels, no visible focus, small low-contrast type, hover-only content on mobile,
prices hidden until the last step. Preference-laden questions (menu style, page length, image size)
only as "worth watching real users on".

## Hunt write-up shape

Keep it to the problems that matter. Top **3–7** findings ordered by severity, then optional
low-hanging fruit. If nothing significant turned up, say so in two lines rather than padding.

1. **Scope** — flows and viewports covered, and what wasn't looked at.
2. **Overall** — two or three sentences: did the product make you think? Where was friction
   concentrated?
3. **Findings** — most serious first; title with the friction; tag severity + cause.
4. **Trunk test** — one line for the deep URL opened directly. Report each of the six as
   `found` / `not found` / `found-but-subtle`:
   Site ID · Page name · Sections · Local nav · You-are-here · Search
5. **Low-hanging fruit** — one-liners (one person, under an hour). Keep separate so they never
   compete with the serious list.
6. **Worth a usability test** — preference-level questions inspection cannot settle.

## UX severity (not the hunt bug bar)

Weigh higher when the flow is central (signup, checkout, profile), the problem hit you on
more than one screen, or recovery was slow.

| UX severity | Meaning |
|---|---|
| High | A typical user would fail the task, need help, or confidently go down the wrong path without realising. Also goodwill-drainers: hidden cost at the last step, form that discards input on error, registration wall with many unnecessary required fields. |
| Medium | Real hesitation or a wrong turn that takes more than one guess to recover from. A trunk-test element missing on a page users land on deep (especially a checkout page). Primary action not the most prominent. Hover-only content on mobile. |
| Low | A question mark that costs a second: slightly off label, subtle you-are-here, floating heading, happy talk, a convention bent for no clear gain. Worth listing; fix when convenient. |
| Note | Observed but possibly intentional or preference-level; or a dark pattern flagged for awareness. |

## Absolute rules (section 12)

Almost everything is "it depends". These aren't:

- Never use **small and low-contrast** type together.
- Don't put **labels inside form fields** unless the form is exceptionally simple, labels vanish on
  typing and return when emptied, labels can't be mistaken for answers, label text can never be
  submitted, and it's fully accessible. Placeholder-as-label on mobile fails this.
- Preserve **visited / unvisited** link distinction.
- Don't **float headings** between paragraphs — a heading sits closer to the text it introduces
  than to the text above.

Flag deviations; a team may dismiss them as intentional with a stated reason.

## What not to flag

- Colour, font, and visual style unless contrast or clickability is actually impaired.
- Long articles, docs, legal text, and product descriptions for being long (scanning format still
  applies).
- Kayak problems.
- Credential or data gaps that only exist because the session lacked an account, a verification state, or
  fixture.
- Anything already reported as a functional bug — cross-reference instead of duplicating.
- Deviations from a convention that are instantly clear or clearly add value.

## Heuristic map (run the matching sections)

Full checks: [heuristics.md](references/heuristics.md).

1. Self-evidence — first-glance, naming, one entry point, clickability certainty, location.
2. Scan / satisfice / muddle — trigger words, first-reasonable-option, Back recovery, no instruction
   dependency.
3. Scanning design — conventions, hierarchy (squint test), named regions, obvious clickability,
   noise, text formatted for scanning.
4. Mindless choices and link scent — per-click confidence, overlapping options, destination named
   concretely, post-click confirmation.
5. Needless words — kill happy talk and unread instructions.
6. Navigation + trunk test — persistent nav, page names matching link text, you-are-here, search
   box (not an unlabelled icon).
7. Home / landing — big picture at a glance, tagline test, obvious start.
8. Courtesy — goodwill reservoir (hidden fees, punishing formats, unnecessary fields, error
   recovery). Separate from clarity problems.
9. Mobile web — every desktop task reachable; no hover-only; zoom allowed; fat-finger targets;
   deep links land on the item.
10. Accessibility cheap wins — alt, headings, labelled fields, keyboard, focus, contrast. A flow
    that confuses sighted users is an a11y risk too.
11. Dark patterns — pre-checked opt-ins, decoy buttons, buried consent, confirm-shaming. Flag as
    Note, distinct from usability bugs.
13. Typical problems — concept / words / noise; debrief: observed only, tweak don't redesign,
    resist adding, ignore kayak problems.
