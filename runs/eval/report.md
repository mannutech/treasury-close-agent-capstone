# Evaluation report

Runs per arm: 3. Every cell is median with min-to-max range over the runs; integer efficiency figures use the lower median.

Inputs sha256: `ec83de8bf8515e83ac2cc26a800aeae0c80e0191da5580c2bf8c3b8f95e28d71`

The headline is the abstain slice: the pre-registered claim is B beats A there with the wrong-entry rate no worse. Overall figures are description, not the claim.

## Arms

| arm | model | runs | models returned | predictions identical across runs | note |
|---|---|---|---|---|---|
| A | - | 3/3 | - | True | rules only, no model |
| B | gpt-6-luna | 3/3 | gpt-6-luna | False | rules plus one bounded agent on the abstentions |
| C | gpt-6-luna | 3/3 | gpt-6-luna | False | one prompt, no tools, the redacted source bundle |

## Headline: the abstain slice

Key metrics:

| metric | A | B | C |
|---|---|---|---|
| exact_link.accuracy | 0.000 [0.000-0.000] | 0.073 [0.073-0.073] | 0.585 [0.415-0.854] |
| classification.macro_f1 | 0.000 [0.000-0.000] | 0.500 [0.333-0.500] | 0.253 [0.114-0.259] |
| coverage.coverage_rate | 0.000 [0.000-0.000] | 0.073 [0.073-0.098] | 0.976 [0.805-1.000] |
| wrong_entry.wrong_entry_rate | n/a | 0.000 [0.000-0.000] | 0.075 [0.073-0.091] |
| wrong_entry.unflagged_wrong | 0 [0-0] | 0 [0-0] | 3 [2-3] |
| evidence_validity.valid_rate | n/a | 1.000 [0.750-1.000] | 0.610 [0.455-0.650] |

<details><summary>Every metric</summary>

