# Krug heuristics — detailed checks

Paraphrased from Steve Krug, *Don't Make Me Think, Revisited*, reorganised for staging hunts.
Apply matching sections to the screen type in front of you. Smells, not pass/fail gates.

## 1. Self-evidence: "don't make me think"

A person of average or below-average skill should look at a screen and know what it is and how to
use it without conscious effort. If it can't be self-evident, it must be self-explanatory — a
little thought, but only a little.

Things that make people think: cute/clever/marketing/internal names; "where am I / where do I
begin / is that clickable / is that an ad?"

Checks:

- **First-glance:** from the first viewport alone, state in one sentence what the page is for and
  what the main action is. If you need to read body copy or scroll, smell.
- **Naming:** every nav label, section title, button and field says plainly what it is or does.
  Flag branded/playful labels, internal codenames, technical terms a non-expert wouldn't know.
- **Entry point:** one obvious place to start. Several equally weighted starting points, or none,
  is a smell.
- **Clickability certainty:** for each element you interact with, did you have to guess?
- **Puzzling errors:** form accepts ambiguous input then errors at the end, when it could have
  offered sensible choices.
- **Location:** can you tell where you are without hovering or reading the URL?

Push further toward obvious than the team is comfortable with.

## 2. How people actually use screens

We scan, we don't read. We satisfice, we don't optimise. We muddle through, we don't figure things
out. The first plausible-looking control will get clicked, so it had better be right. A
plausible-but-wrong label is actively harmful.

Checks:

- **Scan test:** reading only headings, link text, button labels and bold words, can you locate
  what the task needs? If it lives only in a paragraph, smell.
- **Trigger-word match:** a user wanting "orders" should see "Orders", not "Activity"
  inside prose.
- **First-reasonable-option:** find the first control that looks like it might do the task. Does
  it? If the correct control is further down and a decoy comes first, expect wrong turns.
- **Back-button recovery:** after a wrong guess, Back returns cleanly (form data intact, no
  resubmission warning, no trap).
- **Instruction dependency:** could the flow be completed without reading any instructions?
- **Discoverability:** are important capabilities reachable by normal muddling?

## 3. Designing for scanning

Users fly past at 60 mph.

### 3.1 Conventions

Logo top-left and linked home? Primary nav where expected? Search looks like search? Checkout
follows items → details → review? Custom-rebuilt native controls that behave differently
on keyboard, scroll, or touch? Same thing named and placed the same way across screens? Clarity
trumps consistency when a small inconsistency makes something significantly clearer ("Place order"
beats a consistent but vague "Submit"). Depart from a convention only if the replacement has no
learning curve or adds enough value to justify a small one.

### 3.2 Visual hierarchy

Squint / blur the page: is the most prominent element the most important action or content? Do
several elements compete at the same weight? Is the primary CTA dominant? Related controls
grouped, unrelated separated? Every heading owns only what's beneath it and sits closer to its
own section than to the preceding one.

### 3.3 Clearly defined areas

