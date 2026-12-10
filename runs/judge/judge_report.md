# Explanation judge: `gpt-5.4-2026-03-05`

178 exception explanations judged (0 failed) from: runs/eval/A/run-1/predictions.jsonl, runs/eval/B/run-1/predictions.jsonl, runs/eval/C/run-1/predictions.jsonl

| arm | n | evidence | clause | faithful |
|---|---|---|---|---|
| A | 79 | 4.20 | 1.81 | 3.97 |
| B | 74 | 2.59 | 2.62 | 2.28 |
| C | 25 | 3.40 | 4.04 | 3.84 |
| all | 178 | 3.42 | 2.46 | 3.25 |

## Agreement with blinded hand labels

Not yet labelled: run `python -m eval.judge sample`, fill in the sheet, then `agree`.

Caveat (self-preference): The judge (gpt-5.4-2026-03-05) and the system under test (gpt-6-luna) are different, dated ids, so this is not a model judging its own output. They come from the same provider and likely share training data and style, so some self-preference bias may remain; approach A's template explanations are judged alongside as a model-free baseline, and the hand-label agreement is the check on the judge.
