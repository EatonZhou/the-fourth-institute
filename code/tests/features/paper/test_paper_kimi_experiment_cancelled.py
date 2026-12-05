"""The retained cache guard keeps the subscription experiment closed.

Removed ISA entrypoints are covered by test_hatg_instruction_discovery.py::
test_retired_translation_has_no_declaration_handler_or_callable_alias.


:module: workflow.paper
"""
import pytest


def test_verified_experiment_has_no_entry_point():
    from management_portal.features.paper.translation_cache import TranslationCache
    assert not hasattr(TranslationCache, "request_verified")
