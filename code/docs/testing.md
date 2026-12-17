# Testing a shared-code installation

Tests belong to the shared source tree. User records, test accounts, browser
sessions, test reports and TAU Resident assignments belong to the selected
instance. The Test capability discovers core tests under `tests/core` and installed
feature tests under `tests/features`. Explicit Case declarations and identity
mappings live under `tests/cases`. Browser acceptance uses TAU.

## Run storage and migration

The Test feature owns the PostgreSQL schema `test_framework`. Dev and Release
share concurrency limits and use separate run histories. Each deployment's
TAU slots are keyed by test actor and module. An executor uses the selected
instance database. Sandboxed tests still use disposable databases.

Run state, invocation checkpoints, cleanup receipts and module assignments are
committed in PostgreSQL. History reads the small summary from the run row.
Expiry commits report removal and the directory cleanup request together.
Keep the artifact tree for result streams, screenshots, browser observations
and referenced evidence. Local browser leases and fixture ownership checks
protect processes and files outside the database.

Run the read-only preflight from the code root before stopping writers.

```sh
python3 -m management_portal.features.test_framework.tools.migrate_state check
```

Drain active Test runs on all deployments, then stop Test Web writers,
executors and directory maintenance. Keep them stopped through verification
and cleanup. Use the same instance selection for every step.

```sh
python3 -m management_portal.features.test_framework.tools.migrate_state apply --offline
python3 -m management_portal.features.test_framework.tools.migrate_state check
```

Check that `active` is empty and `missing_before` is zero. The importer checks
the contents of existing rows and rejects conflicts. While still offline,
remove verified legacy state and empty locks, then check that
`legacy_files` is zero before starting the new writers.

```sh
python3 -m management_portal.features.test_framework.tools.migrate_state cleanup --offline
python3 -m management_portal.features.test_framework.tools.migrate_state check
```

If cleanup is interrupted, retry the cleanup command while writers remain
stopped. Retain the existing instance backup until the new readers have
verified history and assignments. After cutover, running older writers
would create a separate history.

## Local regression

Run from `code/` with the installation's Python environment and test dependencies:

```sh
python -m pytest tests
```

The session fixture starts its own temporary PostgreSQL cluster with a private
socket and schema namespace. It must not connect to the live Portal database.
For a command-line run, point `PORTAL_TEST_POSTGRES_BIN` and
`PORTAL_TEST_POSTGRES_LIB` at the installed PostgreSQL executables and libraries.
The Test workbench supplies those executable paths automatically. It does not
pass the production database connection to local tests. The fixture stops and
removes its temporary cluster at session end.

The formal runner uses Linux namespaces to isolate local regression from live
network services and credentials. Missing isolation dependencies must produce
an unavailable result, never fallback execution against the host instance.
On Linux, isolated Python and browser subprocesses use the sandbox's private
`/tmp` through `TMPDIR`, `TMP`, and `TEMP`; host runtime paths are not inherited.

Local test processes share a default budget of 32 across executors; an explicit
`PORTAL_TEST_MAX_CONCURRENCY` may lower it. TAU does not consume that budget.
TAU modules use the requested Campaign parallelism and ordinary Provider account
capacity; the same module remains exclusive across Campaigns to protect fixtures
and already accepted inputs.

## TAU

Follow [the browser setup and target contract](../management_portal/features/test_framework/tau_runtime/README.md).
Select the instance explicitly, provision that instance's configured test user,
and verify the running instance, expected build, authenticated user and Test
component before starting a campaign. Neither a Git branch named `dev` nor a
obsolete deployment registry selects the target automatically.

TAU runs through the configured application Lineage and module Resident slots.
Cases may mutate only their declared test fixtures and must clean up objects they
create. Each case delivers a usage report: the process and where it stopped,
issues classified as product, case, execution or tool issues with blocking,
impact or minor severity, and performance observations for key steps. Missing
screenshots, responses or timing are marked “not recorded”; they do not cause a
case to fail. Correct mistaken case instructions and repair broken helpers.
After a deployment, restart or brief disconnect, wait or refresh and continue;
only recovery failures that affect use are product issues. Use the actual feature set of the package: an optional feature the package
leaves out, such as the Projects page or Resident semantic search, is not an
acceptance requirement of that package. Project resources and their ISA
operations are supported in every package and keep their tests.

A committed workflow trigger does not prove that its Resident input was sent.
Resolve the original event and binding through complete, stable public receipts.
A unique, non-retryable DeliverMessage rejection before commit is recorded as
`error` with `input_submitted=false`, retaining both the parent trigger and child
rejection IDs. Ordinary unsupported prerequisites retain their classification.
Accepted inputs take precedence; incomplete or conflicting evidence stays
pending and cannot authorize cleanup. Reconcile the original case without
resending it or starting the next case as part of reconciliation.

A TAU Run owner can retry failed team cleanup with
`POST /test/api/tau/cleanup/retry` and the original `run_id` and `group_id`.
The group must be terminal, its case cleanup settled, and the module free of
active or reserved invocations. Other modules of the Campaign may still be
running. The retry reuses the original team journal and records its outcome
under `groups[].cleanup_recovery` in `GET /test/api/run`. The original group
and case outcomes are preserved.

The authenticated TAU Run requester can record a confirmed pre-delivery
rejection using `POST /test/api/tau/delivery/settle` with the original
`run_id`, `group_id`, `case_id` and `request_id`. An idle module, matching
invocation checkpoint and a confirmed `delivery_rejected / not_committed`
readback are required. Accepted or ambiguous inputs are refused. The affected
case is recorded as an error with no Resident input, its group stops, and the
original start and observation error remain available. Repeating the same
request returns the persisted `delivery_settlement` receipt. The endpoint
never calls TriggerEvent, starts or resumes a Run, dispatches another case,
or changes the original cleanup journal.

## Publication evidence

Record the tested source commit, any candidate patch, selected cases, runner
configuration and raw results. An unavailable runner, a skipped case or an
unresolved design reference is a coverage limitation, not a pass. Update obsolete
requirements using current product behavior and retain regression checks for
supported functionality. Publish only the verified changes; instance data and
credentials never enter Git. Code publication and instance activation are
separate steps.
