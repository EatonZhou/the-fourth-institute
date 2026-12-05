"""Bookmarks and UI associations refer to typed IDs in surface-specific forms."""
from management_common.state.derived import Reference, cleanup

_AMA = "('lineage-workbench.personal-ama','lineage-workbench.personal-assistant'," \
       "'resident-invocations','resident-invocation-creations','resident-invocation-lineages'," \
       "'resident-recommendation','paper.conversations','paper.research.slots')"

RULES = (
    *(Reference('portal_avatars.avatars', kind,
                f"t.subject_kind='{kind}' AND t.subject=d.resource_id")
      for kind in ('resident', 'user')),
    *(Reference('portal_avatars.avatars', kind,
                "t.subject_kind='scope' AND t.subject=d.kind || ':' || d.resource_id")
      for kind in ('lineage', 'project')),
    *(Reference('portal_ui.associations', kind,
                f"(t.namespace IN {_AMA} AND t.value_json->>'{kind}_id'=d.resource_id) OR " +
                ("t.actor=d.resource_id" if kind == 'resident' else
                 "(t.namespace='lineage.hatg-view' AND t.association_key=d.resource_id)"))
      for kind in ('resident', 'lineage')),
    Reference('portal_ui.associations', 'paper',
              "(t.namespace='paper-highlights' AND split_part(t.association_key,':',1)=d.resource_id) OR "
              "(t.namespace='paper.research.materials' AND t.value_json->>'paper_id'=d.resource_id)"),
    Reference('portal_ui.associations', 'workbench',
              "t.namespace='workbench.saved-layouts' AND t.value_json->>'workbenchId'=d.resource_id"),
    Reference('portal_ui.associations', 'user', 't.actor=d.resource_id'),
    Reference('portal_ui.favorites', '*',
              "t.surface='resource' AND split_part(t.target_id,'/',1)=d.resource_id "
              "AND substring(d.resource_id from '^([a-z][a-z_0-9]*)_[0-9a-f]{12}$')=d.kind"),
    *(Reference('portal_ui.favorites', kind,
                "(t.surface=d.kind AND t.target_id=d.resource_id) OR "
                "(t.surface='lineage' AND t.target_id=d.kind || ':' || d.resource_id)" +
                (" OR t.actor=d.resource_id" if kind == 'resident' else ''))
      for kind in ('resident', 'lineage', 'workbench', 'paper', 'project')),
    Reference('portal_ui.favorites', 'user', 't.actor=d.resource_id'),
)


def cleanup_objects(objects, cause):
    cleanup(RULES, objects)


def orphan_avatar_predicate():
    """Resolve each avatar subject against its current typed owner, including pre-ledger IDs."""
    from management_common.state.registry import physical_name
    residents = physical_name("society.residents")
    lineages = physical_name("society.lineages")
    users = physical_name("portal_identity.user_accounts")
    projects = physical_name("resource_registry.project_registration_records")
    return f"""(t.subject_kind='resident' AND NOT EXISTS
                    (SELECT 1 FROM {residents} r WHERE r.resident_id=t.subject))
        OR (t.subject_kind='user' AND NOT EXISTS
                    (SELECT 1 FROM {users} u WHERE u.username=t.subject))
        OR (t.subject_kind='scope' AND left(t.subject,8)='lineage:' AND NOT EXISTS
                    (SELECT 1 FROM {lineages} l WHERE 'lineage:' || l.lineage_id=t.subject))
        OR (t.subject_kind='scope' AND left(t.subject,8)='project:' AND EXISTS
                    (SELECT 1 FROM {projects} p WHERE p.collection='project_registry' AND p.document_id='projects'
                       AND jsonb_typeof(p.document_json->'projects')='array') AND NOT EXISTS
                    (SELECT 1 FROM {projects} p CROSS JOIN LATERAL
                        jsonb_array_elements(p.document_json->'projects') obj
                     WHERE p.collection='project_registry' AND p.document_id='projects'
                       AND 'project:' || (obj->>'id')=t.subject))"""
