# Bookstore Orders (`sample_repo`)

A small order-management application used as the **intentionally buggy investigation target** for
`codebase-investigator-agent`. Do not fix its bugs while developing the agent core; doing so breaks
the fixture and its evaluation cases.

## Run tests

From the project root:

```powershell
uv run pytest -c sample_repo/pytest.ini sample_repo/tests
```

From inside `sample_repo/`:

```powershell
python -m pytest
```

Some tests fail by design after the seeded bugs were introduced. The authoritative list of causes
and fixes lives in `docs/bug_catalog.md` at the project root, outside this directory and outside the
agent's tool sandbox.

## Domain rules

- Money uses `Decimal` with 2 decimal places, rounded `ROUND_HALF_UP` for each calculated component
  (discount, shipping, tax, total).
- An item has `unit_price >= 0`, `quantity` in `1..99`, and category `book`, `stationery`, or
  `digital`.
- **Discounts never stack.** Only the larger of the tier discount and the coupon discount applies.
  - Tier: `standard` = 0%; `plus` = 5% of discountable merchandise when order subtotal is at least
    40.00; `vip` = 10% of discountable merchandise.
  - Digital items (`category == "digital"`) are excluded from percentage discounts (both tier and
    `WELCOME10`).
  - `WELCOME10`: 10% of discountable merchandise, capped at 25.00.
  - `BOOKS5`: fixed 5.00 off when order subtotal is at least 50.00.
  - Unknown coupons are ignored.
- **Shipping** base fee by region: `hanoi` 4.50, `hcmc` 5.50, `other` 8.00, `pickup` 0.00.
  - The base fee is waived when the discounted merchandise subtotal (after discount, before
    shipping) is at least 75.00.
  - Express adds 6.00; express is not charged for `pickup`.
- **Tax** is applied to the discounted merchandise subtotal only (not shipping): 8% for `hanoi` and
  `hcmc`, 10% for `other`, 0% for `pickup`.
- **Order lifecycle:** `DRAFT -> CONFIRMED` (`place_order`), `CONFIRMED -> SHIPPED` (`ship_order`);
  `DRAFT` or `CONFIRMED -> CANCELLED` (`cancel_order`). Any other transition raises
  `InvalidOrderTransition`.
- Looking up a missing order raises `OrderNotFound`.

## Layout

- `orders/money.py`, `orders/models.py`: value types and money rounding.
- `orders/discounts.py`, `orders/shipping.py`, `orders/tax.py`, `orders/pricing.py`: pricing rules.
- `orders/validators.py`, `orders/repository.py`, `orders/service.py`: validation, storage, and
  order lifecycle.
- `tests/`: behavior tests describing the rules above.
