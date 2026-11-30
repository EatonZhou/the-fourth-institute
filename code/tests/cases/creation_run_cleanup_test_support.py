"""Shared test fixtures for creation run cleanup."""

from management_common.resource_lifecycle import LifecycleStore
from management_portal.resources.creation import Creation


def open_scope():
    store = LifecycleStore()
    return store, store.open('failed-request', actor='alice', run_id='run-failed', case_id='create')


def attempt(target):
    return Creation('paper_121212121212', actor='alice', payload={}, operation_id='failed-request')