| metric | A | B | C |
|---|---|---|---|
| classification.macro_f1 | 0.000 [0.000-0.000] | 0.500 [0.333-0.500] | 0.253 [0.114-0.259] |
| classification.macro_f1_classes_counted | 2 [2-2] | 2 [2-3] | 3 [3-5] |
| classification.per_class.chain_mismatch.f1 | n/a | n/a | n/a |
| classification.per_class.chain_mismatch.precision | n/a | n/a | n/a |
| classification.per_class.chain_mismatch.predicted | 0 [0-0] | 0 [0-0] | 0 [0-0] |
| classification.per_class.chain_mismatch.recall | n/a | n/a | n/a |
| classification.per_class.chain_mismatch.support | 0 [0-0] | 0 [0-0] | 0 [0-0] |
| classification.per_class.chain_mismatch.tp | 0 [0-0] | 0 [0-0] | 0 [0-0] |
| classification.per_class.duplicate.f1 | n/a | 0.000 [0.000-0.000] (1/3 defined) | 0.000 [0.000-0.000] |
| classification.per_class.duplicate.precision | n/a | 0.000 [0.000-0.000] (1/3 defined) | 0.000 [0.000-0.000] |
| classification.per_class.duplicate.predicted | 0 [0-0] | 0 [0-1] | 12 [11-13] |
| classification.per_class.duplicate.recall | n/a | n/a | n/a |
| classification.per_class.duplicate.support | 0 [0-0] | 0 [0-0] | 0 [0-0] |
| classification.per_class.duplicate.tp | 0 [0-0] | 0 [0-0] | 0 [0-0] |
| classification.per_class.matched.f1 | 0.000 [0.000-0.000] | 0.000 [0.000-0.000] | 0.758 [0.571-0.776] |
| classification.per_class.matched.precision | n/a | n/a | 0.893 [0.889-0.897] |
| classification.per_class.matched.predicted | 0 [0-0] | 0 [0-0] | 28 [18-29] |
| classification.per_class.matched.recall | 0.000 [0.000-0.000] | 0.000 [0.000-0.000] | 0.658 [0.421-0.684] |
| classification.per_class.matched.support | 38 [38-38] | 38 [38-38] | 38 [38-38] |
| classification.per_class.matched.tp | 0 [0-0] | 0 [0-0] | 25 [16-26] |
| classification.per_class.missing_invoice.f1 | 0.000 [0.000-0.000] | 1.000 [1.000-1.000] | 0.000 [0.000-0.000] |
| classification.per_class.missing_invoice.precision | n/a | 1.000 [1.000-1.000] | n/a |
| classification.per_class.missing_invoice.predicted | 0 [0-0] | 3 [3-3] | 0 [0-0] |
| classification.per_class.missing_invoice.recall | 0.000 [0.000-0.000] | 1.000 [1.000-1.000] | 0.000 [0.000-0.000] |
| classification.per_class.missing_invoice.support | 3 [3-3] | 3 [3-3] | 3 [3-3] |
| classification.per_class.missing_invoice.tp | 0 [0-0] | 3 [3-3] | 0 [0-0] |
| classification.per_class.overpayment.f1 | n/a | n/a | 0.000 [0.000-0.000] (1/3 defined) |
| classification.per_class.overpayment.precision | n/a | n/a | 0.000 [0.000-0.000] (1/3 defined) |
| classification.per_class.overpayment.predicted | 0 [0-0] | 0 [0-0] | 0 [0-1] |
| classification.per_class.overpayment.recall | n/a | n/a | n/a |
| classification.per_class.overpayment.support | 0 [0-0] | 0 [0-0] | 0 [0-0] |
| classification.per_class.overpayment.tp | 0 [0-0] | 0 [0-0] | 0 [0-0] |
| classification.per_class.partial.f1 | n/a | n/a | 0.000 [0.000-0.000] (1/3 defined) |
| classification.per_class.partial.precision | n/a | n/a | 0.000 [0.000-0.000] (1/3 defined) |
| classification.per_class.partial.predicted | 0 [0-0] | 0 [0-0] | 0 [0-2] |
| classification.per_class.partial.recall | n/a | n/a | n/a |
| classification.per_class.partial.support | 0 [0-0] | 0 [0-0] | 0 [0-0] |
| classification.per_class.partial.tp | 0 [0-0] | 0 [0-0] | 0 [0-0] |
| coverage.abstained | 41 [41-41] | 38 [37-38] | 1 [0-8] |
| coverage.abstention_rate | 1.000 [1.000-1.000] | 0.927 [0.902-0.927] | 0.024 [0.000-0.195] |
| coverage.coverage_rate | 0.000 [0.000-0.000] | 0.073 [0.073-0.098] | 0.976 [0.805-1.000] |
| coverage.decided | 0 [0-0] | 3 [3-4] | 40 [33-41] |
| coverage.missing | 0 [0-0] | 0 [0-0] | 0 [0-0] |
| coverage.missing_rate | 0.000 [0.000-0.000] | 0.000 [0.000-0.000] | 0.000 [0.000-0.000] |
| evidence_validity.claims | 0 [0-0] | 3 [3-4] | 40 [33-41] |
| evidence_validity.clause_valid | 0 [0-0] | 3 [3-3] | 25 [15-26] |
| evidence_validity.invoice_field_valid | 0 [0-0] | 3 [3-4] | 40 [33-41] |
| evidence_validity.tx_valid | 0 [0-0] | 3 [3-4] | 40 [33-41] |
| evidence_validity.valid | 0 [0-0] | 3 [3-3] | 25 [15-26] |
| evidence_validity.valid_rate | n/a | 1.000 [0.750-1.000] | 0.610 [0.455-0.650] |
| exact_link.accuracy | 0.000 [0.000-0.000] | 0.073 [0.073-0.073] | 0.585 [0.415-0.854] |
| exact_link.accuracy_on_decided | n/a | 1.000 [0.750-1.000] | 0.585 [0.515-0.875] |
| exact_link.correct | 0 [0-0] | 3 [3-3] | 24 [17-35] |
| exact_link.total | 41 [41-41] | 41 [41-41] | 41 [41-41] |
| wrong_entry.drafted | 0 [0-0] | 3 [3-4] | 40 [33-41] |
| wrong_entry.unflagged_wrong | 0 [0-0] | 0 [0-0] | 3 [2-3] |
| wrong_entry.unflagged_wrong_entry_rate | n/a | 0.000 [0.000-0.000] | 0.073 [0.061-0.075] |
| wrong_entry.wrong | 0 [0-0] | 0 [0-0] | 3 [3-3] |
| wrong_entry.wrong_entry_rate | n/a | 0.000 [0.000-0.000] | 0.075 [0.073-0.091] |

