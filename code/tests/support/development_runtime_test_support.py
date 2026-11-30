"""Shared test fixtures for development runtime."""

import json


def write_pair(root):
    from tests.support.instance_test_support import write_instance
    write_instance(root)
    path = root / 'instance.json'
    document = json.loads(path.read_text())
    document['deployments']['dev'] = dict(document['deployments']['release'], kind='dev', web_port=19001)
    document['network']['entry_port'] = 19000
    document['services']['components'] += ['dev-web', 'gateway']
    path.write_text(json.dumps(document))
    return root
