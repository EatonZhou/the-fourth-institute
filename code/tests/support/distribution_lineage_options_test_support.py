"""Shared test fixtures for distribution lineage options."""

from copy import deepcopy
from types import SimpleNamespace
from management_portal.distribution.selection import SYSTEM
from tests.support.distribution_resource_dependencies_test_support import KNOWLEDGE, OTHER, Source, selected


RESIDENT = 'resident_aaaaaaaaaaaa'


OWN = 'workspace_aaaaaaaaaaaa'


EXTRA = 'workspace_bbbbbbbbbbbb'


class ExportSource(Source):
    def __init__(self):
        super().__init__()
        self.definition = {
            ('lineage', 'lineages'): self.data['lineage', 'lineages'],
            ('lineage', 'lineage_nodes'): [{'lineage_id': KNOWLEDGE, 'node_id': RESIDENT, 'node_type': 'resident'}],
            ('lineage', 'residents'): [{'resident_id': RESIDENT, 'title': 'member', 'owned_workspace_id': OWN}],
            ('lineage', 'resident_workspace_bindings'): [{'resident_id': RESIDENT, 'workspace_id': EXTRA}],
        }
        self.data['workspace', 'workspaces'] = [{'workspace_id': OWN, 'path': '/owned'}, {'workspace_id': EXTRA, 'path': '/extra'}]
        self.tables = {key: SimpleNamespace(columns={}) for key in [*self.definition, *self.data, ('lineage', 'conversation_events')]}
        self.history = None

    def read_index(self):
        return {key: {'resource_type': 'lineage'} for key in (KNOWLEDGE, OTHER, SYSTEM)}

    def definition_rows(self, lineages):
        if KNOWLEDGE in lineages:
            return deepcopy(self.definition)
        return {}

    def historical_rows(self, residents, lineages):
        self.history = (set(residents), set(lineages))
        return {('lineage', 'conversation_events'): [{'resident_id': RESIDENT}] if RESIDENT in residents else []}
