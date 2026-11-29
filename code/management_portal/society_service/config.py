from management_common.runtime_configuration import configuration
from management_common.society_rpc_client import society_service_socket as society_service_socket


def society_service_mode() -> str:
    return configuration().service_mode('society')
