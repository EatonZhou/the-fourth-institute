"""
:module: platform.core

:feature: workbench
"""
from management_portal.workbench import native
from management_portal.hatg import isa_client
from management_portal.hatg.contracts import InstructionError
import pytest

@pytest.mark.parametrize('code,expected', [('instruction.not_found',False),('instruction.forbidden',None),('',True)])
def test_only_missing_surface_is_ignored(monkeypatch,code,expected):
    monkeypatch.setattr(native,'bound_lineage_graph',lambda *a, **kw:{})
    monkeypatch.setattr(native,'members',lambda *a:{})
    def lookup(actor, instruction, arguments):
        assert (actor, instruction, arguments) == ('alice', 'GetResident', {'resident_id': 'gone'})
        if code:raise InstructionError(code,'failure')
        return {'resident':{'resident_id':'gone'}}
    monkeypatch.setattr(isa_client,'call',lookup)
    app={'bindings':{'main':{'lineage_id':'lineage_111111111111','residents':{'surface-chat:alice:article:old':'gone','surface-chat:alice:paper:private':'private','paper:deep-read':'required'}}}}
    if expected is None:
        with pytest.raises(InstructionError):native.with_binding_status(app,'alice')
    else:
        result=native.with_binding_status(app,'alice')
        assert len(result['binding_issues'])==(2 if expected else 1)
        assert any(i['role']=='paper:deep-read' for i in result['binding_issues'])
        assert 'surface-chat:alice:paper:private' in app['bindings']['main']['residents']
