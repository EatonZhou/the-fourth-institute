"""Resource-owned scan suppression and explicit Repo recovery records.

Suppression lifetimes and recovery evidence remain separate keyed facts.
"""
from .registry_import import RegistrationRecords


TABLE = 'registration_control_records'
KINDS = ('auto_registration_ignore','repo_registration_recoveries')


def validate(document):
    if not isinstance(document, dict):
        raise ValueError("Registration control record must be an object")


_records = RegistrationRecords(
    dict.fromkeys(KINDS, TABLE), "", frozenset(), "Restored registration control facts disagree",
)
initialize = _records.initialize
import_restored = _records.restore
