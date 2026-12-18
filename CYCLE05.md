# HR-SRS-C05 · Mobile financial operations

Apply migration 0010 with sales stopped and tills closed. Pair with staff cycle-05-mobile-finance.
No historical postings are synthesized. Reconcile pre-existing stock, open receivables, supplier
balances, cash and owner capital before relying on account totals. Reconcile freight_due,
supplier_funds and clearing separately. The report shows movement since cutover, by posting date.
Owner drawings and cash transfers do not reduce operating profit. Damaged returns are isolated
from sellable stock. Refunds reduce outstanding debt first. Cash differences await review in clearing.

All endpoints POST /api/v1/finance/{action} with authenticated JSON. Use a fresh UUID Idempotency-Key
per mutation, retaining it and the same payload for uncertain retries. See shop/finance.py and
shop/test_finance.py for request examples. Only manager sets policy, staff delegation (expiry
and per-invoice cap), customer exposure limits, owner drawings or damaged-return review.
Finance grant controls report/expense. Returns grant controls receipt lookup and reversal.
Exchange also needs sale. Credit checkout needs sale, credit and a current delegation or manager.
Collections and aging require credit. Do not send customer identifiers in URLs.

T05-01..03 Finance.test_return_window_and_damage and test_exchange.
T05-04 test_authority. T05-05 test_replay_and_offset and ParallelCollection.test_two_cashiers.
T05-06..07 test_profit_and_drawings. Run makemigrations --check --dry-run and manage.py test
on PostgreSQL before merge. Check Android offline timeout/replay, schedule alerts and receipt printing.
