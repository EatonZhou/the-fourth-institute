"""Shared test fixtures for creation writer ownership."""

import hashlib


def _creation_key(actor, operation):
    return 'resource-create:' + hashlib.sha256((actor + '\0workspace:' + operation).encode()).hexdigest()
