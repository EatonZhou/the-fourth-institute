"""Shared test fixtures for knowledge file create."""

import pytest
from tests.support.knowledge_move_action_test_support import move_service


@pytest.fixture
def file_service(move_service):
    return move_service
