from pathlib import Path
from management_common.runtime_configuration import configuration
from management_common.rpc_auth import rpc_signing_key_file as resource_rpc_signing_key_file


def resource_service_mode() -> str:
    return configuration().service_mode('resource')


def resource_service_socket() -> Path:
    return configuration().service_socket('resource')


def resource_database_schema() -> str:
    return configuration().resource_schema
