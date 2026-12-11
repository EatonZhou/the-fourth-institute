"""Provider-neutral native account configuration instructions."""

from management_common.background_observation import BackgroundObservation

from ..providers.account_operations import account_operation, unsupported, validate_fields


def _new_observations():
    return BackgroundObservation("native-account-configuration", ttl=2)


_observations = _new_observations()


def get_configuration(inv):
    row, operation = account_operation(inv.argument("account_id"), "configuration")
    include_references = bool(inv.argument("include_provider_references"))
    if include_references and not operation.references:
        raise unsupported("configuration_references")
    key = (row["account_id"], row["provider"], row.get("version"), row.get("created_at"), include_references)
    return _observations.read(key, lambda: operation(row, include_references=include_references),
                              cold={"configuration": {"status": "loading"}},
                              failed={"configuration": {"status": "unavailable"}})


def update_configuration(inv):
    account_id = inv.argument("account_id")
    row, operation = account_operation(account_id, "configuration")
    changes = validate_fields(inv.argument("changes"), operation.schema, argument="changes")
    global _observations
    try:
        return operation(row, changes=changes, expected_version=inv.expected_version_for(account_id))
    finally:
        # A native write may succeed even if its acknowledgement fails.
        # In-flight reads publish only into their original generation.
        _observations = _new_observations()


HANDLERS = {
    "GetProviderAccountConfiguration": get_configuration,
    "UpdateProviderAccountConfiguration": update_configuration,
}
