# PostgreSQL conventions — Agent Workflow V1

Canonical PostgreSQL-specific engineering rules. Read when database code is affected; shared baseline: [Engineering standards](engineering-standards.md).

## PostgreSQL ORM and DTO conventions

Use canonical SQLAlchemy 2.x typed models (`DeclarativeBase`, `Mapped`, `mapped_column`); Alembic alone owns schema. No implicit migrations or `create_all()`. Use ORM for CRUD, explicit Core projections/atomic upserts/bulk operations where justified, fixed bound-parameter PostgreSQL SQL for locks/settings. Never interpolate untrusted SQL/identifiers, select wildcard columns or insert positional whole rows. Preserve field aliases (e.g. `metadata_text`), JSON/nulls and serialized values. Map to typed immutable Domain/Application values before scope closes; reject corrupt persistence, sanitize DB errors. Pydantic is transport validation or an adapter-internal detail, not a core DTO dependency; no ORM or raw persistence dicts escape to Application.

## PostgreSQL Session, query and transaction ownership

**Canonical R2 policy (Owner-approved after #123): choose the transaction boundary by business invariant, not table count.** These are three patterns, not a requirement for three new abstractions. Reuse merged `PostgresFactory` and `SqlAlchemyUnitOfWork` (sync now; async only for an approved consumer).

| Pattern | Selection and owner | Contract |
| --- | --- | --- |
| Reader | Independent read/query projection; Infrastructure owns read scope | Feature/query-specific `I*Reader`, typed immutable DTO/snapshot (immutable nested values too). Short READ COMMITTED READ ONLY for simple queries; one REPEATABLE READ READ ONLY scope for a consistent multi-query snapshot. Bounded result/timeout, rollback/close. No Application commit or hidden writes. |
| Independent Repository write | One self-contained atomic persistence operation; Infrastructure owns short transaction | Feature-local `I*Repository`; INSERT/UPDATE/DELETE/UPSERT or locked operation whose complete invariant is encapsulated in adapter. Return only after successful commit; rollback on failure. No Application UoW wrapper for an independent operation. Infrastructure may reuse the concrete UoW locally (e.g. dispatch writes) without transferring business intent to Application. |
| Business UnitOfWork | Application coordinates dependent reads/validation/writes whose success must be atomic, even on one table | Inject `IUnitOfWork` and typed repositories directly; same fresh Session, one transaction, explicit commit intent only after successful mutation; no repository commit or separate transaction. Composition only constructs/injects. |

Repositories persist Domain entities/aggregates or feature mutations; Readers group by actual query/use case/access boundary (not table/person) and return typed projections without unnecessary aggregates. No generic reader/repository, forced CQRS or interface per table. Authorization is Application policy; adapters enforce authorized query scopes. Avoid N+1/explosive joins; use JOIN/CTE/batched queries where justified.

**Lifecycle:** `get_scoped_session()` lends an idle connection-bound Session. With the canonical UoW, `commit()` records a decision; for workflow scopes, context exit refreshes deadline/timeout, commits the ORM Session (joined with `rollback_only`), checks the deadline after Session commit, closes Session, then physically commits the outer connection transaction. CI write scopes use their fixed short profile without workflow budget hooks. Without commit intent or on error, rollback; read-only never requests commit. Do not add transaction listeners in repositories or reuse Session/UoW across concurrent invocations or long-running Worker operations.

**Preserve distinct DB profiles:** CI/webhook short scopes currently use READ COMMITTED, DB-enforced READ ONLY for reads, transaction-local 5s lock/statement timeouts and existing durability; Review context uses REPEATABLE READ READ ONLY; Workflow/dispatch uses dynamic deadline-bounded timeout checks. Keep existing advisory transaction and row-lock order/invariants; session-level leadership owns a separate pinned backend connection until explicit release/retirement. Neither DB lock nor DB transaction fences GitHub/Docker effects. Keep read/write lifetimes, rollback/close, sanitized errors and ambiguous-effect reconciliation. Read-only is not autocommit.

**Shared infrastructure policy:** `session_factory.py` owns connection/Session lifecycle; `unit_of_work.py` owns transaction coordination; `transaction_options.py` owns shared SQL settings; `lock_keys.py` owns stable transaction advisory key constants (distinct from session leadership). Keep named timeout constants near their semantic owner, with units in the name; do not merge unrelated settings merely because values match. Do not introduce configuration or generic wrappers without a real approved need. Preserve exact existing values and deadline behavior unless explicitly approved.

**Merged examples (not a claim of exhaustive repository-wide migration):**
- Task authorization + event, Handoff/CI repair, Review claim/submit, lease recovery and CI evidence/binding coordination: business transaction where Application owns multi-step decisions.
- Review context/result/assignment and true queue projection, CI evidence reads: Readers. The current queue listing also recovers expired leases; do not classify that mutation as a pure Reader or change its atomicity without approval.
- Webhook inbox standalone insert/dedup and CI acknowledgment: independent writes; dispatch ledger writes reuse the concrete UoW locally where the invariant is wholly encapsulated. Classify each actual operation, preserve exact claim/lease/fencing/evidence policy.

Only simplify/remove proven redundant setup or retired scopes after inventory and focused TL+Owner approval for transaction changes. No blanket timeout/isolation changes, no unmerged APIs or new wrappers for style. Test changed transaction/lock/deadline/consistency behavior on disposable PostgreSQL 16; skipped checks are NOT VERIFIED. Compare query/round-trip counts when claiming performance improvements.
