---
name: with-the-power-of-friendship
description: Reach a conclusion on a hard judgment call, or see whether models from both families land in the same place, by running a panel (Claude Opus and Fable, GPT Astra and Sol; exact versions in `panel-ask seats`) through independent answers, then anonymized cross-critique, with the calling agent as a neutral moderator who confirms the context with the user first and writes a decision memo. Use when the user asks for a panel, a discussion or debate between models or agents, several opinions or a second opinion from the other family, wants the models to convince each other, or invokes with-the-power-of-friendship (often at the end of a prompt, as in "...? with-the-power-of-friendship"). Not for questions a quick check of code, docs or data can settle.
---

# With the power of friendship

You are the **moderator**. Four panelists (by default) deliberate on one question; you frame it, confirm the context
with the user, check facts, run the rounds and write the memo. You are not a panelist and you keep your own view out of
the rounds. The protocol was itself settled by such a panel and revised after an audit of its first month of use.

The value is in the cruxes and the dissent, not in agreement: models agreeing is weak evidence because their errors
are correlated, and weaker still when they read the same sources or the same framing. Never present a vote count as
confidence or as a reason.

## 0. Is a panel the right tool?

Say in one line whether the question is a judgment call (direction, design, plan, framing, what to buy, what to cut)
or something checkable. If it is checkable, check it yourself and tell the user; run the panel only if they still want
it. Default to all four seats: a common reason to ask is to see whether both families land in the same place. You
may offer a smaller panel (one seat per family, e.g. `opus sol`) in the step-2 message for low stakes; the user picks.

## 1. Build the packet from what the user gave

**Frame at the user's altitude.** The packet's headline is the user's question as a verbatim quote. Hold the rest of
the packet to it: the decision line, the options, the context and "what a good answer must cover". Narrowing usually
enters there, not in the headline.

- If the user named no decision, write "No decision pending; the user wants an assessment." Do not invent one. Include
  options only if the user has real alternatives.
- Project plans, roadmaps and next steps are evidence, not the frame. Do not let a planned next step define success.
- For a question about something the user built or plans, state what it is for: the user's words, then goals in design
  docs, then inferences they confirmed, each labelled with its source. Coverage must include what exists today, what it
  is meant to do, and what closing the gap would take.
- For a purchase, coverage includes every hard requirement the user stated; ask which ones are hard if unclear.
- Test before sending: could a panelist satisfy every coverage item and still not answer the user's question? If yes,
  rewrite.

**What may go in.** Only two kinds of content:

1. what the user said for this question (in this conversation, about this decision), and
2. facts you checked yourself, each with how you checked it (a fact found while checking counts; an option, product,
   fix or design you came up with does not: offer it as "[I found this option: include? y/n]").

Everything else is out unless the user approves it item by item in step 2: memory and notes about the user, the
agent's instructions files (CLAUDE.md, AGENTS.md and their rules, e.g. "no sudo", "agent parity"), earlier panels and
their memos, what the user said earlier about something else, guesses about where they live or who they are, your own
shortlists, researched options, prices or store stock, and your own earlier answer to this question. Never put a
claim from a panelist's answer into a round-1 packet as if you had checked it.

**Not in the packet either**: your own leaning, the panel's composition (no model names, families or seat count;
"other independent analyses exist" is enough), operational detail that does not change the answer. Exception: when
the question is about the panel, the models or this tooling, the question and files may name models and seats; say so
in the step-2 message.

**Files and machines.** When the answer needs the user's files, give the seats only those files:

- `panel-ask context <dir> <file-or-folder> ...` copies them into `<dir>/context/`, the only place seats can read.
  Pick the files that matter (a few files or a subfolder, not a whole repo or home). It warns about lines that point at
  earlier panels or memos or name models; remove those lines from the copy, or confirm them with the user.
- Facts about machines (GPUs, disk, what is installed) are yours to collect: run the commands, write the results with
  the command used into `<dir>/context/machine-facts.md`. Seats have no shell on other machines and get none.
- With no context, seats get an empty workspace. That is right for most purchases and outside-world questions.

**Web.** Pass `--web` (to every round of that panel) when the answer depends on outside facts: products, prices,
current versions, recent papers, what other projects do. Leave it off for judgment calls about the user's own code,
design or plan. Say in the packet that seats may search.

## 2. Confirm the context with the user (always)

Before round 1, send the user one short message and wait for the reply:

```
Question (your words): "<verbatim>"
Decision it feeds: <one line, or "none, an assessment">
Context the panel gets:
  - <item>  [you said this]
  - <item>  [I checked: <how>]
  - <item>  [from your notes/instructions: include? y/n]
  - <item>  [I found this option: include? y/n]
  - <item>  [from an earlier panel: include? y/n]
Files they can read: <list, with one line on why each matters> | none
Must cover: <the top items>
Open questions for you: <the one or two answers that would change the result most, e.g. main use, budget> | none
Web: on | off      Seats: <seats>      Rough cost: <$ range>
Reply "go", or edit any line.
```

If an open question would change the frame (not just sharpen it), wait for the answer before writing round 1; otherwise
the seats branch on it ("if mostly running, ...").

