"""Features a Portal package may leave out, and their parts in shared actions.

Serving Web routes, running Web background work, deleting or renaming a
Project, deleting a User, filling a Mailbox, collecting the permission facts,
opening a built-in workbench and cleaning up after a test run each need a part
from every installed feature.  Core code asks ``contributions(hook)`` for
those parts. Each installed package declares its hooks in its feature.py.
Contributions are imported on first use. Core services have their own
contributions independently of the optional packages.

Hooks:

``resource.registry_owner`` declares ``tables`` (finite collection/table map),
    ``initialize(connection, resource_schema)`` and ``validate(document)``.
    Business-owned tables share the Resource transaction/revision allocator;
    declarations never import legacy data during normal reads or installation.
``distribution.exclude_row`` ``(schema, table, row) -> bool`` excludes private
    feature facts from selected rows and frozen release history, never backups.

``distribution.resource_rows`` selects feature-owned rows for the given resource
    IDs and their dependencies, using the exporter's database snapshot.
``distribution.restore_resources`` imports legacy rows into the feature schema
    on the offline installer transaction, after the Resource tables exist.

``web.routes`` ``(portal) -> Iterable[http_routes.RouteDefinition]``
    The feature's pages, APIs and public static files.  ``portal`` is the Web
    shell module (``serve_management_portal``). Use
    ``http_static_files.public_static_route`` to register native static files.
    Handlers answer through the Web request and
    response modules (``http_responses``, ``http_request_body``, ``http_auth``,
    ``http_documents``, ``http_files``, ``http_static_files``).  The shell
    serves them after its own routes and before its fallbacks.
``web.lifespan`` ``() -> stop | None``
    Start the feature's background work when Web starts; the returned
    callable stops it when Web stops.
``state.declarations`` ``StateDeclaration``
    Declare owned tables, notifications, objects, streams, reads, tasks and cleanup.

``business_tasks.handlers`` ``() -> None``
    Register Web-owned task callbacks. Other owners load business_tasks.handlers.<owner_service>.
``watchboard.application``
    A Watchboard application module (``watchboards/service.py``).
``isa.instructions``
    A module of HATG instruction declarations every service reads:
    ``DECLARATIONS`` (``hatg.declarations.InstructionDeclaration``) and, for a
    category only features use, ``CATEGORIES`` (category -> title).  The
    catalog (``hatg/catalog``) merges them with the core instructions.
``web.instructions``
    The Portal Web handlers of the feature's Web-owned instructions:
    ``HANDLERS`` (name -> handler) and optionally ``version_of(inv,
    object_id)`` for the version tokens of the feature's objects
    (``web_isa.py``).  Only Web loads it.
``tools.handlers``
    The feature's owner service, handlers and optional object version callback.
``tools.declarations``
    Tool operations contributed to the shared catalog.
``web.page_tools``
    Tool permission names and sample arguments needed by management
    controls in /api/me access.allows. This grants no Resident registration.
    Keep this metadata in a module independent of tool runtimes:
    reading session identity must not load their declarations or handlers.
``web.page_instructions``
    Instruction names and sample arguments the feature's management controls
    need in ``/api/me`` access.allows. Missing features contribute none.
``web.native_view``
    The feature's view in the development projection page (``/development``):
    a dict with ``id``, ``label``, ``icon``, ``title`` and ``template``, the
    path of an HTML file holding ``<template id="<id>NativeView">`` and a
    ``<script type="application/json" id="<id>NativeViewAssets">`` with the
    view's ``styles``. The contribution's ``module`` exports
    ``mountNativeView(host)`` and returns the view controller. The page's activity
    rail lists the installed views (``http_portal_pages.py``,
    ``static/development_workspace.js``).
``web.home_panel``
    The path of an HTML fragment with the feature's panel on Home: its
    markup, styles and script.  Home inserts the installed fragments before
    its own script (``http_portal_pages.home_page``); the script registers
    the panel with ``PortalHomeComponents.registerPanel``.
``web.navigation``
    A tuple of the feature's entries in the site navigation: dicts with ``id``,
    ``label``, ``href`` and ``order`` (the place among the main entries), or
    with ``section`` naming the main entry whose secondary menu lists them.
    Pages read them from ``window.__PORTAL_FRONTEND__`` (``frontend_manifest.py``).
``workbench.builtin``
    The built-in business workbench the feature provides: a dict with
    ``name``, ``title``, ``path`` and ``description``.  Opening ``path``
    initializes its authoritative entry (``static/portal_projections.js``).

``project.relations`` ``(project_id, new_project_id="", *, write=True) -> list[str]``
    Re-point the feature's references to a Project at its new ID, or drop
    them when ``new_project_id`` is empty; ``write=False`` only reports the
    resource IDs that would change.  ``related_types`` names the feature's
    resource types a Project lists but does not own: deleting the Project
    drops their relation instead of unregistering them.
``project.deletion_effects`` ``{cursor: (receipt, *, write=True) -> object}``
    Idempotent effects for a committed Project deletion. The receipt contains
    the identities frozen by its owner before deletion; callbacks must not
    rediscover targets from the current Project. Cursor names are unique and
    stable across releases: completed/errors in saved receipts use these keys,
    not feature keys. ``write=False`` previews without mutations. Core journals
    each callback independently and retries failures from the same receipt.
``state.cleanup.<Service>.<domain>:<kind>`` ``(objects, cause) -> None``
    A service-owned, idempotent deletion step. The deleting service freezes matching
    step names from the installed manifests. Only the receiver imports the callback.

``mailbox.source``
    A ``mailbox_sources.MailboxSource``: the feature's items in Users' Mailboxes.
``permission.records`` ``() -> Iterable[dict]``
    The feature's objects the permission system places: each record has
    ``resource_id``, ``resource_type``, ``created_by`` and the relations the
    scheme reads (``permission_system/facts.py``).
``application.targets``
    The feature's applications that give their work to a configured Resident
    or Lineage: ``{name: {"target": "resident" | "lineage", "admission":
    bool}}`` (``application_targets.py``).  Their rows live in the core table
    ``application_targets``; a left-out feature's row stays unread.
``workbench.workflows.<workbench>`` ``(role) -> list[dict]``
    The workflows a built-in workbench offers a role.
``workflow.targets`` ``(resident_ids: list[str]) -> list[dict]``
    Registered targets governed by a feature's workflow declarations. Each
    record carries resident_id, lineage_id, name and application; each feature
    returns only its own application targets.
``workflow.script_migration`` ``(source: str, *, script_path: str | None = None) -> str``
    Pure, idempotent migration of a complete feature-owned Effect script.
    Return the original source unchanged when it is not owned. Each provider
    receives the same original source; more than one replacement is an error.
    Providers perform no I/O or mutations and own all workflow/result semantics.
    Missing features contribute nothing; invalid results and errors propagate.
    Society owns current-definition validation, in-flight guards and persistence;
    journals, review drafts and published history never enter this hook.
    Exporters may supply an absolute target script_path. Owners declaring this
    keyword receive it unchanged; existing source-only owners retain their
    contract. Owner exceptions propagate without retrying with other arguments.
``test.fixtures`` ``(root, manifest, actor, *, timeout) -> (report, errors)``
    Release what a test run created under ``root``; the report joins the
    cleanup receipt, errors keep the run's files for another attempt.
``resource.content_roots``
    A provider keyed by the indexed resource type (the feature key). Each call
    yields (resource_id, Path) pairs from its current registered directories.
``resource.index_adapters``
    A tuple of ResourceAdapter classes. Only installed features contribute
    adapters to ResourceIndexService; their scans/projections belong to the feature.
``resource.authoritative_records`` ``{resource_type: (resource_id) -> dict | None}``
    Direct domain records for types whose existence cannot be inferred from a
    stale index. None means absent; core authorizes returned records and rejects
    index rows of a contributed type when its authoritative record is absent.
``resource.index_formatters`` ``{resource_type: (domain_record) -> dict}``
    The domain's index representation shared with its authoritative reader.
    Core adapters resolve the declared formatter before reading that domain;
    an omitted contribution contributes no records. Each type has one owner.
``resident.input_variants`` ``(verified_snapshot, canonical_prompt) -> dict | None``
    Execution input variants for a feature-owned material snapshot. None means
    unowned; more than one accepting feature is an error. Feature providers keep
    material integrity and exact prompt-boundary checks.
``resource.registry_projection``
    A source with resource_type, collection, validate(id, document), and
    project(item, *, adapter). The shared registry adapter owns change routing
    and per-resource error handling; the source owns its domain representation.
``resource.portal_routes``
    ``{resource_type: (path, parameter)}``: the feature's page for resources
    of these types, replacing the core page in resource links and the
    browser route contract (``resources/portal.py``).  The Projects page
    opens a Project at ``/projects?project=<ID>``.
``resource.article_registration``
    The Article source: records() -> (records, errors), discover_roots(roots)
    -> (articles, skipped), and is_storage_path(path) -> bool. Automatic
    registration and Repo classification use this same optional source.
    prepare_restored_document(root, *, article_id, title, created_at,
    project_id, recovery) -> (document, stored) prepares the Article
    representation without registering it. ResourceService owns the
    recovery transaction, permission synchronization, and journal.
``resource.article_restore_reads``
    The in-process Article recovery read adapter. It provides exactly
    read_tool_evidence(*, actor, resident_id, ordinal, tool_index,
    tool_item_id, expected_hash) and read_message(*, actor, resident_id,
    message_id). Each call reads immediately with the original actor and
    the Society owner's authorization. ResourceService owns recovery approval
    validation. Reverification under lock uses fresh reads without RPC or
    cached results or authorization.
``upload.purposes``
    A mapping from application purpose names to ``max_bytes``, optional
    decoded ``image_formats``, and an optional
    ``validate(data, media_type) -> media_type`` byte validator. Installed
    owners declare purposes; the shared upload owner rejects unknown names,
    duplicate owners and invalid content before storing completed bytes.
``resident.inputs``
    A module that delivers Resident inputs whose ``business_ref`` starts
    with its ``BUSINESS_REF_PREFIX``; SocietyService calls its
    ``handle_resident_progress(*, business_ref, resident_id, message_id)``
    when such an input moves in its queue or its live work changes, and
    ``handle_resident_terminal`` (same arguments) when it ends
    (``society_service/resident_conversation_event_relay.py``,
    ``society_service/runtime/backend_adapter.py``).
``conversation.forwarding``
    A module whose messages ForwardMessages forwards: an item naming its
    ``FORWARD_FIELD`` is read by ``forward_source(actor, object_id,
    message_id)`` with the caller's own access (``society_service/isa/
    conversation.py``).
"""
from __future__ import annotations
import importlib
import importlib.util
import inspect
import logging
from functools import cache
from pathlib import Path
from typing import Any

