"""Shared execution policy, including local projections of workflow switches.

Lineage owns installed workflow switches. Projection writes never call back
into Lineage or change Provider transport lifecycles.
"""

from management_common.distribution.features import included
from management_common.portal.database import portal_database
from management_portal.hatg.configuration_contracts import RETENTION_DAYS


WORKFLOW_SETTING_FIELDS = {
    'system:request-timing:enabled': 'provider_timing_proxy_enabled',
}
SETTING_WORKFLOW_KEYS = {
    'model_request_timing_enabled': 'system:request-timing:enabled',
}


class ExecutionSettings:
    def __init__(self, database=None, *, initialize=True):
        self.database = database or portal_database(schema='execution_runtime')

    @staticmethod
    def install_tables(connection):
        connection.execute('''CREATE TABLE IF NOT EXISTS service_settings (
            singleton INTEGER PRIMARY KEY CHECK (singleton = 1),
            provider_timing_proxy_enabled BOOLEAN NOT NULL,
            managed_workflow_keys TEXT[] NOT NULL DEFAULT ARRAY[]::TEXT[],
            harness_retention_days INTEGER NOT NULL DEFAULT 30
        )''')
        connection.execute('''INSERT INTO service_settings(singleton, provider_timing_proxy_enabled)
            VALUES (1, %s) ON CONFLICT (singleton) DO NOTHING''', (included('model_request_timing'),))

    def get(self):
        with self.database.transaction() as connection:
            row = connection.execute('SELECT provider_timing_proxy_enabled, '
                                     + ', '.join(RETENTION_DAYS) + ' FROM service_settings WHERE singleton = 1').fetchone()
            return {
                'model_request_timing_enabled': included('model_request_timing') and (not row or bool(row['provider_timing_proxy_enabled'])),
                **{name: int(row[name]) if row else default
                   for name, (_minimum, _maximum, default) in RETENTION_DAYS.items()},
            }

    def model_request_timing_enabled(self):
        if not included('model_request_timing'):
            return False
        with self.database.transaction() as connection:
            row = connection.execute('SELECT provider_timing_proxy_enabled FROM service_settings WHERE singleton = 1').fetchone()
            return bool(row['provider_timing_proxy_enabled']) if row else True


    def update_retention(self, changes):
        """Set retention periods; validated as a whole before any is written."""
        if not isinstance(changes, dict) or not changes or set(changes) - RETENTION_DAYS.keys():
            raise ValueError('expected retention fields')
        for name, days in changes.items():
            minimum, maximum, _default = RETENTION_DAYS[name]
            if type(days) is not int or not minimum <= days <= maximum:
                raise ValueError(f'{name} must be an integer from {minimum} to {maximum}')
        with self.database.transaction() as connection:
            connection.execute('UPDATE service_settings SET ' + ', '.join(f'{name} = %s' for name in changes)
                               + ' WHERE singleton = 1', tuple(changes.values()))
        return self.get()

    def managed_workflow_keys(self):
        """Binding provenance only; an absent key has never been projected."""
        with self.database.transaction() as connection:
            row = connection.execute('SELECT managed_workflow_keys FROM service_settings WHERE singleton = 1').fetchone()
            return set(row['managed_workflow_keys']) if row else set()

    def project_workflow_switch(self, client_key, enabled):
        """Persist an installed Event's effective open state, locally only.

        The caller owns binding discovery, serialization and deletion: an
        absent never-installed binding leaves settings alone; removing an
        installed Event projects False. Reconciliation is idempotent.
        """
        if type(enabled) is not bool:
            raise ValueError('workflow enabled must be a boolean')
        if client_key not in WORKFLOW_SETTING_FIELDS:
            raise ValueError('unknown execution workflow switch')
        with self.database.transaction() as connection:
            self._set(connection, client_key, enabled)
            connection.execute('''UPDATE service_settings SET
                managed_workflow_keys = array_append(managed_workflow_keys, %s)
                WHERE singleton = 1 AND NOT (%s = ANY(managed_workflow_keys))''', (client_key, client_key))
        return self.get()

    @staticmethod
    def _set(connection, client_key, enabled):
        if enabled and not included('model_request_timing'):
            raise ValueError('Feature not included in this distribution: model_request_timing')
        connection.execute('UPDATE service_settings SET provider_timing_proxy_enabled = %s WHERE singleton = 1', (enabled,))

    def update(self, enabled):
        return self.update_unmanaged({'model_request_timing_enabled': enabled})

    def update_unmanaged(self, changes):
        """Compatibility before installation; never claims a workflow key."""
        if not isinstance(changes, dict) or not changes or set(changes) - SETTING_WORKFLOW_KEYS.keys():
            raise ValueError('expected execution setting fields')
        if any(type(enabled) is not bool for enabled in changes.values()):
            raise ValueError('execution settings must be boolean')
        with self.database.transaction() as connection:
            row = connection.execute('SELECT managed_workflow_keys FROM service_settings WHERE singleton = 1 FOR UPDATE').fetchone()
            managed = set(row['managed_workflow_keys']) if row else set()
            if managed.intersection(SETTING_WORKFLOW_KEYS[field] for field in changes):
                raise ValueError('setting is managed by a Lineage Event; use SetComponentPaused')
            for field, enabled in changes.items():
                self._set(connection, SETTING_WORKFLOW_KEYS[field], enabled)
        return self.get()
