# ADR 0001: Scope and numeric units

- **Status:** Accepted — v0.1 decision
- **Applies to:** v0.1 and later
- **Supersedes:** none
- **Related:** [ADR 0003](0003-journal-and-snapshots.md), [canonical book document v1](../contracts/canonical-book-v1.md)

## Context

The acceptance case ends with exact money: two fills of 300 lots at 11,000 ticks, a buyer
turnover of USD 66,000, utilization of 82.5 % and exactly one 80 % warning. The same numbers must
be produced by the engine, by a Java test oracle, by an independent Python oracle and by the
verifier, and the book state must be comparable through a single hash.

Two failure modes were unacceptable in that setting. A decimal or floating-point representation
makes equality depend on scale, rounding mode and library version, so two correct-looking
implementations can disagree in the last digit. A quantity or price expressed in base currency
units admits values that the venue cannot represent, and forces a rounding decision at the API
boundary that clients would have to replicate.

The certified failure domain is one Linux host, one book and one synthetic currency pair.
Complete host loss, multi-site availability, live exchange connectivity and cross-currency
netting are explicitly outside this design.

## Decision

**One book.** The venue supports a single EUR/USD book with good-till-cancelled limit orders and
explicit cancellation. The pair `(book_id, session_id)` forms an immutable stream namespace; the
session and book identifiers prefix every business identifier.

**Integer units.** Persist integer price ticks and integer quantity lots:

| Quantity | Unit | Representation |
| --- | --- | --- |
| Price | 0.0001 USD per EUR | `price_ticks` |
| Size | 100 EUR | `quantity_lots` |
| Notional | USD cent | `usd_cents = price_ticks × quantity_lots` |

The notional identity is exact because one lot at one tick is 0.0001 USD × 100 EUR = 0.01 USD =
one cent. Therefore ticks multiplied by lots is cents, with no division. For the acceptance case,
11,000 × 300 = 3,300,000 cents = USD 33,000 per fill, and two fills give 6,600,000 cents =
USD 66,000.

**Integer domain only.** Prices and quantities are positive integers. The API validates bounds
and grid alignment, rejects non-positive values and out-of-range amounts, and never converts
through a floating-point type. Utilization and other ratios are integer basis points, computed
as `turnover_cents × 10_000 / limit_cents`; 6,600,000 × 10,000 / 8,000,000 = 8,250 bps.

**Wide intermediates.** Products, sums and threshold comparisons are computed with checked
64-bit intermediates, and overflow is a rejected operation rather than a wrapped value. The
threshold rule multiplies both sides by 100, so a limit of 8,000,000 cents already produces
800,000,000 — beyond 32-bit range — before the turnover is anywhere near it.

**One formula everywhere.** The fill, the turnover increment and the threshold comparison use the
same integer product. No component recomputes money from a different representation, and no
component rounds.

## Alternatives considered

- **Decimal money (`BigDecimal`, scale 4 or 8).** Rejected. It introduces a scale and rounding
  mode into the contract, makes the canonical hash sensitive to representation rather than to
  value, and permits values that the venue's integer grid cannot express.
- **Floating point (`double`) for prices or turnover.** Rejected. Binary fractions cannot
  represent 0.0001 exactly, and equality checks across implementations would be unreliable.
- **Quantities in EUR base units.** Rejected. It pushes lot alignment into the client and makes
  off-grid values representable in storage, which the bounds rule forbids.
- **Decimal strings on the wire.** Rejected. Strings invite locale and formatting differences and
  duplicate the validation that the gateway and domain must perform anyway.
- **Multiple books and currencies from the start.** Rejected. Netting and multi-currency limits
  are a separate design exercise and would multiply the acceptance surface without improving the
  demonstration.

## Consequences

- The gateway and the domain share one integer validation rule; an off-grid value is rejected
  with a stable reason (`INVALID_PRICE_TICKS`, `INVALID_QUANTITY_LOTS`) rather than rounded.
- The canonical book document contains only integers and ASCII identifiers, so byte-identical
  serialization across languages is achievable and the hash comparison is meaningful.
- Bound checks and overflow checks are required, not optional hardening: a checked product that
  overflows must reject the command.
- Reporting is expressed in cents and basis points. A percentage is a presentation of an integer
  ratio, never the stored value.
- Adding a currency, a book, a fractional lot or a new order type is a scope change that requires
  a new ADR, a new canonical document version and new fixtures.

## Verification

- Fixture arithmetic: both committed fixtures assert 6,600,000 cents, 8,250 bps, one 80 % alert
  and zero 100 % alerts; a recomputation from raw command fields must reproduce them.
- Property tests: for positive ticks and lots within bounds, `price_ticks × quantity_lots` never
  overflows silently, and a value outside the bound is rejected with the stable reason.
- Hash equality: engine, Java oracle, Python oracle and verifier serialize the same logical state
  and produce the same 64-character hash.
- Negative controls: removing F2 reports USD 33,000; counting F2 twice reports USD 99,000; both
  exit nonzero. Swapping sellers fails on identity while the aggregate still sums to USD 66,000.
- Failure drills F01, F02 and F10 compare hashes across replay with and without a snapshot.

## How we would justify changing this

A change to a unit, a conversion, the permitted grid, the order types or the book scope requires
a new ADR. The new record would have to state the new unit and its exact conversion, the
migration for existing fixtures and journal records, the new canonical document version, and the
verification that proves the old and new representations agree on every retained fixture. The
old fixtures would remain committed as historical evidence; they would not be rewritten.

A change that only adds a validated bound, without changing a unit or a formula, is an
implementation correction and does not need a new ADR, provided the fixtures still pass and the
rejection reason is recorded.
