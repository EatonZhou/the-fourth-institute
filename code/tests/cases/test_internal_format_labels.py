"""Labels do not select internal formats; structure and external negotiation do.

:module: platform.core
"""
import pytest

@pytest.mark.parametrize('tag',[None,'other.v999',43])
def test_mcp_labels_do_not_choose_protocol_but_negotiation_stays_strict(tag):
    from management_portal import tool_mounts as module
    doc = {'transport': {'type': 'stdio', 'command': '/usr/bin/true'}}
    if tag is not None:
        doc['schema'] = tag
    assert module.validate_mcp_connection(doc) == {**doc, 'timeout_seconds': 30}
    # Local labels are descriptive; real wire negotiation is covered by the
    # stdio/HTTP owner tests in test_resident_mcp, not by this validator.
    for protocol_label in (tag, 'unsupported'):
        labelled = {**doc, 'protocol_version': protocol_label}
        assert module.validate_mcp_connection(labelled) == {**labelled, 'timeout_seconds': 30}
        assert 'timeout_seconds' not in labelled
    with pytest.raises(module.MountValidationError, match='invalid_connection'):
        module.validate_mcp_connection({**doc, 'unknown_business_option': True})
    with pytest.raises(module.MountValidationError, match='invalid_connection'):
        module.validate_mcp_connection({**doc, 'transport': {'type': 'stdio'}})

@pytest.mark.parametrize('tag',[None,'old-label.v999',52])
def test_frozen_scope_uses_current_structure_and_digest(tag):
    from tests.cases.test_distribution_resource_dependencies import selected,Source
    from management_portal.distribution import resource_dependencies as module
    snapshot=selected('decision');frozen=module.resolve(snapshot,Source());frozen['schema']=tag;snapshot['resource_dependencies']=frozen
    assert module.frozen_or_resolve(snapshot,Source())==frozen
    with pytest.raises(ValueError,match='scope differs'):
        module.frozen_or_resolve({**snapshot,'resource_types':[]},Source())
    incomplete={**frozen};incomplete.pop('project_principals')
    with pytest.raises(ValueError,match='current structure'):
        module.frozen_or_resolve({**snapshot,'resource_dependencies':incomplete},Source())