</details>

## Description: all payments (not the claim)

Key metrics:

| metric | A | B | C |
|---|---|---|---|
| exact_link.accuracy | 0.475 [0.475-0.475] | 0.642 [0.625-0.650] | 0.758 [0.692-0.850] |
| classification.macro_f1 | 0.561 [0.561-0.561] | 0.893 [0.868-0.904] | 0.317 [0.315-0.332] |
| coverage.coverage_rate | 0.475 [0.475-0.475] | 0.650 [0.625-0.650] | 0.983 [0.933-0.992] |
| wrong_entry.wrong_entry_rate | 0.000 [0.000-0.000] | 0.000 [0.000-0.000] | 0.050 [0.042-0.071] |
| wrong_entry.unflagged_wrong | 0 [0-0] | 0 [0-0] | 5 [2-5] |
| evidence_validity.valid_rate | 1.000 [1.000-1.000] | 1.000 [0.987-1.000] | 0.647 [0.509-0.653] |

<details><summary>Every metric</summary>

| metric | A | B | C |
|---|---|---|---|
| classification.macro_f1 | 0.561 [0.561-0.561] | 0.893 [0.868-0.904] | 0.317 [0.315-0.332] |
| classification.macro_f1_classes_counted | 6 [6-6] | 6 [6-6] | 6 [6-6] |
| classification.per_class.chain_mismatch.f1 | 0.571 [0.571-0.571] | 0.889 [0.889-0.889] | 0.571 [0.571-0.750] |
| classification.per_class.chain_mismatch.precision | 1.000 [1.000-1.000] | 1.000 [1.000-1.000] | 1.000 [1.000-1.000] |
| classification.per_class.chain_mismatch.predicted | 2 [2-2] | 4 [4-4] | 2 [2-3] |
| classification.per_class.chain_mismatch.recall | 0.400 [0.400-0.400] | 0.800 [0.800-0.800] | 0.400 [0.400-0.600] |
| classification.per_class.chain_mismatch.support | 5 [5-5] | 5 [5-5] | 5 [5-5] |
| classification.per_class.chain_mismatch.tp | 2 [2-2] | 4 [4-4] | 2 [2-3] |
| classification.per_class.duplicate.f1 | 1.000 [1.000-1.000] | 1.000 [0.941-1.000] | 0.095 [0.091-0.100] |
| classification.per_class.duplicate.precision | 1.000 [1.000-1.000] | 1.000 [0.889-1.000] | 0.077 [0.071-0.083] |
| classification.per_class.duplicate.predicted | 8 [8-8] | 8 [8-9] | 13 [12-14] |
| classification.per_class.duplicate.recall | 1.000 [1.000-1.000] | 1.000 [1.000-1.000] | 0.125 [0.125-0.125] |
| classification.per_class.duplicate.support | 8 [8-8] | 8 [8-8] | 8 [8-8] |
| classification.per_class.duplicate.tp | 8 [8-8] | 8 [8-8] | 1 [1-1] |
| classification.per_class.matched.f1 | 0.651 [0.651-0.651] | 0.702 [0.692-0.702] | 0.756 [0.658-0.772] |
| classification.per_class.matched.precision | 1.000 [1.000-1.000] | 1.000 [1.000-1.000] | 0.717 [0.716-0.787] |
| classification.per_class.matched.predicted | 41 [41-41] | 46 [45-46] | 95 [61-99] |
| classification.per_class.matched.recall | 0.482 [0.482-0.482] | 0.541 [0.529-0.541] | 0.800 [0.565-0.835] |
| classification.per_class.matched.support | 85 [85-85] | 85 [85-85] | 85 [85-85] |
| classification.per_class.matched.tp | 41 [41-41] | 46 [45-46] | 68 [48-71] |
| classification.per_class.missing_invoice.f1 | 0.571 [0.571-0.571] | 1.000 [1.000-1.000] | 0.000 [0.000-0.000] |
| classification.per_class.missing_invoice.precision | 1.000 [1.000-1.000] | 1.000 [1.000-1.000] | 0.000 [0.000-0.000] (2/3 defined) |
| classification.per_class.missing_invoice.predicted | 2 [2-2] | 5 [5-5] | 1 [0-3] |
| classification.per_class.missing_invoice.recall | 0.400 [0.400-0.400] | 1.000 [1.000-1.000] | 0.000 [0.000-0.000] |
| classification.per_class.missing_invoice.support | 5 [5-5] | 5 [5-5] | 5 [5-5] |
| classification.per_class.missing_invoice.tp | 2 [2-2] | 5 [5-5] | 0 [0-0] |
| classification.per_class.overpayment.f1 | 0.000 [0.000-0.000] | 0.833 [0.727-0.833] | 0.000 [0.000-0.167] |
| classification.per_class.overpayment.precision | n/a | 1.000 [1.000-1.000] | 0.059 [0.000-0.118] (2/3 defined) |
| classification.per_class.overpayment.predicted | 0 [0-0] | 5 [4-5] | 2 [0-17] |
| classification.per_class.overpayment.recall | 0.000 [0.000-0.000] | 0.714 [0.571-0.714] | 0.000 [0.000-0.286] |
| classification.per_class.overpayment.support | 7 [7-7] | 7 [7-7] | 7 [7-7] |
| classification.per_class.overpayment.tp | 0 [0-0] | 5 [4-5] | 0 [0-2] |
| classification.per_class.partial.f1 | 0.571 [0.571-0.571] | 1.000 [0.889-1.000] | 0.462 [0.320-0.471] |
| classification.per_class.partial.precision | 1.000 [1.000-1.000] | 1.000 [1.000-1.000] | 0.571 [0.267-1.000] |
| classification.per_class.partial.predicted | 4 [4-4] | 10 [8-10] | 7 [3-15] |
| classification.per_class.partial.recall | 0.400 [0.400-0.400] | 1.000 [0.800-1.000] | 0.400 [0.300-0.400] |
| classification.per_class.partial.support | 10 [10-10] | 10 [10-10] | 10 [10-10] |
| classification.per_class.partial.tp | 4 [4-4] | 10 [8-10] | 4 [3-4] |
| coverage.abstained | 63 [63-63] | 42 [42-45] | 2 [1-8] |
| coverage.abstention_rate | 0.525 [0.525-0.525] | 0.350 [0.350-0.375] | 0.017 [0.008-0.067] |
| coverage.coverage_rate | 0.475 [0.475-0.475] | 0.650 [0.625-0.650] | 0.983 [0.933-0.992] |
| coverage.decided | 57 [57-57] | 78 [75-78] | 118 [112-119] |
| coverage.missing | 0 [0-0] | 0 [0-0] | 0 [0-0] |
| coverage.missing_rate | 0.000 [0.000-0.000] | 0.000 [0.000-0.000] | 0.000 [0.000-0.000] |
| evidence_validity.claims | 57 [57-57] | 78 [75-78] | 118 [112-119] |
| evidence_validity.clause_valid | 57 [57-57] | 77 [75-78] | 77 [57-77] |
| evidence_validity.invoice_field_valid | 57 [57-57] | 78 [75-78] | 118 [112-119] |
| evidence_validity.tx_valid | 57 [57-57] | 78 [75-78] | 118 [112-119] |
| evidence_validity.valid | 57 [57-57] | 77 [75-78] | 77 [57-77] |
| evidence_validity.valid_rate | 1.000 [1.000-1.000] | 1.000 [0.987-1.000] | 0.647 [0.509-0.653] |
| exact_link.accuracy | 0.475 [0.475-0.475] | 0.642 [0.625-0.650] | 0.758 [0.692-0.850] |
| exact_link.accuracy_on_decided | 1.000 [1.000-1.000] | 1.000 [0.987-1.000] | 0.765 [0.741-0.864] |
| exact_link.correct | 57 [57-57] | 77 [75-78] | 91 [83-102] |
| exact_link.total | 120 [120-120] | 120 [120-120] | 120 [120-120] |
| wrong_entry.drafted | 57 [57-57] | 78 [75-78] | 118 [112-119] |
| wrong_entry.unflagged_wrong | 0 [0-0] | 0 [0-0] | 5 [2-5] |
| wrong_entry.unflagged_wrong_entry_rate | 0.000 [0.000-0.000] | 0.000 [0.000-0.000] | 0.042 [0.018-0.042] |
| wrong_entry.wrong | 0 [0-0] | 0 [0-0] | 6 [5-8] |
| wrong_entry.wrong_entry_rate | 0.000 [0.000-0.000] | 0.000 [0.000-0.000] | 0.050 [0.042-0.071] |

