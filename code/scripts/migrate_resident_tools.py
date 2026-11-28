"""One-time maintenance entry, run only inside the release writer barrier.

Remove this script and its old-shape reader after verified migration. Git and
the private per-record receipt retain the maintenance evidence.
"""
import argparse
import json
import os
from pathlib import Path
import sys

if str(Path(__file__).resolve().parents[1]) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def run(receipt):
    from management_portal.society_service.resident_tool_migration import migrate
    result = migrate()
    path = Path(receipt)
    path.parent.mkdir(parents=True, exist_ok=True)
    with os.fdopen(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), 'w') as stream:
        json.dump(result, stream, ensure_ascii=False, indent=2)
        stream.write('\n')
    return {'updated_residents': result['updated_residents'],
            'mcp_tool_count': len(result['mcp_tools']), 'receipt': str(path)}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--receipt', required=True)
    args = parser.parse_args()
    print(json.dumps(run(args.receipt)))
