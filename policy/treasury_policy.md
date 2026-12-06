# Treasury Policy

This document is the treasury close policy for outgoing USDC accounts payable. Each clause is identified by a stable id (P-1 to P-9) and may be quoted by that id.

**P-1.** Amounts that differ by at most 1.00 USDC in absolute terms are within tolerance.

**P-2.** A payment that falls short of the invoice by more than the P-1 tolerance is classified as `partial`.

**P-3.** A payment that exceeds the invoice by more than the P-1 tolerance is classified as `overpayment`.

**P-4.** A second payment to the same vendor for the same amount within 10 days, or a payment that reuses a prior remittance reference, is classified as `duplicate`.

**P-5.** If the invoice `chain` differs from the observed payment `chain_id`, the case is classified as `chain_mismatch`; this is a field mismatch only and never a claim that a payment exists on another chain.

**P-6.** A payment that left the treasury with no invoice on file is classified as `missing_invoice`.

**P-7.** A clean match at or below 10,000 USDC is auto-drafted without approval.

**P-8.** Any exception, or any entry above 10,000 USDC, requires approval.

**P-9.** Amounts are carried as integer raw units internally, and are rounded half-up to 2 decimal places for display only.
