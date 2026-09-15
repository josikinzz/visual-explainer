---
name: dossier
description: Turn the plan in context into one self-contained HTML dossier — spec, tracer-bullet tickets with blocking edges, and a ready-for-agent brief per ticket — in a single pass with no interview
---
Load the html-craft skill, then turn the plan in context (or the file or issue named in `$@`) into a **dossier**: one self-contained HTML page carrying the spec, the tickets, and a brief per ticket. The page is the artifact — the tracker-publish steps in the source skills are skipped.

**One pass.** The source skills each pause to interview (seams, ticket granularity, blocking edges). Here the page is the interview: every fork lands on the page as a handle the user can flip. Pick the recommended option, mark it as a guess under **Open Forks**, and keep going.

**Read first**, every run — the rules live there; this command only sequences them:

- `~/.claude/skills/to-spec/SKILL.md` — the spec template and its rules.
- `~/.claude/skills/to-tickets/SKILL.md` — vertical-slice rules, blocking edges, expand–contract for wide refactors, the issue template.
- `~/.claude/skills/triage/AGENT-BRIEF.md` — the Agent Brief template and durability rules.
- The skill's Workflow plus `../references/structures.md`, `../references/mermaid.md`, and `../references/tool-patterns.md` (for the ledger's export).

**Steps**

1. **Spec.** Synthesize the plan into the to-spec template. Seams: highest existing seam, ideal count one; record the choice under Testing Decisions. *Done when* every template section holds real content or is dropped as not applicable.

2. **Tickets.** Cut the spec into tracer bullets per to-tickets; prefactors first; wide refactors sequenced expand–contract. Number from `01` in dependency order. *Done when* every ticket names its blockers (or "None — can start immediately"), fits one fresh context window, and is demoable alone.

3. **Triage.** Each ticket carries one category role (`bug` / `enhancement`), state `ready-for-agent`, and an Agent Brief per AGENT-BRIEF.md. A ticket whose acceptance criteria cannot be made checkable goes `ready-for-human` with the reason stated. *Done when* every ticket has all three.

4. **Page.** Run the skill Workflow end to end. Structure, in order: header → spec → dependency graph (Mermaid, blockers as edges) → ticket ledger (category, state, blockers, a status the user can correct, and an export that returns the approved tickets as markdown, one file per ticket in to-tickets' local template) → one brief section per ticket → Open Forks → provenance stamp. *Done when* both check scripts pass.

Write to `~/.agent/diagrams/<feature-slug>-dossier.html`, open in the browser, and tell the user the path, the ticket count, the frontier (tickets with no blockers), and the open forks. The page carries everything else.

$@
