<!-- Tracked changes use CriticMarkup: {--deleted--} {++inserted++}. Edits by Goldius Leonard, 14 Dec 2026, per Christopher’s security review: vendor names kept in the supported integrations list; examples of how Deriv uses them made generic. -->

# Conductor: An open-source multi-agent system for Slack and dev workflows

*Routing requests across 16 specialist AI agents with read-only defaults, human-in-the-loop approval gates, and real eval benchmarks*

*Goldius Leonard, Faiq Ali, and Rong Wei*

Conductor is Deriv’s open-source, MIT-licensed multi-agent system with one coordinator and 16 specialist AI agents. You ask for something in Slack or in a local chat, and the coordinator routes the request to the specialist for that job. Specialists can explain business rules, review pull requests, read monitoring, turn issues into pull requests, or start releases. Each specialist has only the tools and access its job needs, and the riskiest writes wait for a person to approve them.

It’s 4:17 on a Tuesday, and someone pastes a customer complaint into Slack.

The rule that rejected the customer's request lives in one tool, and the charts live in another. The ticket, if anyone has written one, is in a third. Three people get mentioned. Two are in meetings, and the third answers at 6:40 with a single word: looking.

Once the engineering starts, it’s often straightforward. The expensive part is the hunt that comes first. Who can read this rule? Who can look at the charts without making things worse? Who will turn the ticket into a change someone can review?

We built Conductor for that hour of the day. It’s an open-source team of AI agents, and each one does one kind of work.

You talk to it the way you already talk to colleagues. Mention @Conductor in Slack and say what you need, or open a simple chat on your own machine and do the same. You don’t need to know the org chart. A coordinator agent reads the message and passes it to the specialist agent that does that kind of work, which saves you the scavenger hunt for the right person.

## A complaint, a rule, and a plain explanation

Take the 4:17 message:

“Walk me through why this person was turned down.”

One specialist reads the decision rules{--, which live in GoRules,--} and explains the path in ordinary language. It covers which condition fired, what would have had to be different, and what else that rule touches. A second specialist can draft a change to those rules, but only when someone asks for a change. The agent that explains can’t edit the policy on its way out.

That split matters, because plenty of questions are just questions. A product manager wants to understand a threshold, and a support lead wants to tell a customer the truth. Both should be able to ask without worrying that the answer will rewrite the rulebook.

## The pull request that’s been sitting there

Someone drops a link and asks, “Can you review this?”

A reviewer reads the change for quality and safety, and for whether its shape will still make sense in six months. If the worry is security in particular, a separate reviewer does its own pass. It asks where a secret might leak, where a permission is wider than it should be, and where a dependency carries someone else’s bug.

In Slack, the reviewer posts its draft in the thread first. The tool that posts to the pull request is blocked in code until someone replies with a plain yes after seeing that draft. So a request can’t approve itself, and “review this and post it” doesn’t count as a yes. The bot doesn’t approve pull requests either. If someone asks it to, it posts a comment instead, unless you deliberately switch approvals on. Reviews that run unattended in GitHub Actions skip the gate by design, because there’s nobody in a thread to ask.¹

We built it this way because a bot that publishes reviews nobody asked for loses people’s trust quickly.

## When something is actually on fire

The channel changes tone. Messages get short, someone posts a link to an incident, and there’s a graph nobody has time to explain.

The system specialist starts by reading. It reads the monitoring you already use{--, such as Datadog,--} and the incident notes you already keep{--, such as incident.io--}. It can tell you what the last few days looked like, which service is noisy, and what the incident record already says. It can also query a data warehouse, read-only.

It doesn't touch production. During an incident, the team needs a clear summary more than another pair of hands on the keyboard.

## The ticket that’s been “ready” all week

Some work isn’t a mystery at all. The issue is written and the acceptance notes are there. It’s just been waiting for someone with a free afternoon.

Ask, and an engineer agent turns that {--GitHub issue or ClickUp task--}{++issue or task++} into a pull request you can read. If the first version is close but not right, a follow-up can land on the same pull request. A larger change can start as a written spec and a first pull request. The implementation follows once the spec describes what you actually want.

In an interactive session, the issue-to-PR engineer has to post its plan and get a yes before it writes code. The tools that create branches, edit files, push, or open a pull request stay blocked until someone in the thread approves the plan.

You can also start a release from the same conversation and get the result back in Slack. The release specialist shows the workflow and its inputs, and the trigger stays blocked until a person confirms. Wording in the request such as “run it without confirmation” doesn’t skip that step. Only server-side settings can, for scheduled jobs and release bots you’ve explicitly allowlisted.

These gates have limits:

- They check that a person said yes after seeing a draft. They don’t compare what gets posted with what was shown.
- Anyone allowed into the thread can give the yes.
- The issue-to-PR plan gate is looser than the other two. It also reads the original request, so “implement this issue, go ahead” approves its own plan.
- A few other write specialists, such as the modify-PR engineer and the spec planner, aren’t behind these gates yet.

