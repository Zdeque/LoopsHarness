# Project Core — The Innermost Ring

- **Project:** `<project name>`
- **Written At:** `YYYY-MM-DD`
- **Approved By:** `<human name>`
- **Last Revised:** `YYYY-MM-DD`

<!-- This file is the project's innermost ring. It is written once, revised rarely, and read by every agent — the single exception to stage input isolation. The human owns it: agents never edit it except as the human's typist, at the human's direction. Machine-readable companion: .loops/core.json — the two are written together and must say the same thing. -->

## 1. What This Project Is About

<!-- One paragraph, plain language. Identity, not a feature list. If a stranger read only this, they should know what the project *is*. -->

## 2. What It Solves

<!-- The pain or absence that justifies this project's existence. For whom. What stays broken if this project does not exist. -->

## 3. The Innermost Core

<!-- The irreducible essence. Apply the stripping test: cut everything — features, polish, platforms, scale — and ask at each cut: is the project still itself? What survives every cut is the core. Write only what survives. -->

**What survives every cut:**

## 4. Inspirations — With the Why

<!-- A reference without its why is decoration. For each inspiration: what it is, why it inspires this project — why this one and not its obvious alternative — what to take from it, and what to leave behind. Copy the block per inspiration. Delete this comment when filled. -->

### Inspiration 1: `<name>`
- **What it is:** 
- **Why it inspires:** 
- **What to take:** 
- **What to leave behind:** 

### Inspiration 2: `<name>`
- **What it is:** 
- **Why it inspires:** 
- **What to take:** 
- **What to leave behind:** 

## 5. Anti-Inspirations

<!-- What this project refuses to become, and why. Negative space is design. -->

- **Refuses:**  — *because:* 

## 6. Revision

The human may revise the core at any time — it is theirs. Agents never revise it on their own. Revise `.loops/core.json`, then run `python .loops/loops.py core --render-md --approved-by "<your name>"` to stamp the approval and regenerate this file from it. Never hand-edit this file: it is a deterministic render, and hand edits fail `core --check`. When it changes, the human mentions it in the next loop's seed, so no agent works from a stale ring.
