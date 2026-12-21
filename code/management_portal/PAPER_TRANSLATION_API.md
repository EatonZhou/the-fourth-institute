# Reader translation instructions

The Reader uses the authenticated `builtin:paper` tool through `/api/tools/execute`.
`RequestPaperReaderTranslation` accepts `expected_principal` and a `request`
containing the selected text, language codes, mode, current document descriptor
and operation ID. Optional `refresh` requests a new translation. The client sends
the same operation ID as the instruction idempotency key for retransmission.

`GetPaperReaderTranslation` takes the task ID and checks the caller's current
access to the document before returning the result. Replayed submissions carry
the task reference. The client retrieves its current representation with this
instruction. `CancelPaperReaderTranslation` also requires the original requester.
PDF bytes are served by the authenticated ranged GET endpoint.

Cancelling a merged task affects all waiters of that same private task. Already
completed results stay completed. While Google is active, cancel acknowledgement
may still show `running`; its observer drops late output and settles `cancelled`.
Bound DeepSeek cancellation goes through ExecutionService. Stopping observation
does not prove a provider has not billed an already accepted request.

Every route requires a valid Portal cookie or bearer auth and matching frozen
`X-Reader-Principal`. Mutations require same-origin JSON/normal Portal CSRF
constraints. Authorization is repeated on every lookup, cache hit, observation,
before model admission and result publication. A disabled account cannot read or
publish through its stale context. No alternate privileged actor is used.

Successful instruction results have task_id, status, text, error, cache, provider,
model, google_request_ms and total_ms. Status is queued/running/succeeded/failed/
cancelled. Error is null or `{code,message}`; failed results are never cached.
`cache` is miss/inflight/hit/operation. The instruction kernel reports authorization, validation and owner errors. No upstream body or credentials are returned.

`google_request_ms` measures the original real Google transport interval. The
absolute budget starts immediately before HTTP open, after preflight, auth,
cache and concurrency admission. A watchdog bounds DNS/connect/read waits.
Trickling reads do not reset the budget. Late HTTP responses cannot write the
cache. `PORTAL_PAPER_GOOGLE_TIMEOUT_SECONDS` defaults to 3 and accepts .01–30.
DeepSeek and Kimi each use a 60-second budget and zero retries.

`total_ms` is the current HTTP-handler interval including auth/cache/concurrent
processing but excluding pre-handler Web queue/network time. `task_total_ms` is
the original task's persisted completion interval; a cache hit does not repeat
that work. Browser click-to-result time is separately measured by the UI.

Google provider is `google`, model `translate_a/single:gtx` with service-algorithm
provenance (not a wire LLM model claim). DeepSeek provider is `deepseek`; `model`
comes only from response.model and is null when absent; requested_model remains
`deepseek-v4-flash`. model_source explicitly distinguishes the actual wire field.
Execution IDs are retained for audit. No configured value fills a missing wire
model field. Auto cache entries retain the actual selected provider.

## Ownership and deployment

The Paper owner admits a paper-translation task and inserts its cache key in
reader_translation_tasks in one transaction. The shared task store owns attempts,
leases and execution progress. Paper owns the translation result and outcome.
Finishing a task checks the current attempt before committing its result. Private
cache access is derived from the authenticated actor.

The cache descriptor contains exact text/languages, document version, scope,
mode, Google/DeepSeek budgets, API registry version, actual model and parameters,
materialized system parts, business recipe and terminology. Reusing an operation
after its material configuration changes returns conflict, never a new charge.
Concurrent identical keys merge. Refresh failure preserves the previous success.
Requests without confirmed completion retain their binding, not a new Execution.

The assembly binds each engine to its transport or configuration lookup and
request budget. The service freezes both budget fields for every built-in mode,
including manual modes. Existing descriptor keys remain stable. The historical
`deepseek_timeout` field also supplies Kimi's budget. Resumed tasks read the
admitted values. Public timing fields follow the assembly declaration, so
`google_request_ms` survives fallback, recovery and cache hits.

