"""Short template names are separate from Family duty descriptions.

:module: lineage.family
"""

from copy import deepcopy

from management_portal.society_service.templates import family_duty_sources, persistence
from tests.support.isa_test_support import ok
from tests.support.family_familize_test_support import future_creation_store, lineage


def test_family_template_titles_and_role_descriptions_are_distinct(lineage):
    templates = {row['builtin_key']: row for row in ok('ListTemplates')['templates'] if row['builtin_key']}
    duties = [d for row in templates.values() if row['kind'] in ('role','familize') for d in row['body']['duties']]
    assert {row['body']['organization']['task']: row['title'] for row in duties} == family_duty_sources.DUTY_NAMES
    detail = ok('GetTemplate', {'template_id': templates['family_role_router']['template_id']})['template']
    route, = detail['editor']['graph']['body']['presentation']['residents']['router_resident']['duties']
    assert route['title'] == '门面收到消息后，将消息路由到最合适的成员处'
    assert route['short_title'] == '路由'