</details>

## Description: payments the rules can decide (not the claim)

Key metrics:

| metric | A | B | C |
|---|---|---|---|
| exact_link.accuracy | 0.722 [0.722-0.722] | 0.937 [0.911-0.949] | 0.848 [0.835-0.848] |
| classification.macro_f1 | 0.679 [0.679-0.679] | 0.950 [0.916-0.952] | 0.337 [0.336-0.368] |
| coverage.coverage_rate | 0.722 [0.722-0.722] | 0.937 [0.911-0.949] | 0.987 [0.987-1.000] |
| wrong_entry.wrong_entry_rate | 0.000 [0.000-0.000] | 0.000 [0.000-0.000] | 0.038 [0.026-0.063] |
| wrong_entry.unflagged_wrong | 0 [0-0] | 0 [0-0] | 2 [0-2] |
| evidence_validity.valid_rate | 1.000 [1.000-1.000] | 1.000 [1.000-1.000] | 0.654 [0.532-0.667] |

<details><summary>Every metric</summary>

| metric | A | B | C |
|---|---|---|---|
| classification.macro_f1 | 0.679 [0.679-0.679] | 0.950 [0.916-0.952] | 0.337 [0.336-0.368] |
| classification.macro_f1_classes_counted | 6 [6-6] | 6 [6-6] | 6 [6-6] |
| classification.per_class.chain_mismatch.f1 | 0.571 [0.571-0.571] | 0.889 [0.889-0.889] | 0.571 [0.571-0.750] |
| classification.per_class.chain_mismatch.precision | 1.000 [1.000-1.000] | 1.000 [1.000-1.000] | 1.000 [1.000-1.000] |
| classification.per_class.chain_mismatch.predicted | 2 [2-2] | 4 [4-4] | 2 [2-3] |
| classification.per_class.chain_mismatch.recall | 0.400 [0.400-0.400] | 0.800 [0.800-0.800] | 0.400 [0.400-0.600] |
| classification.per_class.chain_mismatch.support | 5 [5-5] | 5 [5-5] | 5 [5-5] |
| classification.per_class.chain_mismatch.tp | 2 [2-2] | 4 [4-4] | 2 [2-3] |
| classification.per_class.duplicate.f1 | 1.000 [1.000-1.000] | 1.000 [1.000-1.000] | 0.222 [0.222-0.222] |
| classification.per_class.duplicate.precision | 1.000 [1.000-1.000] | 1.000 [1.000-1.000] | 1.000 [1.000-1.000] |
| classification.per_class.duplicate.predicted | 8 [8-8] | 8 [8-8] | 1 [1-1] |
| classification.per_class.duplicate.recall | 1.000 [1.000-1.000] | 1.000 [1.000-1.000] | 0.125 [0.125-0.125] |
| classification.per_class.duplicate.support | 8 [8-8] | 8 [8-8] | 8 [8-8] |
| classification.per_class.duplicate.tp | 8 [8-8] | 8 [8-8] | 1 [1-1] |
| classification.per_class.matched.f1 | 0.932 [0.932-0.932] | 0.989 [0.978-0.989] | 0.754 [0.711-0.769] |
| classification.per_class.matched.precision | 1.000 [1.000-1.000] | 1.000 [1.000-1.000] | 0.643 [0.642-0.744] |
| classification.per_class.matched.predicted | 41 [41-41] | 46 [45-46] | 67 [43-70] |
| classification.per_class.matched.recall | 0.872 [0.872-0.872] | 0.979 [0.957-0.979] | 0.915 [0.681-0.957] |
| classification.per_class.matched.support | 47 [47-47] | 47 [47-47] | 47 [47-47] |
| classification.per_class.matched.tp | 41 [41-41] | 46 [45-46] | 43 [32-45] |
| classification.per_class.missing_invoice.f1 | 1.000 [1.000-1.000] | 1.000 [1.000-1.000] | 0.000 [0.000-0.000] |
| classification.per_class.missing_invoice.precision | 1.000 [1.000-1.000] | 1.000 [1.000-1.000] | 0.000 [0.000-0.000] (2/3 defined) |
| classification.per_class.missing_invoice.predicted | 2 [2-2] | 2 [2-2] | 1 [0-3] |
| classification.per_class.missing_invoice.recall | 1.000 [1.000-1.000] | 1.000 [1.000-1.000] | 0.000 [0.000-0.000] |
| classification.per_class.missing_invoice.support | 2 [2-2] | 2 [2-2] | 2 [2-2] |
| classification.per_class.missing_invoice.tp | 2 [2-2] | 2 [2-2] | 0 [0-0] |
| classification.per_class.overpayment.f1 | 0.000 [0.000-0.000] | 0.833 [0.727-0.833] | 0.000 [0.000-0.174] |
| classification.per_class.overpayment.precision | n/a | 1.000 [1.000-1.000] | 0.062 [0.000-0.125] (2/3 defined) |
| classification.per_class.overpayment.predicted | 0 [0-0] | 5 [4-5] | 2 [0-16] |
| classification.per_class.overpayment.recall | 0.000 [0.000-0.000] | 0.714 [0.571-0.714] | 0.000 [0.000-0.286] |
| classification.per_class.overpayment.support | 7 [7-7] | 7 [7-7] | 7 [7-7] |
| classification.per_class.overpayment.tp | 0 [0-0] | 5 [4-5] | 0 [0-2] |
| classification.per_class.partial.f1 | 0.571 [0.571-0.571] | 1.000 [0.889-1.000] | 0.462 [0.348-0.471] |
| classification.per_class.partial.precision | 1.000 [1.000-1.000] | 1.000 [1.000-1.000] | 0.571 [0.308-1.000] |
| classification.per_class.partial.predicted | 4 [4-4] | 10 [8-10] | 7 [3-13] |
| classification.per_class.partial.recall | 0.400 [0.400-0.400] | 1.000 [0.800-1.000] | 0.400 [0.300-0.400] |
| classification.per_class.partial.support | 10 [10-10] | 10 [10-10] | 10 [10-10] |
| classification.per_class.partial.tp | 4 [4-4] | 10 [8-10] | 4 [3-4] |
| coverage.abstained | 22 [22-22] | 5 [4-7] | 1 [0-1] |
| coverage.abstention_rate | 0.278 [0.278-0.278] | 0.063 [0.051-0.089] | 0.013 [0.000-0.013] |
| coverage.coverage_rate | 0.722 [0.722-0.722] | 0.937 [0.911-0.949] | 0.987 [0.987-1.000] |
| coverage.decided | 57 [57-57] | 74 [72-75] | 78 [78-79] |
| coverage.missing | 0 [0-0] | 0 [0-0] | 0 [0-0] |
| coverage.missing_rate | 0.000 [0.000-0.000] | 0.000 [0.000-0.000] | 0.000 [0.000-0.000] |
| evidence_validity.claims | 57 [57-57] | 74 [72-75] | 78 [78-79] |
| evidence_validity.clause_valid | 57 [57-57] | 74 [72-75] | 51 [42-52] |
| evidence_validity.invoice_field_valid | 57 [57-57] | 74 [72-75] | 78 [78-79] |
| evidence_validity.tx_valid | 57 [57-57] | 74 [72-75] | 78 [78-79] |
| evidence_validity.valid | 57 [57-57] | 74 [72-75] | 51 [42-52] |
| evidence_validity.valid_rate | 1.000 [1.000-1.000] | 1.000 [1.000-1.000] | 0.654 [0.532-0.667] |
| exact_link.accuracy | 0.722 [0.722-0.722] | 0.937 [0.911-0.949] | 0.848 [0.835-0.848] |
| exact_link.accuracy_on_decided | 1.000 [1.000-1.000] | 1.000 [1.000-1.000] | 0.859 [0.835-0.859] |
| exact_link.correct | 57 [57-57] | 74 [72-75] | 67 [66-67] |
| exact_link.total | 79 [79-79] | 79 [79-79] | 79 [79-79] |
| wrong_entry.drafted | 57 [57-57] | 74 [72-75] | 78 [78-79] |
| wrong_entry.unflagged_wrong | 0 [0-0] | 0 [0-0] | 2 [0-2] |
| wrong_entry.unflagged_wrong_entry_rate | 0.000 [0.000-0.000] | 0.000 [0.000-0.000] | 0.026 [0.000-0.026] |
| wrong_entry.wrong | 0 [0-0] | 0 [0-0] | 3 [2-5] |
| wrong_entry.wrong_entry_rate | 0.000 [0.000-0.000] | 0.000 [0.000-0.000] | 0.038 [0.026-0.063] |

