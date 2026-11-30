"""Shared test fixtures for feature switch mapping."""



def site():
    return {"site_name": "keep", "deployment": {
        "pulse": {"lineage_id": "lineage_custom", "event_source_ids": ["event_daily", "event_manual"], "private_unrelated": "not exported"},
        "development_projection": {"lineage_id": "lineage_custom", "architecture_audit_effect_id": "effect_custom"}}}


def definitions():
    components = [("event_daily", "event_source"), ("event_manual", "event_source"), ("effect_custom", "effect")]
    return {("lineage", "lineages"): [{"lineage_id": "lineage_custom"}],
            ("lineage", "lineage_nodes"): [{"lineage_id": "lineage_custom", "node_id": cid, "node_type": kind} for cid, kind in components],
            ("lineage", "lineage_components"): [{"node_id": cid, "config_json": {}} for cid, _ in components]}
