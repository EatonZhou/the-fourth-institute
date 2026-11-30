"""One lazy identity resolution path for embedded discussions.

Callers authorize the target resource and supply its context. Reading never
allocates or configures an identity; preparation follows a nonempty send or an
explicit request to configure the discussion before sending.
Existing scope strings remain stable so histories keep their original Resident.
"""

from management_common.feature_contributions import contribution
from ...society_service.resident import handoff as resident_handoff
from ...resources.resource_lineages import resolve_resource_lineage



def resolve(*, actor: str, surface: str, resident_scope: str,
            resource_type: str = "", create: bool = False, **options) -> dict:
    if create:
        metadata = dict(options.get('metadata') or {})
        resource_id = metadata.get('resource_id') or metadata.get(f'{surface}_id')
        if resource_id:
            metadata['resource_id'] = resource_id
            options['metadata'] = metadata
    resolve_workbench = contribution("web.workbench_discussion")
    if resolve_workbench is not None:
        identity = resolve_workbench(actor=actor, surface=surface, resident_scope=resident_scope,
                                     create=create, **options)
        if identity is not None:
            return identity
    lineage_id = (resolve_resource_lineage(actor=actor, resource_type=resource_type)
                  if surface == "resource" else "")
    if not lineage_id:
        raise ValueError(f"Unsupported discussion surface: {surface!r}")
    if not create:
        return resident_handoff.lookup_invocation_resident(
            actor=actor, resident_scope=resident_scope, lineage_binding=lineage_id)
    return resident_handoff.ensure_invocation_resident(
        actor=actor, resident_scope=resident_scope, lineage_binding=lineage_id, **options)