from management_common.distribution.feature_manifest import PortalFeature, installed_features

LOGGER = logging.getLogger(__name__)
FEATURES = installed_features(Path(__file__).parent)
CORE_AREAS = (
    PortalFeature(
        key='presentation',
        title='Presentation preferences',
        order=13,
        contributions={'state.declarations': 'management_portal.identity.state_inventory:STATE',
                       'state.cleanup.Web.presentation:*': 'management_portal.identity.derived_rows:cleanup_objects',
                       'project.deletion_effects': 'management_portal.identity.presentation_project_deletion:PROJECT_DELETION_EFFECTS'},
    ),
    PortalFeature(
        key='workbench',
        title='Workbench',
        order=14,
        contributions={'state.declarations': 'management_portal.workbench.tables:STATE',
                       'state.cleanup.Web.workbench:user': 'management_portal.workbench.derived_rows:cleanup_objects',
                       'state.cleanup.Web.workbench:resident': 'management_portal.workbench.derived_rows:cleanup_objects',
                       'state.cleanup.Web.workbench:lineage': 'management_portal.workbench.derived_rows:cleanup_objects',
                       'state.cleanup.Web.workbench:node': 'management_portal.workbench.derived_rows:cleanup_objects',
                       'project.deletion_transaction': 'management_portal.workbench.project_deletion:prepare',
         'instance.update': 'management_portal.workbench.instance_update:update',
         'business_tasks.handlers': 'management_portal.workbench.durable_tasks:register',
         'workflow.script_migration': 'management_portal.workbench.studio_credentials:migrate_studio_script',
         'isa.instructions': 'management_portal.workbench.page_instructions',
         'web.instructions': 'management_portal.workbench.native_page_isa',
         'web.workbench_http': 'management_portal.workbench.http:handle',
         'web.workbench_discussion': 'management_portal.workbench.native:resolve_discussion'},
    ),
)
_CORE_CONTRIBUTORS = (*CORE_AREAS,
    PortalFeature(key='release-events', title='Release events', order=15,
                  contributions={'state.declarations': 'management_common.portal.state_inventory:STATE'}),
    PortalFeature(key='identity-state', title='identity-state', order=15,
                  contributions={'state.cleanup.Web.identity:resident': 'management_portal.identity.agent_token_auth:cleanup_resident_tokens',
                       'state.declarations': 'management_portal.permission_system.state_declaration:IDENTITY'}),
    PortalFeature(key='permission-state', title='permission-state', order=15,
                  contributions={'state.declarations': 'management_portal.permission_system.state_declaration:PERMISSIONS'}),
    PortalFeature(key='receipt-state', title='receipt-state', order=15,
                  contributions={'state.declarations': 'management_portal.hatg.receipt_schema:RECEIPTS'}),
    PortalFeature(key='lifecycle-state', title='lifecycle-state', order=15,
                  contributions={'state.declarations': 'management_portal.permission_system.state_declaration:LIFECYCLE'}),
    PortalFeature(key='user-cleanup', title='user-cleanup', order=15,
                  contributions={'state.cleanup.Web.reading:resident': 'management_common.state.reads:cleanup_residents',
                       'state.cleanup.Web.reading:user': 'management_common.state.reads:cleanup_users',
                       'state.cleanup.Web.reading:lineage': 'management_common.state.reads:cleanup_lineages',
                       'state.cleanup.Web.web:user': 'management_portal.web.web_accounts:cleanup_deleted_users',
                       'state.declarations': 'management_portal.permission_system.state_declaration:WEB_CLEANUP'}),
    PortalFeature(key='semantic_search_jobs', title='semantic_search_jobs', order=61,
                  contributions={'state.declarations':'management_portal.society_service.research_state:SEARCH'}),
    PortalFeature(key='service_invocations', title='service_invocations', order=62,
                  contributions={'state.cleanup.SocietyService.service-invocations:search': 'management_portal.society_service.service_invocation_store:cleanup_invocations',
                       'state.cleanup.SocietyService.service-invocations:resident': 'management_portal.society_service.service_invocation_store:cleanup_invocations',
                       'state.cleanup.SocietyService.service-invocations:lineage': 'management_portal.society_service.service_invocation_store:cleanup_invocations',
                       'state.declarations':'management_portal.society_service.research_state:INVOCATIONS'}),
    PortalFeature(key='script_runs', title='script_runs', order=63,
                  contributions={'state.declarations':'management_portal.society_service.research_state:SCRIPTS'}),
    PortalFeature(
        key='resources', title='ResourceService', order=15,
        contributions={'state.cleanup.ResourceService.resource:project': 'management_portal.resources.project_deletion_effects:cleanup_projects',
                       'state.cleanup.ResourceService.resource:*': 'management_portal.resources.state_declaration:cleanup_resources',
                       'state.declarations': 'management_portal.resources.state_inventory:STATE',
                       'business_tasks.handlers.ResourceService': 'management_portal.resources.lifecycle_tasks:register_handlers'},
    ),
    PortalFeature(
        key='society', title='SocietyService', order=15,
        contributions={'state.cleanup.SocietyService.SocietyService:edge': 'management_portal.society_service.graph.deletions:cleanup_edges',
                       'state.cleanup.SocietyService.SocietyService:lineage': 'management_portal.society_service.workflow.workflow_bindings_store:cleanup_deleted_lineages',
                       'state.cleanup.SocietyService.SocietyService:resident': 'management_portal.society_service.resident.retirement:cleanup_deleted_residents',
                       'state.cleanup.SocietyService.SocietyService:user': 'management_portal.society_service.principal_hierarchy_domain:cleanup_deleted_users',
                       'state.cleanup.SocietyService.SocietyService:workspace': 'management_portal.society_service.resident.workspace_storage:cleanup_deleted_workspace_bindings',
                       'state.declarations': 'management_portal.society_service.state_inventory:STATE',
                       'business_tasks.handlers.SocietyService': 'management_portal.society_service.startup:register_business_tasks'},
    ),
    PortalFeature(
        key='execution', title='Execution', order=15,
        contributions={'state.cleanup.ExecutionService.execution:resident': 'management_portal.execution.state:cleanup_residents',
                       'state.declarations': 'management_portal.execution.state:EXECUTION_STATE',
                       'business_tasks.handlers.ExecutionService': 'management_portal.execution.durable_tasks:register_handlers'},
    ),
    PortalFeature(
        key='distribution',
        title='Distribution',
        order=16,
        contributions={'workbench.installation_view': 'management_portal.distribution.seed_site:entry',
         'workbench.packaging_context': 'management_portal.distribution.page:context',
         'workbench.packaging_state': 'management_portal.distribution.page:state',
         'state.declarations': 'management_portal.distribution.store:STATE',
         'workbench.save_release_configuration': 'management_portal.distribution.api:save_configuration',
         'workbench.start_release_run': 'management_portal.distribution.api:start_release_run',
         'workbench.packaging_dispatch': 'management_portal.distribution.api:dispatch',
         'workbench.packaging_asset': 'management_portal.distribution.page:serve_asset',
         'workbench.packaging_publication': 'management_portal.distribution.page:PublishedPackaging'},
    ),
)


