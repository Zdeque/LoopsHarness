# Prumo Writing Style for Worker Artifacts

Artifacts are read by a human who must make a decision and by later workers who must act on them. Write so both can do that quickly.

## Rules

1. State facts with their source: a file path, a command and its exit code, a URL, or a dated measurement. If you did not check something, say so plainly ("not verified").
2. Prefer numbers and names over adjectives. "p95 latency 180 ms on 2026-12-01 (k6 run)" beats "fast". "3 files, 120 lines" beats "small".
3. One idea per sentence. Short sentences. No filler openers ("It is worth noting that", "In today's world", "Let's dive in").
4. Do not inflate stakes or certainty. No "game-changer", "revolutionary", "critical" unless something actually breaks without it.
5. Do not pad lists. Two real items beat four invented ones. Do not force groups of three.
6. Use plain verbs: "use", "build", "remove", "check". Not "leverage", "harness", "streamline", "empower", "unlock", "elevate".
7. Keep the template's structure. Fill fields; do not add decorative headings, emoji, or closing summaries that repeat the content.
8. Use the em dash sparingly. A comma, colon, or period usually reads better.

## Words and patterns that trigger a warning on `advance`

delve, leverage, seamless, seamlessly, robust, streamline, empower, unlock, elevate, tapestry, testament, pivotal, game-changer, cutting-edge, revolutionary, transformative, holistic, synergy, paradigm, landscape, realm, navigate the, in today's, it's worth noting, it is worth noting, needless to say, at the end of the day, quietly, deeply, truly, arguably, furthermore, moreover, ultimately, not just, more than just.

These warnings never block a stage. Subjective words inside `04_spec.md` acceptance criteria are different: they block, because an acceptance criterion must be checkable as PASS or FAIL.
