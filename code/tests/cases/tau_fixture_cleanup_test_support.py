"""Shared test fixtures for tau fixture cleanup."""



def allocate(root, *ids):
    """Test owners record actual allocations, not just a handwritten manifest."""
    from management_common.resource_lifecycle import LifecycleStore, lifecycle_scope, record_allocation
    scope = LifecycleStore().open(str(root.resolve()), actor='test-actor', run_id='fixture-test', case_id='cleanup')
    with lifecycle_scope(scope, actor='test-actor'):
        for rid in ids:
            record_allocation(rid)
    return scope
