"""Shared test fixtures for distribution resource dependencies."""

from copy import deepcopy


KNOWLEDGE = 'lineage_111111111111'


PAPER = 'lineage_222222222222'


OTHER = 'lineage_333333333333'


APP = 'workbench_444444444444'


class Source:
    def __init__(self):
        self.data = {
            ('lineage', 'application_targets'): [
                {'application': 'resource_chat:knowledge', 'lineage_id': KNOWLEDGE, 'revision': 1},
                {'application': 'resource_chat:skill', 'lineage_id': OTHER, 'revision': 1},
            ],
            ('workbenches', 'apps'): [{'id': APP, 'builtin': 'paper', 'published': 2, 'revision': 3}],
            ('workbenches', 'bindings'): [
                {'app_id': APP, 'revision': 1, 'alias': 'main', 'lineage_id': OTHER},
                {'app_id': APP, 'revision': 2, 'alias': 'main', 'lineage_id': PAPER},
                {'app_id': APP, 'revision': 3, 'alias': 'main', 'lineage_id': OTHER},
            ],
            ('lineage', 'lineages'): [
                {'lineage_id': identity, 'project_id': 'AI员工', 'deleted_at': None}
                for identity in (KNOWLEDGE, PAPER, OTHER)
            ],
        }

    def rows(self, schema, table, *, predicates=None):
        values = deepcopy(self.data.get((schema, table), []))
        if predicates is not None:
            values = [row for row in values if any(row.get(key) in accepted for key, accepted in predicates.items())]
        return values

    def definition_rows(self, _):
        return {}


def selected(*types):
    return {'resource_types': [{'type': kind, 'instances': []} for kind in types], 'system_lineage': {'selected': []}}
