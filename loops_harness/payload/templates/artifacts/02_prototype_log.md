# Prototype Log — Fail-Fast Exploration

- **Loop:** `loop_01`
- **Selected Scope Option:** `Option X` <!-- From .loops/artifacts/01_sinais.md -->
- **Sandbox Directory:** `.loops/prototypes/loop_01/`
- **Current Round:** `1`
- **Prototype Status:** `IN_PROGRESS` <!-- IN_PROGRESS | AWAITING_HUMAN | LOCKED | PIVOTED -->

---

## 1. Fail-Fast Hypothesis & Sandbox Rules
<!-- Anchored to the "Primary Unknown to Test in Prototype" from `01_sinais.md`. -->

- **Primary Unknown Being Tested:** 
- **Disposable Code Rule:** All files live strictly inside `.loops/prototypes/loop_01/`. Zero production files, dependencies, or configs in the main repository may be altered during this stage.

---

## 2. Prototype Variants Built (Round 1)
<!-- The `prototyper` builds 2 to 3 lightweight, runnable variations (mockups, interactive HTML/CSS flows, CLI stubs, or API mocks) so the human can compare trade-offs firsthand. -->

### Variant A: `<Short Variant Name>`
- **Entrypoint / Path:** `.loops/prototypes/loop_01/variant_a/`
- **How to Run / Preview:** (e.g., `python -m http.server 8080 -d .loops/prototypes/loop_01/variant_a`)
- **Visual / Output Proof:** (e.g., `.loops/prototypes/loop_01/screenshots/variant_a_desktop.png`)
- **Core Idea Tested:** 
- **Observed Strengths:** 
- **Observed Friction / Failure Modes:** 

### Variant B: `<Short Variant Name>`
- **Entrypoint / Path:** `.loops/prototypes/loop_01/variant_b/`
- **How to Run / Preview:** 
- **Visual / Output Proof:** 
- **Core Idea Tested:** 
- **Observed Strengths:** 
- **Observed Friction / Failure Modes:** 

### Variant C (Optional): `<Short Variant Name>`
- **Entrypoint / Path:** `.loops/prototypes/loop_01/variant_c/`
- **How to Run / Preview:** 
- **Visual / Output Proof:** 
- **Core Idea Tested:** 
- **Observed Strengths:** 
- **Observed Friction / Failure Modes:** 

### Prototyper Recommendation
- **Recommended Variant:** `PENDING` <!-- e.g. `Variant B` -->

---

## 3. Iteration History (`refine` / `pivot` Log)
<!-- Appended automatically across rounds whenever the human runs `proto --action refine` or `proto --action pivot`. -->

| Round | Trigger | Human Notes / Direction | Changes Made by `prototyper` | Timestamp |
| :--- | :--- | :--- | :--- | :--- |
| `1` | `INITIAL` | Scope option selected in `01_sinais.md` | Built initial variants A and B in `.loops/prototypes/loop_01/` | `YYYY-MM-DDTHH:MM:SSZ` |

---

## 4. Validated Learnings (Carry-Over to `SPEC`)
<!-- Factual conclusions discovered during prototyping that must shape `03_intent.md` and `04_spec.md`. -->

- **What Worked (Keep in Spec):**
  - 
- **What Failed Fast (Explicitly Exclude from v1 Spec):**
  - 

---

## 5. Human Prototype Decision (Required to Unlock `SPEC`)
<!-- Populated by `python .loops/loops.py proto --action <refine|pivot|lock> --notes "..."` -->

- **Decision:** `PENDING` <!-- PENDING | REFINE | PIVOT | LOCKED -->
- **Winning Variant:** `PENDING` <!-- e.g., Variant B -->
- **Human Steering Notes:** 
- **Approved By:** `PENDING`
- **Locked At:** `PENDING`