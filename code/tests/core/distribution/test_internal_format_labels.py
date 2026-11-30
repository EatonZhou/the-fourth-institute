"""Labels do not select internal formats; structure and external negotiation do.

:module: platform.core
"""
import pytest

@pytest.mark.parametrize('tag',[None,'other.v999',43])
def test_mcp_schema_is_descriptive_and_retired_fields_are_rejected(tag):
    from management_portal.tools import tool_mounts as module
    doc = {'transport': {'type': 'stdio', 'command': '/usr/bin/true'}}
    if tag is not None:
        doc['schema'] = tag
    assert module.validate_mcp_connection(doc) == doc
    # External negotiation belongs to the native backend. The stored document
    # has no protocol selector or proxy timeout defaults.
    for field, value in [('protocol_version', tag), ('timeout_seconds', 30)]:
        with pytest.raises(module.MountValidationError, match='invalid_connection'):
            module.validate_mcp_connection({**doc, field: value})
    with pytest.raises(module.MountValidationError, match='invalid_connection'):
        module.validate_mcp_connection({**doc, 'unknown_business_option': True})
    with pytest.raises(module.MountValidationError, match='invalid_connection'):
        module.validate_mcp_connection({**doc, 'transport': {'type': 'stdio'}})

@pytest.mark.parametrize('tag',[None,'old-label.v999',52])
def test_frozen_scope_uses_current_structure_and_digest(tag):
    from tests.support.distribution_resource_dependencies_test_support import selected, Source
    from management_portal.distribution import resource_dependencies as module
    snapshot=selected('decision');frozen=module.resolve(snapshot,Source());frozen['schema']=tag;snapshot['resource_dependencies']=frozen
    assert module.frozen_or_resolve(snapshot,Source())==frozen
    with pytest.raises(ValueError,match='scope differs'):
        module.frozen_or_resolve({**snapshot,'resource_types':[]},Source())
    incomplete={**frozen};incomplete.pop('project_principals')
    with pytest.raises(ValueError,match='current structure'):
        module.frozen_or_resolve({**snapshot,'resource_dependencies':incomplete},Source())
