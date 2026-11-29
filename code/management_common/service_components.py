"""Built-in service launchers; other functional services supply an instance program."""
import re

# Names accepted by the human-facing restart command. These are command
# labels, while MODULES below contains the instance component identities.
RESTART_COMPONENTS = ('web', 'resource', 'execution-service', 'execution-worker', 'lineage')

FUNCTIONAL_MODULES = {
    # Application services participate in code activation when installed.
    'telepus-telegram-router': 'management_portal.telepus.router_service',
    'telepus-portal-refresh': 'management_portal.telepus.refresh_service',
    'telepus-weixin-router': 'management_portal.telepus.weixin_service',
}

MODULES = {
    **FUNCTIONAL_MODULES,
    'resource': 'management_portal.resources.server',
    'execution': 'management_portal.execution.service',
    'society': 'management_portal.society_service.server',
    'worker': 'management_portal.execution.worker_manager',
    'kimi': 'management_portal.kimi_code_server',
    'kimi-code': 'management_portal.kimi_code_server',
    'claude': 'management_portal.claude_code_daemon',
    'claude-code': 'management_portal.claude_code_daemon',
    'gateway': 'management_portal.portal_deployment_router',
    'ai-socket-relay': 'management_portal.ai_socket_relay',
}


def is_builtin(component: str) -> bool:
    return component in {'postgres', 'nats', 'web', 'dev-web', *MODULES} or bool(
        re.fullmatch(r'(?:codex-app-server|kimi-account|antigravity-account|claude-account)@[A-Za-z0-9_-]+', component))