def _load(reference: str) -> Any | None:
    """The attribute a reference names, or None when its module is not installed."""
    module_name, _, attribute = reference.partition(':')
    try:
        target = importlib.import_module(module_name)
    except ModuleNotFoundError as exc:
        if not exc.name or not (module_name == exc.name or module_name.startswith(exc.name + '.')):
            raise
        return None
    for name in filter(None, attribute.split('.')):
        target = getattr(target, name)
    return target

def _module_installed(reference: str) -> bool:
    module_name = reference.partition(':')[0]
    try:
        return importlib.util.find_spec(module_name) is not None
    except ModuleNotFoundError as exc:
        if exc.name and (module_name == exc.name or module_name.startswith(exc.name + '.')):
            return False
        raise


@cache
def contributions(hook: str) -> tuple[tuple[str, Any], ...]:
    """``(feature key, part)`` of every installed feature contributing to ``hook``, in ``FEATURES`` order."""
    if hook == 'state.cleanups':
        from management_common.state.registry import Cleanup
        routes = []
        for feature in (*FEATURES, *_CORE_CONTRIBUTORS):
            for key, target in feature.contributions.items():
                if key.startswith('state.cleanup.'):
                    service, name = key.removeprefix('state.cleanup.').split('.', 1)
                    owner, kind = name.split(':')
                    routes.append((name, Cleanup(kind, service, target)))
        return tuple(routes)
    if hook == 'features.manifest':
        return tuple((feature.key, feature) for feature in FEATURES)
    inventory = hook == 'distribution.workbench'
    if inventory:
        hook = 'workbench.builtin'
    found = []
    for feature in sorted((*FEATURES, *_CORE_CONTRIBUTORS), key=lambda item: item.order):
        if not inventory and feature.presentation_feature and hook in {'web.native_view', 'workbench.builtin', 'web.navigation'}:
            from management_common.distribution.features import included
            if not included(feature.presentation_feature):
                continue
        reference = feature.contributions.get(hook)
        if reference is None:
            continue
        if hook in {'tools.handlers', 'tools.declarations'}:
            companion = 'tools.declarations' if hook == 'tools.handlers' else 'tools.handlers'
            if companion not in feature.contributions:
                raise ValueError(f"feature {feature.key} is missing its {companion} contribution")
            if not _module_installed(feature.contributions[companion]):
                if _module_installed(reference):
                    raise RuntimeError(f'feature {feature.key} is missing {companion}')
                continue
        part = _load(reference)
        if part is None:
            if hook == "state.declarations":
                raise RuntimeError(f"Missing installed state declaration {feature.key}: {reference}")
            LOGGER.info('feature %s is not installed; %s goes on without it', feature.key, hook)
            continue
        found.append((feature.key, part))
    return tuple(found)

