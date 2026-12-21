"""Shared test fixtures for paper translation auto chain."""

from tests.support.paper_translation_kimi_api_test_support import Registry
from tests.support.paper_translation_service_test_support import configure
from management_portal.features.paper.translation_kimi_api import configuration
from management_portal.features.paper.translation_google import GoogleTimeout


def failure(kind='connection_refused',status=None,code=''):
    return {'status':'failed','result':{'error_code':code,'error':'synthetic failure','error_details':{'provider_transport':{'schema':'tfi.provider-transport','source':'recorded_http_transport','error_kind':kind,'response':{'http_status':status}}}}}


def setup(owner,snapshot=None):
    configure(owner, 'kimi', configuration=lambda _: configuration(Registry()))
    owner.catalog.by_name['google'].transport.fail=GoogleTimeout(3000)
    owner.execution.status=lambda execution_id,**kw: (snapshot or failure()) if owner.execution.requests[execution_id].provider=='deepseek_primary' else {'status':'completed','result':{'output':{'message':'最终译文','response':{'model':'wire-kimi'}}}}