Production DeepSeek uses ExecutionService's existing chat_completion
service. In the selected instance's `site.json`, set
`deployment.deepseek.provider_profile` to the enabled DeepSeek Model API registration
that offers `deepseek-v4-flash`. The registry owns credentials. The admitted
translation descriptor retains the API ID for execution, recovery and private
cache identity. An absent or unavailable registration returns HTTP 503 for
translations requiring it.

Google endpoint and response-segment semantics follow Translate for Zotero
google.ts at commit 4e9ca763b9d8f07604aceb7671b5e0c29c3b5a3a (AGPL-3.0).
No TypeScript source, token algorithm or Zotero runtime code is copied; the Python
network/timeout implementation is new. Its fixed endpoint is translate.google.com,
`translate_a/single`, `client=gtx`, not a billing API or client-supplied URL.



## Explicit Moonshot Model API option (Dev implementation)

`mode: "kimi"` selects the Moonshot registration named by `deployment.kimi.provider_profile` in the site settings. It is a manual
paid-API selection. New auto tasks use Google → DeepSeek → Kimi as specified below. No subscription CLI,
Resident role, native runtime, tools or history is used. Qwen-MT is excluded
because this Portal has no corresponding Model API registration.

The server validates an enabled Moonshot OpenAI-chat registration at the official
HTTPS `/v1` origin and its enabled default model (`kimi-k2.6` or `kimi-k2.5`).
Registration revision, model, origin, defaults and a separate recipe revision are
private cache material. Unsupported/missing registration returns HTTP503
`service_unavailable`; payload provider/model/endpoint overrides remain rejected.
The existing Model API owner reads credentials only when executing; the Paper
service never reads secret files. Credential availability/account billing access
is not established by metadata validation or these isolated tests.

Execution remains stateless `chat_completion`, operation `generate`, exact durable
Execution ID; timeout60s and zero retries. The final body contains one concise
system instruction, the user translation material, `thinking:{type:"disabled"}`,
`max_tokens:4096`, `stream:false`. Only wire `response.model` is reported; missing
model stays null. Failed/truncated responses do not become successful cache hits.
GetPaperReaderTranslation observes only, cancellation uses the existing execution owner, a new manual
operation is required to retry a failed task; no cross-provider retry occurs.

Official model instructions: https://huggingface.co/moonshotai/Kimi-K2.6
This is unbilled Dev validation, not proof of successful live API translation.


## Auto chain v5

Automatic requests freeze DeepSeek and Kimi configurations at admission. Google
can advance to DeepSeek after a measured network timeout, a refused connection
or an explicit HTTP rejection. DeepSeek can advance to Kimi after a failed
Execution with recorded transport evidence of a qualifying HTTP error, a
refused connection or a failure confirmed before sending. The service stops on
missing configuration, cancellation, lost access, partial output, read timeout
or uncertain acceptance. Manual modes stay on the selected engine.

The service stores each transition with its reason and gives each model step
a stable Execution ID. Observation never submits a new step. Recovery follows
the admitted recipe. Two-step tasks retain their two-step limit. Versions 3
and 4 can resume an existing third binding but cannot initiate a third request.

## Explicit translation direction (new admissions)

The owner validates language-code syntax before constructing a short directional
system instruction, e.g. `Translate the JSON field "text" from English (en) into
Simplified Chinese (zh-CN).` The reverse request explicitly names English (en)
as the target. The full instruction treats text/terminology as data and preserves
paragraphs, terminology, numbers, mathematical symbols and formulas. The user
message remains JSON with source_language, target_language, text and terminology;
there is no Agent identity, conversation history or tool declaration. Both stages
of auto receive the same frozen directional instruction.

Manual DeepSeek uses reader-translation-flash-direction-v3, Kimi uses
reader-translation-moonshot-direction-v2, and auto uses
reader-translation-google-deepseek-kimi-v5. These versions and the actual
system instructions participate in private cache material; old admitted tasks
keep their frozen instructions and policy. Manual Google keeps its original
recipe and request behavior. Prompt changes have only isolated fake-transport
verification, with no additional paid API probes.