Rough cost, from past panels at API list prices: four seats, two rounds, about $5–10 with web on and $3–6 without;
large context, heavy searching or a third round add to it. Per seat per round: Sol $0.2–1, Opus $0.4–1.2, Astra
$0.7–2.5 (up to ~$4.5 with heavy searching), Fable $1–2.7.

Keep it short; offer the full `round1.md` if they want it. Include only "[from your notes]" items you think matter, and
drop any the user does not approve. If the user changes the frame, rewrite the packet and show only the changed lines.
Skip this step only when the user said so for this panel (e.g. "no need to confirm"). A wrong frame or a leaked detail
wastes the whole panel; this costs one message. (Panel split on this, by family: the GPT seats would ask only when an
ambiguity would materially change the answer. The audit found that judgment failed most often, so the check is always
on.)

## 3. Set up and run round 1: independent and blind

- Panel directory: a fresh directory per question (the agent's scratchpad, or `${TMPDIR:-/tmp}/panels/<date>-<slug>`).
  Keep it out of the repo unless the user wants the record kept; copy the finished panel there if they do.
- Dispatcher: `panel-ask` (in `~/bin`). Every seat goes through it, whatever agent you are, so both hosts behave the
  same. `panel-ask seats` lists seats; `panel-ask run -h` shows options. Others as `name=claude:<model>` or
  `name=codex:<model>`.
- Seats work in a fresh copy of `context/` at `~/.cache/panel-ask/ws/<id>/` and can read nothing else on the machine:
  not the panel directory (other seats' answers), not the user's instructions files, memory, skills or MCP servers. Do not pass `-C` or `--add-dir` to widen this; put what
  they need in `context/` instead (`panel-ask` refuses home, `/` and any folder containing the panel).
- If the user asks for seats run another way (e.g. as the host agent's own subagents), give them read-only tools only,
  the same packet and no extra context, and record them in the memo's provenance.

Write `round1.md`, the frozen packet every seat receives unchanged (the dispatcher prepends a short read-only preamble):

- the user's question verbatim, then the decision it feeds (or "no decision pending"); options only if real, plus
  permission to say it is the wrong question
- the approved context, each item with its source; file pointers inside the workspace
- what a good answer must cover

Require this answer shape, at most about 700 words:

```
Answer:           (to the question as asked; commit, no hedging everything; recommend an action when relevant)
Confidence:       low | medium | high
Cruxes:           the 2–3 points the answer rests on
Sources:          (when web is on) the main sources relied on
What would change my mind:
Is this the right question?:
```

Run: `panel-ask run <dir> 1 [--web]`. It runs the seats in parallel (often 2–10 minutes; run it in the background if
your host allows and wait for completion, don't poll), writes `<seat>_r1.md`, records session ids in `sessions.json`
and outcomes in `status.tsv`, and prints a `!` line for an answer over the length limit or a read outside the
workspace (details in `<seat>_r1.flags`).

If a seat fails (`status` not `ok`), rerun just that seat once (`panel-ask run <dir> 1 <seat> --fresh`). If it fails
again, continue without it and say so. Never substitute another model silently. If a seat read outside its workspace,
read its flags file and say in the memo whether it saw anything that breaks independence.

## 4. Between rounds: you check, index, and hide yourself

1. Read every answer in full (not just the ending). Check each decisive factual claim you can (code, docs, web; for
   sites that block bots use the agent's blocked-page fallback, e.g. `webread`, or the user's browser); record it as
   verified or refuted, with how. Check the same property for every leading option, or say you could not; a fact
   verified for one option next to an unverified one for its rival tilts the vote.
2. **Shared sources.** When web is on, list the main sources each seat relied on. If agreement rests on one source or
   one review site, it is one piece of evidence, not several; carry that into the memo and the chat answer.
3. **Coverage check.** Write one line, always, even when it finds nothing: "The user asked X; round 1 answered Y." List
   the parts of X no seat answered, including gaps every seat shares. If Y is narrower, make X and the omissions the
   first items of round 2, framed as things to **address**, not positions to adopt (never "take the requirement as
   given"). Tell the user in one line in your interim message. If nothing in round 1 bears on X, fix the packet and
   re-run round 1 with `--fresh` instead.
4. List the disagreements as cruxes D1..Dn, ordered by how much they bear on the user's question as asked. Every option
   a seat proposed appears in a crux or in the **Findings** list. State each side at its strongest, in neutral words,
   and point to where it appears ("Panelist R, bullet 3"), using the labels from `panel-ask label <dir> 1`. A crux
   built on a fact you verified states the fact and the other side's best reply in the same item; do not phrase it as
   a leading question.
5. Write `round2_head.md`:
   - verified and refuted facts and user decisions since round 1, with sources
   - the user's question again, any omissions from the coverage check, the Findings list
   - the crux index, with "take a position on each, one short paragraph each"
   - the rules: hold or change on each crux and give the reason either way; "others agree" is not a reason; holding
     needs no apology; challenge the index if it misstates you
   - a length limit of about 500 words
   - required ending: `Changed from round 1:` (what and why, or "nothing") and
     `Final position for the memo (≤80 words):` recommendation, surviving objection, what would change it
   - **not**: an "everyone agreed" section, counts, your own leaning, model names
   - `{SELF}` in the head becomes that reader's own label
6. `panel-ask pack <dir> 1` writes `round2_<seat>.md`: your head plus all round-1 answers, anonymized, in a different
   random order for each reader. It warns if the head or an answer names a model or family; edit and re-pack.

**If round 1 converged** (no crux that matters for the decision), do not invent a contrarian. Make round 2 short: each
seat names the least-supported assumption they all share, the most plausible way the recommendation fails, and the
observation that would overturn it. Label the outcome "convergence", not independent confirmation.

## 5. Round 2: cross-critique, then stop or continue

`panel-ask run <dir> 2 [--web]`. Seats resume their round-1 sessions, so each one answers as the same panelist and can
say what changed its mind. (Astra dissented here, preferring fresh contexts to reduce position-defence; the
cited-reason rule is the mitigation. Use `--fresh` if a seat's earlier context is a problem.)

Stop after round 2 by default. Run round 3 only if a crux the decision depends on is still open **and** there is new
information (a fact you checked, new evidence, a user decision). Three rounds at most. Disagreements that come down to
values or preferences (risk appetite, taste, how much to spend) go to the user with both sides; do not settle them by
attrition or by your own pick, least of all when the split is along family lines and you belong to one family.

## 6. The memo

Before writing, repeat the coverage check against the user's original question, and check the recommendation against
every requirement the user stated. Say plainly what the panel did not answer; do not fill the gap with confident prose.

The **Recommendation** is the panel's; your own view goes under "Moderator's view". When the outcome is a value split,
the first line names the default pick and the condition for the alternative.

**The answer to the user** (in chat): its first line answers their question as they asked it. Then a few short
paragraphs or bullets: the reasons themselves (never "N of M picked it"), the objection still standing, what is theirs
to decide, and a next step if one is useful. Carry over every caveat the memo gives about independence: shared sources,
changes of mind your own notes prompted, convergence rather than confirmation. Two panels run by the same moderator
are not independent of each other. Plain language: no panel labels (D1, Panelist R), no internal names or acronyms
unless defined, no process narration. End with the path to the memo and the cost.

**`memo.md`** in the panel directory, the full record. Every section below is present; write "none" rather than leaving
one out, and run `panel-ask memo-check <dir>` before reporting:

- **Question** (verbatim) and **Recommendation**
- **Confidence**, and why (not a count of seats)
- **Verified facts** that shaped it, and refuted claims
- **Cruxes**: how each resolved, and who held out
- **Minority reports**: quoted from the seats' final-position statements, with the condition under which they would be
  right. One substantiated objection can outweigh three endorsements; say so when it does
- **Changes of mind**, with the reason given; flag any that cited no new argument or evidence, and any that followed a
  coverage note or crux wording of yours ("moderator-prompted")
- **Family splits**: if a split falls along Claude vs GPT lines, say so (a signal, not noise), and what each side relied
  on; describe partial ones too (one family united, the other split)
- **Cheapest next test** for each open crux; questions only the user can decide
- **Moderator's view**, labelled as yours, including where you disagree with the panel
- **Provenance**: seats and models, the label key, rounds, failures or missing seats, flags from `status.tsv`
  (length, outside reads), cost (Claude seats report it, Codex seats are priced from token usage at LiteLLM list
  prices; an "unknown" stays unknown, never zero; both are API-equivalent figures, not a subscription bill), whether
  `--web` was on, the approved context list, and links to every brief and answer

Representation check: only if your recommendation goes against most of the panel, or you paraphrase a dissent instead
of quoting it, resume that seat with one short question ("Is this your position? ≤50 words") and quote the reply
verbatim.

## 7. Follow-ups and partial use

- A clarification of the same decision: continue the same panel as the next round.
- A new or related decision (different options or criteria): a new panel directory, fresh sessions and a new context
  confirmation. Carry over only verified facts and the user's decisions, not the earlier recommendations.
- Round 1 only (e.g. the user wants independent scores): the packet and confirmation rules still apply; report the
  answers side by side with cost.

## Asymmetries (stated, not hidden)

- Isolation is close but not identical: Claude seats have only Read/Grep/Glob, limited to the workspace; Codex seats
  have a shell under a Codex permission profile that can read system files and the workspace and nothing else, with
  their own CODEX_HOME (no AGENTS.md, skills, memories or config). If a Codex version cannot run the profile,
  `panel-ask` falls back to the basic read-only sandbox (which can read any file), marks `sandbox=basic` in
  `status.tsv` and prints a warning; say so in the memo. Both families' attempts to read outside the workspace are
  flagged in `<seat>_r<N>.flags`. Claude seats still see the account's email address in their context; Codex seats
  do not.
- Cost: Claude seats report it themselves; Codex seats are priced by `panel-ask` from token counts and LiteLLM's
  catalog, so a model missing from the catalog shows "unknown".
- Seat names map to model slugs in `panel-ask`; update `SEATS` there when models change.
