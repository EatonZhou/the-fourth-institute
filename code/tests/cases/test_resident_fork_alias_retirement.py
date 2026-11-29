"""After explicit data migration, template normalization cannot accept old Fork modes.

:module: resident.fork-handoff
"""
import pytest
from management_portal.society_service.templates import kinds
from management_portal.society_service.templates.registry import TemplateError
from management_portal.society_service.instruction_normalization import normalize_fields
from management_portal.hatg import catalog
from management_portal.hatg.contracts import InstructionError


@pytest.mark.parametrize('mode',['recent-5','recent-10'])
def test_template_normalization_cannot_hide_retired_mode(mode):
    template={'title':'Canonical only','kind':'structure','category':'structure','body':{'roles':[
        {'key':'source','from':'target'},{'key':'fork','from':'fork','fork_of':'source','fork_mode':mode}],
        'components':[],'wires':[]}}
    with pytest.raises(TemplateError,match='fork_mode'):
        kinds.normalize(template)


@pytest.mark.parametrize('mode',['recent-5','recent-10'])
def test_effect_normalization_cannot_hide_retired_mode(mode):
    args={'lineage_id':'lineage_aaaaaaaaaaaa','source_resident_id':'resident_aaaaaaaaaaaa','fork_mode':mode}
    normalized=normalize_fields({'instruction':'ForkResident','arguments':args})
    with pytest.raises(InstructionError) as failed:
        catalog.declaration('ForkResident').validate_arguments(normalized['arguments'])
    assert 'fork_mode' in str(failed.value)


def test_canonical_recent_survives_normalization():
    args={'lineage_id':'lineage_aaaaaaaaaaaa','source_resident_id':'resident_aaaaaaaaaaaa','fork_mode':'recent','recent_rounds':7}
    normalized=normalize_fields({'instruction':'ForkResident','arguments':args})
    assert normalized['arguments']==args
    catalog.declaration('ForkResident').validate_arguments(normalized['arguments'])