Can you label each major region in a few words ("things I can do here", "navigation", "stuff they
want to sell me")? Unnameable regions, or two you'd label the same, are smells.

### 3.4 Obvious clickability

Clickable things announce themselves by shape, location, or formatting. Cursor change on hover is
a weak cue and doesn't exist on touch. One style for text links; never reuse the link colour for
non-clickable headings. List link-like elements that aren't interactive, and interactive elements
that don't look it.

### 3.5 Visual noise

Shouting (competing CTAs, auto-playing carousels, pop-ups on arrival), disorganisation (off-grid),
clutter. Presume every element is noise until it proves it contributes. Count competing CTAs
above the fold, animated elements, modals on arrival, distinct typefaces.

### 3.6 Text formatted for scanning

Plenty of headings with unmistakably different levels; headings must not float. Short paragraphs.
Anything that could be a list probably should be. Bold key terms at first occurrence, sparingly.

## 4. Mindless choices and link scent

Clicks don't matter much as long as each is a mindless, unambiguous choice. Three mindless clicks
≈ one click that needs thought. Users follow scent: links that clearly name their destination.

Checks:

- **Per-click confidence:** could you choose without hesitating, and were you confident before the
  next page loaded? Record every step with two plausible options.
- **Self-classification smell:** Personal / Business / Enterprise (or similar) where categories
  overlap. Better: ask what they want or the one fact the system needs, then branch.
- **Overlapping or gappy options:** do the options cover every case without ambiguity?
- **Everything-at-once gating:** all login / register / subscribe permutations on one screen vs a
  simple first question.
- **Link scent:** "Order history" not "Click here" / "More" / "Go" / "Submit".
- **Post-click confirmation:** destination heading and terminology match the click.
- **Guidance:** brief, timely, unavoidable — field-adjacent, not a FAQ or a paragraph preamble.
- Flag long drill-downs only when the path is repeated often or pages are slow.

## 5. Needless words

Get rid of half the words, then half of what's left. Every word earns its place. Kill:

- **Happy talk** — "Welcome to…", "This section contains…", "We're proud to…", brochure praise.
- **Instructions** nobody reads until muddling fails. Make the thing self-explanatory; otherwise
  cut to the bare minimum.

Would removing the block lose anything the user needs? Does verbose copy push the primary action
below the fold? Text repeating what a label already says? This is not about shortening genuine
articles.

## 6. Navigation + trunk test

Navigation is the product. It finds things, says where you are, reveals what exists, and teaches
how to use the product.

### Persistent navigation

Same elements, same place, same look: site ID / logo (top-left, clicks home), sections, utilities
(about four or five — Sign in, Help, Orders, Account, Contact), search, a home link always in sight.
Exception: form pages (checkout, registration, settings) get a stripped nav. Check three or more
levels deep — does the pattern hold or degrade into one-off layouts?

### Page names

Every page has a name; it frames unique content (not the nav); it's prominent; it matches what the
user clicked. Near-matches for space are fine when equivalence is obvious.

### You are here

Highlight current section and subsection. Use at least two distinctions (colour and weight). If a
designer thinks it sticks out like a sore thumb, double it. Smell: nothing marked, or only a
hairline underline.

### Breadcrumbs

Top of page; `>` separator; last item is current page name, bold, not a link. Not a substitute for
real navigation.

### Tabs

Active tab sits in front: contrasting shade and physical connection to the panel (no gap).

### Search

Box + button labelled "Search" (or box + magnifier) on every page of all but the smallest sites.
Smells: instruction placeholder; scope dropdown on the persistent box; search hidden behind an
unlabelled icon or a link.

### Trunk test

Open a **deep URL directly** (not via home). With visual prominence only, answer instantly:

1. What site is this? (site ID)
2. What page am I on? (page name)
3. What are the major sections? (primary nav)
4. What are my options at this level? (local nav)
5. Where am I in the scheme of things? (you-are-here)
6. How can I search?

Report each as found / not found / found-but-subtle. Users arrive via search, links, email and
notifications, never having seen the nav.

## 7. Home / landing page

First impressions form in milliseconds. Users form an early theory of what the product is and
force-fit everything after into it. The one job home can't fail: the big picture.

Answerable at a glance: What is this? What can I do here? What do they have? Why here and not
somewhere else? Where do I start?

**Tagline test:** clear and informative; six to eight words; differentiating with a clear benefit;
not a motto; not a corporate mission statement ("world-class solutions…").

On process-driven products the process entry must leap out. On account products, sign in /
register prominent and signed-in state visible. Entry points look like entry points with plain
labels, not disguised as promos. Count competing CTAs above the fold. Stale dates are a smell.

Think-aloud tour: what strikes you first? Whose site? What can you do? What would you click first
and why? Reading the tagline and concluding "I don't know what that means" is a finding.

After landing deep, go to home: does it orient a cold visitor?

## 8. Courtesy: the goodwill reservoir

A page can be perfectly understandable and still discourteous. Report separately from clarity.

**Drains:** hiding prices/fees/support until the last step; punishing formatting (spaces, dashes,
dates) the app could strip; asking for information the task doesn't need; faux sincerity; sizzle
in the way of the main action; uninvited pop-ups; huge registration forms; looking amateurish
(ignore colour opinions unless near-unanimous disgust).

**Refills:** primary task most prominent; upfront about fees/outages/limitations; don't make users
re-enter what the product already knows; easy error recovery (input preserved, specific error, fix
one step away); apologise when you can't help.

Legitimate business tradeoffs (a pop-up that pushes an upgrade): flag as `deliberate tradeoff?`, not
as a bug.

## 9. Mobile web

Nothing fundamental changes — people scan and satisfice even more. Serious mobile problems are
usually a tradeoff decided against the user.

- Every desktop task completable on mobile web.
- Frequent / urgent actions within a tap of landing; depth is fine, dead ends aren't.
- One story, one page, one scroll; tapped item renders first — not chopped pages with repeated
  heroes, not the desktop payload hidden with CSS while still downloading.
- Three non-negotiables: allow zooming; deep links land on the item, not mobile home; offer
  full/desktop site when mobile lacks features.
- If the design is flat, remaining dimensions must compensate. First-time user must identify every
  tappable element without trying.
- No hover. Walk every flow with touch in mind.
- Fat fingers: small or tightly packed targets; tap on one triggering its neighbour.
- Onboarding reopenable later; core nav must not depend on undocumented gestures.
- Delight is extra credit, never at the expense of usability.

## 10. Accessibility cheap wins

A product isn't usable while it excludes people with disabilities. First: fix the usability
problems that confuse everyone. Screen-reader users scan with their ears — links and headings
front-load the meaningful words.

- Alt text: descriptive for meaningful images, empty for decorative. Not the filename.
- Correct heading hierarchy; page title as the top heading. Smell: bold paragraphs as headings;
  zero or multiple top-level headings; skipped levels.
- Every field linked to a visible text label. Smell: placeholder-only; unlabelled icon buttons.
- Skip-to-main-content at the start of every page.
- Everything reachable by keyboard, including custom dropdowns, modals, carousels. No keyboard
  traps.
- Don't remove the focus indicator without a replacement.
- Strong contrast — never light grey on dark grey.
- Three-second test: bump browser text size (not zoom). Fixed-size fonts that don't respond are a
  proxy for overall a11y effort.

## 11. Dark patterns

Honest persuasion is fine. Usability work is not a tool for making people think something is
desirable. Flag as dark patterns in the Note tier, distinct from usability bugs: pre-checked
opt-ins; decoy buttons; consent buried in small print; defaults that change settings;
confirm-shaming.

## 13. Typical problems + debrief

Nearly every serious problem is one of the three cause tags (concept / words / noise).

Reliably cause problems: landing purpose not obvious; tagline nobody understands; internal jargon
read wrongly with confidence; the word the user is searching for nowhere on the page; two similar
choices with no difference explained; headings that look clickable but aren't; needed control lost
in noise; onboarding skipped because users are still orienting; second guess also wrong; help
needed; task completed only via an unintended path; instructions papering over unclear design.

Debrief: only observed problems count; name the few worst and fix those first; tweak don't
redesign; keep low-hanging fruit separate; resist the urge to add; treat feature requests
sceptically; ignore kayak problems; grade on a curve.
