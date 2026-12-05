"""Shared test fixtures for article restore evidence."""

import json


ARTICLE = 'article_111111111111'


RESIDENT = 'resident_222222222222'


ACTOR = 'resident_333333333333'


FIELDS = {'path': '/project/old/paper', 'project_ids': ['Project'],
          'primary_file': 'main.tex', 'title': 'Original'}


OPERATION = 'original-registration'


HASH = 'a' * 64


SELECTOR = {'resident_id': RESIDENT, 'ordinal': 224, 'tool_item_id': 'tool_original',
            'expected_hash': HASH, 'tool_index': 0}


def history_page():
    receipt = {'schema': 'tfi.hatg-instruction-result.v2', 'instruction': 'RegisterResource',
               'instruction_id': 'inst_res_original', 'status': 'committed', 'result': {
                   'resource_id': ARTICLE, 'resource': {'resource_id': ARTICLE, 'type': 'article',
                       'schema': 'tfi.article.v1', 'title': 'Original', 'project_ids': ['Project'],
                       'canonical_root': FIELDS['path'], 'primary_file': 'main.tex',
                       'created_at': '2026-11-09T19:50:30Z'}}}
    return {'resident_id': RESIDENT, 'identity': {'resident_id': RESIDENT, 'deleted_at': '2026-11-18T02:20:29Z'},
            'section': 'tool_evidence', 'items': [{
                'ordinal': 224, 'tool_index': 0, 'tool_item_id': 'tool_original',
                'content_sha256': HASH, 'format': 'canonical_tool', 'segment_type': 'tool',
                'status': 'completed', 'tool_name': 'mcp__portal__hatg_instruction',
                'input_text': json.dumps({'arguments': {'instruction': 'RegisterResource',
                    'arguments': {'resource_type': 'article', 'fields': FIELDS}, 'idempotency_key': OPERATION}}),
                'output_text': json.dumps({'output': [{'type': 'text', 'text': json.dumps(receipt)}]}),
                'input_omitted': False, 'output_omitted': False}]}


def register_original_article():
    from management_portal.resources.registration import ResourceRegistrationStore

    store = ResourceRegistrationStore()
    store.reserve('article', FIELDS, actor=RESIDENT, operation_id='RegisterResource:' + OPERATION,
                  allocate=lambda: ARTICLE)
    store.complete(ARTICLE)


def change_registration_evidence(fault):
    """Corrupt one independent fact of this fixture's registration or deletion."""
    from management_common.state import deletions
    from management_common.tasks import store
    from management_portal.resources.registration import task_table

    table = task_table()
    where = " WHERE kind='resource-registration' AND subject=%s"
    with store.database().transaction() as conn:
        if fault == 'missing':
            cursor = conn.execute(f'DELETE FROM {table}' + where, (ARTICLE,))
        elif fault == 'deleted':
            cursor = conn.execute(f'DELETE FROM {deletions.table()} WHERE kind=%s AND resource_id=%s',
                                  ('article', ARTICLE))
        else:
            statement, args = {
                'fingerprint': ("payload=jsonb_set(payload,'{fingerprint}',to_jsonb(%s::text))", ('f' * 64,)),
                'resource_type': ("payload=jsonb_set(payload,'{resource_type}',to_jsonb(%s::text))", ('repo',)),
                'actor': ('actor=%s', (ACTOR,)),
                'resource_id': ('subject=%s', ('article_444444444444',)),
                'completed': ("state='queued',ended_at=NULL", ()),
            }[fault]
            cursor = conn.execute(f'UPDATE {table} SET {statement}' + where, (*args, ARTICLE))
        assert cursor.rowcount == 1