So keep branch protection and workflow approvals switched on.

## The bug channel

Every team has one. It’s full of screenshots and half sentences, with two people describing the same bug in different words and a third asking whether it’s already filed.

A QA lead agent can read that channel, write the bugs down, and leave a note on the GitHub issue. You can also start with a simpler question: what is this channel talking about? The raw conversation stays available to check, because a summary of a bug hunt is only useful if a person can see what it was summarised from.

## Two doors, one bench

Slack is the way in for work that already lives in a channel. The laptop chat is the way to try a single specialist before you invite anyone to a workspace. Both reach the same bench of specialists.

The bench is wider than the stories above, and much of it grew up around low-code tools. {--Decision rules live in GoRules, workflows in BuildShip, and backends in Xano. Supabase holds a knowledge base synced from those tools, including the rule files and the Xano files,--}{++Specialists can work with decision rules, workflows, and backends built in low-code tools, and a knowledge base synced from those tools holds the rule and backend files,++} so an agent can look up what your team has built instead of guessing. One specialist tells you how to call an API, with the example, the login it expects, and the permission a client needs. Another runs the browser and phone checks you’d otherwise set up by hand, and another keeps a project board moving.

You don’t need to memorise the list. You describe the job to the coordinator, and the handoff happens behind the mention.

Why 16 specialists instead of one capable agent? Each one gets a narrow set of tools and only the access its job needs. The rules analyst can’t edit rules, and the incident reader has no deploy button. When a specialist gets something wrong, and sometimes one will, the damage is limited to what that one job could touch. That limit on access is the main design decision in Conductor.

If your team has a job the list doesn’t cover, you can add your own specialist. Each one is described once, in a single registry. The Slack roster, the coordinator’s routing, and the channel classifier all read from it. You still write the agent and register it, but the Slack roster and the routing can't fall out of step.

## When it gets something wrong

Sometimes it will. It may route a request to the wrong specialist, or a pull request may be close but not right. The fix is to reply in the same thread. Tell the coordinator what you meant, and it can hand the job to a different specialist. Follow-up changes to a pull request go to the modify-PR engineer, which pushes them to the same branch, so the review history stays in one place. Anything else can simply be asked again, with the earlier conversation still there for context.

## Bring your own tools

Conductor arrives empty. Your rules, workflows, monitoring, and repositories stay where they already are, and you point Conductor at them. If you leave a key blank, that part of the bench stays quiet.

There’s one real requirement. Conductor sends every model call through an OpenAI-compatible endpoint, and the project expects a LiteLLM proxy. Until that endpoint is set up, no agent will reply.

## Security, and what the agents can touch

Teams get burned by the casual version of this idea, so a few design choices are there to prevent that:

- Commands run in a separate code-executor container, not in the process that holds the conversation. The API and Slack containers run read-only.
- GitHub access goes through a GitHub App. Its installation tokens expire after an hour, and agents only act on repositories in the organisations you list in ALLOWED_GITHUB_ORGS.
- The API expects {--a Cloudflare Access--}{++an access-proxy++} token on every path except health checks. Put {--Cloudflare Access, or an equivalent,--}{++an identity-aware access proxy++} in front of anything on the public internet.
- The laptop chat has no login of its own, so keep it on your laptop.
- In Slack, {--Okta--}{++identity-provider++} groups can split people into a write group and a read group, and the read group only reaches the read-only specialists. Until you configure those groups, everyone in the workspace has full write access. That’s the default, and we’d rather say so plainly.

The agents also read text that anyone can write, such as pull request diffs, issue bodies, and Slack messages, and some of them can write too. So assume that a hostile instruction will turn up inside a diff sooner or later, and limit what it could do. The automated GitHub pipelines and the bug-channel reader wrap that text in labelled blocks and tell the model to treat it as data, not instructions.

That lowers the risk without removing it, so the containment matters more. It comes from the sandbox container, the organisation allowlist, tokens that expire within the hour, read-only specialists with no write tools to misuse, and the confirmation gates in front of reviews, releases, and issue-to-PR code changes. If a planted instruction convinces the reviewer to post or the release specialist to start a workflow, the tool still waits for a person in the thread. Specialists outside those gates, such as the spec planner and the modify-PR engineer, can still push or open pull requests on their own. They do it inside the same sandbox, allowlist, and token limits.

Be clear about where data goes, too. Whatever an agent reads to do the job is sent to the model provider behind your LiteLLM endpoint. That includes your message, the diff, the rule file, and the tool output. Supabase keeps conversation sessions and memory, plus the knowledge base synced from your tools. Nothing expires that data automatically, so set the retention your organisation needs. If you switch on Langfuse, prompts and outputs go there as well, unless you turn on the settings that hide them.

## What we measured