</details>

## Efficiency, per run (cost, tokens, calls, latency)

| metric | A | B | C |
|---|---|---|---|
| prompt_tokens | 0 [0-0] | 981933 [922810-1017586] | 57813 [57813-57813] |
| completion_tokens | 0 [0-0] | 43124 [41118-43510] | 19090 [18465-19136] |
| reasoning_tokens | 0 [0-0] | 0 [0-0] | 0 [0-0] |
| cached_tokens | 0 [0-0] | 786936 [760599-790542] | 57810 [57810-57810] |
| total_tokens | 0 [0-0] | 1025443 [963928-1060710] | 76903 [76278-76949] |
| cost_pico_usd | $0.000000 [$0.000000-$0.000000] | unpriced | unpriced |
| model_calls | 0 [0-0] | 273 [260-274] | 1 [1-1] |
| tool_calls | 0 [0-0] | 753 [728-754] | 0 [0-0] |
| latency_ms_p50 | n/a | 8919 [8622-9783] | 98422 [97911-134526] |
| latency_ms_p95 | n/a | 36490 [26590-53629] | 98422 [97911-134526] |

Cost is integer pico-USD summed from integer prices, shown in USD. "unpriced" means no price was given for that model; it is never shown as zero. Approach A calls no model, so its cost is zero.

