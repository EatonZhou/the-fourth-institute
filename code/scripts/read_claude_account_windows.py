"""Read a registered subscription with its installed SDK while its daemon drains."""
import asyncio
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from management_portal.execution.providers.claude_account_usage import ClaudeAccountUsage
from management_portal.execution.providers.claude_provider_catalog import profile


async def main(route):
    account = profile(route)
    usage = ClaudeAccountUsage()
    key = (route, str(account["config_dir"]))
    await usage._refresh(account, key)
    return usage.snapshot(*key)


if __name__ == "__main__":
    print(json.dumps(asyncio.run(main(sys.argv[1]))))
