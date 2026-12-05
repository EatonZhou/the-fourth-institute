"""Root type fields for explicitly selected offline report and application files."""
# Each tuple names fields supplied by the issuing component. Never recurse into
# a report's payload, user text, references, signed artifacts or attachments.
REPORT_FIELDS = {
    'tfi.portal-tau-helper-cleanup.v1': ('checked_at_epoch', 'terminated_pids'),
    'tfi.resident_watchboard.v1': ('layout', 'title'),
    'tfi.resident_watchboard_script.v1': ('id',),
    'tfi.resident_watchboard_status.v1': ('state',),
    'tfi.projection.v2': ('sidebar',),
    'tfi.portal-architecture-audit.v1': ('commit', 'model_version'),
    'tfi.scheduled_triggered_monitor.v1': ('generated_at', 'items', 'lineage_errors'),
    'tfi.permission-scheme.v2': ('scheme_id', 'trees', 'entries'),
    'tfi.paper.collector.result.v1': ('job_id', 'status', 'papers'),
    'tfi.paper.figure-explanation.result.v1': ('paper_id', 'figure_id', 'status'),
    'tfi.resident-assembly.v1': ('resident_id', 'execution_id', 'tools'),
    'tfi.entitlement-attribution.v1': ('generated_at', 'since', 'until', 'accounts'),
    'tfi.provider-daily-run.v1': ('provider_usage_refresh_requested',),
    'tfi.provider-weekly-usage.v1': ('since', 'until', 'accounts'),
    'tfi.provider-usage-artifacts.v1': ('generated_at', 'artifacts', 'sha256'),
    'tfi.windows-native-cli.v1': ('source_commit',),
    'tfi.windows-native-smoke.v1': ('status', 'exe_sha256'),
    'tfi.windows-package.v1': ('target', 'native_verification'),
    'tfi.windows-tau-preflight.v1': ('source_commit', 'platform'),
    'tfi.macos-package.v1': ('target', 'source_commit', 'source_dirty'),
    'tfi.paper.ccf_refresh.v1': ('started_at', 'finished_at'),
    'tfi.paper.ccf_retry.v1': ('source_report',),
    'tfi.paper-task-material.v1': ('paper_id', 'job_id', 'sha256', 'size_bytes', 'metadata'),
    'tfi.paper.v1': ('paper_id',),
    'tfi.paper.figure-explanation.commit.v1': ('commit_id', 'paper_id'),
    'tfi.portal-stage-content.v1': ('report_sources', 'item_links', 'improvement_details'),
    'tfi.portal-stage-index.v1': ('schema_ref', 'content_ref', 'report_refs'),
    'tfi.portal-tau-report.v2': ('campaign_id', 'status'),
    'tfi.portal-tau-residents.v1': ('assignments',),
    'tfi.tau-browser-lease.v1': ('tree_id', 'token', 'evidence_dir'),
    'tfi.tau-invocation-checkpoint.v1': ('handle', 'safe_to_cleanup'),
    'tfi.pytest-container-cleanup.v1': ('name', 'complete'),
    'tfi.test-run-plan.v2': ('plan_id', 'request'),
    'tfi.instance_update.v1': ('id', 'instance_id', 'code'),
}


def convert_report(document):
    for old, fields in REPORT_FIELDS.items():
        current = old.rsplit('.v', 1)[0]
        if document.get('schema') in (old, current):
            if not all(key in document for key in fields):
                raise ValueError('Missing owner fields for ' + current)
            document['schema'] = current
            return True
    return False
