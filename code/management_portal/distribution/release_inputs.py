"""Normalize new release selections and encode immutable run inputs."""

from copy import deepcopy
import re

from management_common.canonical_json import canonical_json, canonical_json_digest

from .lineage_options import normalize_preferences
from .native_switches import FIELD, minimal_site_config


def canonical(value):
    return canonical_json(value, allow_nan=False)


def digest(value):
    return canonical_json_digest(value, allow_nan=False)


def normalize_snapshot(snapshot):
    """Save a single map for new configs/runs; never mutate historical records."""
    value = deepcopy(snapshot)
    if 'resource_lineage_options' in value:
        value['resource_lineage_options'] = normalize_preferences(value['resource_lineage_options'])
    if FIELD in value:
        value[FIELD] = minimal_site_config(value[FIELD])
    retired = {'optional_features', 'categories', 'projects_page', 'test_view',
               'legacy_mandatory_content', 'feature_states_origin'}
    if retired.intersection(value):
        raise ValueError('Convert the saved release selection before using it with this package')
    states = value.setdefault('feature_states', {})
    if not isinstance(states, dict):
        raise ValueError('feature_states must be an object')
    for identity, state in states.items():
        if not isinstance(identity, str) or not re.fullmatch(r'[a-z][a-z0-9_:.-]{0,127}', identity) or not isinstance(state, dict) or set(state) - {'included','default_enabled'}:
            raise ValueError('Invalid feature state')
        if any(state.get(key) is not None and type(state[key]) is not bool for key in ('included','default_enabled')):
            raise ValueError('Feature included/default_enabled must be boolean or null')
        states[identity] = {'included': state.get('included'), 'default_enabled': state.get('default_enabled')}
    return value
