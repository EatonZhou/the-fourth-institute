"""Short template names are separate from Family duty descriptions.

:module: lineage.family
"""

from copy import deepcopy

from management_portal.society_service.templates import family_duty_sources, persistence
from management_portal.society_service.templates.duty_reference_migration import refresh_titles
from tests.cases.isa_test_support import ok
from tests.cases.test_family_familize import future_creation_store, lineage


def test_family_template_titles_and_role_descriptions_are_distinct(lineage):
    templates = {row['builtin_key']: row for row in ok('ListTemplates')['templates'] if row['builtin_key']}
    duties = [row for row in templates.values() if row['body'].get('organization')]
    assert {row['body']['organization']['task']: row['title'] for row in duties} == family_duty_sources.DUTY_NAMES
    detail = ok('GetTemplate', {'template_id': templates['family_role_router']['template_id']})['template']
    route, = detail['editor']['graph']['body']['presentation']['residents']['router_resident']['duties']
    assert route['title'] == '门面收到消息后，将消息路由到最合适的成员处'
    assert route['short_title'] == '路由'


def test_stock_title_refresh_preserves_custom_fields_and_provenance():
    definitions = list(family_duty_sources.definitions())
    source = next(row for row in definitions if row['builtin_key'] == 'family_review')
    stored = {**deepcopy(source), 'title': '周期组织回顾', 'version': 3}
    source_hash = persistence.content_hash(stored)
    stored['builtin_source'] = source_hash
    stored['body']['duty']['memory']['prompt'] = '个人编辑过的回顾指南'
    prior = deepcopy(stored)
    rows = {stored['template_id']: stored}

    refresh_titles(rows, definitions)

    assert stored['title'] == '周期回顾'
    assert stored['version'] == prior['version'] + 1
    assert stored['body'] == prior['body']
    assert stored['builtin_source'] == source_hash
    stored['title'] = '个人的回顾名称'
    refresh_titles(rows, definitions)
    assert stored['title'] == '个人的回顾名称'
    assert stored['version'] == prior['version'] + 1