With Langfuse switched on, every handoff, model call, and tool call is traced, so you can see which specialist took a request and what it did. Token counts and cost are logged for every turn by default.

To check whether it works, the repository ships two evals:

- The routing eval holds 108 labelled requests covering all 16 specialists. Some are pairs that differ only in whether you want to read something or change it.
- The review eval holds six small pull requests with 15 planted bugs, from a hard-coded secret to an over-broad cloud permission, plus one clean control.

We ran both on 11 November 2026 against our default model{--, GLM-5.3,--} and repeated the review eval three times.

Routing held up well. The coordinator sent 107 of the 108 requests to the right specialist. That included all 12 deliberately ambiguous requests and 11 of the 12 read-or-change pairs. The one miss was a fair ambiguity. Asked to change the schedule of a job called nightly-sync, the coordinator treated the job as one of its own scheduled tasks rather than a {--BuildShip--}{++low-code++} workflow.

The reviewers found every planted bug on every run, but they’re noisy. Across 18 runs, the code reviewer raised 37 findings that weren’t in our answer key, nine of them rated high or critical. Some of those are fair comments, such as missing tests on a payment path. Others aren’t. On the clean pull request, both reviewers raised four minor findings every time, none above medium. The security reviewer returned its findings in the structured format in only nine of its 18 runs, so we scored the rest with a looser keyword match.

At our proxy’s rates, routing a request cost about three cents and took about 9 seconds, or 15 seconds at the 90th percentile. Most of that cost comes from a large coordinator prompt of roughly 89,000 tokens, nearly all of it served from cache. That caching carries the whole cost figure. If your proxy or provider doesn't cache prompts, each routing call will cost several times more. A pull-request review cost five to six cents and took about a minute, or up to two and a quarter minutes at the 90th percentile. Those figures leave out the specialists’ own tool calls. In the eval, the reviewers read the diff from the message instead of cloning the repository, so a real review costs more and takes longer. The whole run cost about $5.

These are small samples, so treat the percentages loosely. They’re useful for catching regressions and comparing models, not for precise claims. The cases are synthetic, and real Slack traffic is messier. You can run the same evals against your own endpoint with make eval, and the results file records the model and the commit it ran on.

Conductor is also tuned to the stack it grew up in. Another team should expect to adjust prompts, tools, and permissions before it fits.

## Questions people ask about Conductor

**What is Conductor?**

Conductor is an open-source multi-agent system released under the MIT License. A coordinator agent reads each request from Slack or a local chat and routes it to one of 16 specialist agents. Each specialist handles one kind of work, such as business-rule analysis, code review, incident reading, issue-to-PR changes, or releases.

**How does Conductor decide which agent handles a request?**

Every specialist is described once in a single agent registry. The coordinator reads that registry and routes each request to the best match. In our routing eval of 108 labelled requests, it chose the right specialist 107 times.

**Can Conductor’s agents change code or production systems without approval?**

Posting a review, starting a release, and writing code from an issue all wait for a person’s yes in the Slack thread, and that rule is enforced in code. The bot doesn’t approve pull requests by default, and the incident specialist only reads. A few write specialists, such as the modify-PR engineer and the spec planner, aren’t behind these gates yet, so keep branch protection on.

**What do I need to run Conductor?**

You need an OpenAI-compatible model endpoint, and the project expects a LiteLLM proxy. Everything else is optional: Slack, GitHub, {++ClickUp, ++}GoRules, BuildShip, Xano, Supabase, Datadog, incident.io, {++Okta, Cloudflare Access, ++}and Langfuse. You can start with the laptop chat as soon as the endpoint answers.

## It’s ours, and it’s yours

Conductor is released under the MIT License, copyright 2026 Conductor Contributors. You can run it, change it, and add the specialist your team keeps wishing existed.

We open-sourced it because the problem is ordinary. Most companies past a certain size have their own version of the 4:17 message, whatever tools they use. A bench of specialists, one conversation, and people who read the work before it merges is a pattern no engineering team should have to rebuild from scratch.

The setup guide is in the project README. Start with the laptop chat as soon as your LiteLLM endpoint answers. Slack, GitHub, and the rest can wait until you want them.

Get the code (MIT Licence): https://github.com/deriv/conductor

You need an OpenAI-compatible model endpoint (LiteLLM). Everything else is optional.

Next Tuesday, someone will paste another complaint. This time, the first reply can be the explanation, the review, or a pull request waiting for someone to read it.

The specialist list reflects the project’s agent registry at the time of writing. Customer, team, and internal details have been left out.

Goldius Leonard is a Senior AI Engineer at Deriv.

Faiq Ali and Rong Wei are AI Engineers at Deriv.

Follow Deriv Tech on X for more updates from our Engineering Team.

¹ Since the workflow files for those runs are Deriv’s, you can’t find them in the repository. The docs describe how we set them up, so you can rebuild them in yours.
