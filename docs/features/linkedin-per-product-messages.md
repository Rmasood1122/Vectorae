# One connection, two products

GAP-LI-12. Branch `claude/loving-edison-4jtq6p`. Not merged, not deployed.

## The defect

`linkedin_network_messages` carried
`UniqueConstraint("user_id", "connection_id", name="uq_linkedin_msg_user_conn")`
while `product_id` sat beside it as a **NOT NULL column outside the key**.
`network_messages.draft` matched it: the existing-row lookup filtered on
`user_id` and `connection_id` and named no product.

Two consequences, both reachable with one connection and two products:

1. Once a message about product A was **sent or queued**, drafting about
   product B answered `409 "This message was already sent or is queued."` —
   for ever, for every other product that user sells. The refusal names the
   wrong product and reads like a per-person rule.
2. Before that, drafting about B **silently rewrote A's row in place**
   (`existing.product_id, existing.text = product.id, text`), so A's text was
   gone with no error anywhere.

A LinkedIn connection is a **person, not a campaign**. Messaging someone once
about SEO does not mean you may never message them about anything else, and
volume is limited by `linkedin_tasks.HARD_CAPS` (20 connection notes, 50
messages a day) — not by a unique constraint that happens to omit a column.

## The fix

- Migration `0140_linkedin_msg_product_key`: the key becomes
  `(user_id, connection_id, product_id)`, named
  `uq_linkedin_msg_user_conn_product`.
- `network_messages.draft` scopes its lookup by `product_id`.
- `app/db/models.py` changes in the same diff (`check_doc_sync`'s
  `migration_model` rule is hard).

`batch_alter_table` is used because SQLite cannot drop a constraint in place
and the offline suite is SQLite (R-G6). `naming_convention` is passed so the
batch copy can resolve the old constraint by name on SQLite, which records
none.

### The downgrade deletes rows, on purpose

Narrowing the key back can collide: any user who, after the upgrade, holds two
rows for one connection under different products breaks the old constraint. So
`downgrade()` deletes the extras, keeping the **oldest** per
`(user_id, connection_id)` — the row that existed before this migration, and
the only one the old schema could represent. Ordering is
`created_at`, then `id` as a tiebreak, in a correlated `EXISTS` rather than a
`MIN()` beside a bare `id`, which is invalid on PostgreSQL.

## Evidence

```
python3 -m pytest tests/test_network_messages_per_product.py \
  tests/test_network_messages.py tests/test_network_messages_guards.py -q
```
23 passed, the sealed `test_network_messages_guards.py` included, unmodified.
Of the five new tests, **3 were red before the fix** (the clobber, the 409 and
the separate-rows case) and 2 were green throughout — they pin the behaviour
that must NOT change: one row per `(connection, product)`, and the same
product still refused once sent.

The migration was run **up, down and up** in isolation against a table built
with the pre-migration DDL (CI's sequence for one revision):

```
UP   ok | rows: 1
     second product inserted OK (was impossible before): 2 rows
     duplicate (user,conn,product) still refused: key enforced
DOWN ok | rows kept: 1 | oldest survived: True
UP   ok (second time) | rows: 1
```

The duplicate check matters: it proves the new key is **enforced**, not merely
that the old one was dropped.

## Open

- **Not run against PostgreSQL.** No Docker daemon and no local Postgres in
  this environment, and migration `0008_m8c2` fails on SQLite (pre-existing,
  far below this revision), so the full chain could not be replayed here. CI's
  `verify-backend-postgres` runs `upgrade head` / `downgrade -1` /
  `upgrade head` and is the real proof. The isolated run above used no foreign
  keys, so referential behaviour under the batch copy is unexercised (R-G6).
- No existing deployment is known to hold rows that the downgrade would
  delete, because before the upgrade the schema could not hold them. A
  database that has run the upgrade and then drafted a second product **will**
  lose those rows on a downgrade; that is stated rather than silently avoided.
- `tests/test_network_messages_per_product.py` is **not sealed**
  (GAP-GATE-06).

## The test this broke, and why (M-56)

`tests/test_network_messages_migration.py` replayed migration **0070 alone**
against the live model, so adding `0140` made it compare a partial schema
against the full one: the replay produced `uq_linkedin_msg_user_conn` while
the model declared `uq_linkedin_msg_user_conn_product`. That is MEMORY.md
**M-56** exactly -- the same shape that broke
`tests/test_business_dataset_migration.py` when `0115` was added.

Fixed the same way the repository already fixes it: a `FOLLOW_UPS` tuple of
every later migration that touches the table, replayed after `0070`, plus
`test_no_follow_up_migration_is_missing`, which fails naming the file to add.

Two differences from the reference implementation, both deliberate:

* **The whole migration file is scanned, not the body after `def upgrade`.**
  `0140` names the table in a module-level `_TABLE` constant, so a body-only
  scan -- which is what `tests/test_business_dataset_migration.py` does --
  finds nothing and the guard silently guards nothing. Proven by sabotage:
  with the body-only scan, emptying `FOLLOW_UPS` left the guard green.
* **`test_one_message_per_connection` was inverted, not deleted.** It asserted
  `("connection_id", "user_id")` -- the defect. It now asserts the
  three-column key AND that the two-column key is gone, with the changed
  requirement named in its docstring (R-G2, M-62).

The quick gate did not catch this: it capped 331 test files away
(GAP-GATE-07's residual), and this file was among them. It was found by
running the full offline suite in a fresh shallow clone, after three full
runs in the working tree passed -- because the working tree was on PR 464's
branch, which carries neither the migration nor the model change.