def contribution(hook: str) -> Any | None:
    """The part of the one installed feature contributing to ``hook``."""
    found = contributions(hook)
    return found[0][1] if found else None


def migrate_workflow_script(source: str, *, script_path: str | None = None) -> str:
    """Ask installed domain owners to migrate a script without chaining owners."""
    result = source
    for _feature, provider in contributions('workflow.script_migration'):
        kwargs = {}
        if script_path is not None:
            parameters = inspect.signature(provider).parameters
            parameter = parameters.get('script_path')
            if (parameter is not None and parameter.kind in (
                    inspect.Parameter.POSITIONAL_OR_KEYWORD, inspect.Parameter.KEYWORD_ONLY)
                    or any(p.kind == inspect.Parameter.VAR_KEYWORD for p in parameters.values())):
                kwargs['script_path'] = script_path
        candidate = provider(source, **kwargs)
        if not isinstance(candidate, str):
            raise TypeError('feature script migration must return a string')
        if candidate == source:
            continue
        if result != source:
            raise ValueError('multiple features own the script migration')
        result = candidate
    return result


def resident_input_variants(snapshot: dict, prompt: str) -> dict | None:
    result = None
    for _feature, provider in contributions('resident.input_variants'):
        candidate = provider(snapshot, prompt)
        if candidate is None:
            continue
        if result is not None:
            raise ValueError('multiple features own the input material snapshot')
        if not isinstance(candidate, dict):
            raise TypeError('feature input variants must be a dict')
        result = candidate
    return result

def related_types() -> frozenset[str]:
    """The resource types Projects list but do not own (``project.relations``)."""
    return frozenset((kind for feature in FEATURES for kind in feature.related_types))
