# The one change between the two committed result files

- Before: `eval/results/before_20261209T062152Z.json` — `ENABLE_DAMAGE_EXTENSION=0`
- After:  `eval/results/after_20261209T062148Z.json`  — `ENABLE_DAMAGE_EXTENSION=1`

**Change:** enable RP-3.2 §2.6 — damaged/faulty items delivered **31–45 days** ago are eligible
when the email has an image attachment (`DAMAGE_EXCEPTION`). The exception changes only the
window; quantity, prior-refund subtraction and the `$150` authority line still apply.

**Effect:** 30/33 → 33/33. The three cases that flip are
`L-T001` (40 days, photo, $210), `P-P01` (40 days, photo, $64) and authored `N7`
(45 days, photo, $310). All were wrongly `REJECT/OUT_OF_WINDOW` before and are correctly
`PEND`/`PROCEED` after. Negatives improve 12/13 → 13/13.

Reproduce:

```bash
python -m eval.runner --tag before --no-damage-extension
python -m eval.runner --tag after
```
