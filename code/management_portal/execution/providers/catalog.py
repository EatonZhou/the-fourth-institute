"""Composition root for native Agent backends; callers consume declarations.

Native SDKs, route parsing and model constraints stay behind these adapters.
Adding a backend must not add provider tests to Resident or ExecutionRuntime.
"""
import logging
from collections import UserDict
from dataclasses import dataclass, field, replace
from .session_features import session_features_enabled
from importlib import import_module
from typing import Any

from .account_operations import AccountOperation, LoginProfile

from ..harness.capabilities import ACTIVE_TURN_INPUT, AUTO_COMPACT_THRESHOLD, CONTEXT_USAGE_EVENTS, ERROR_CONTINUATION, INPUT_IMAGE_DETAIL, NATIVE_IMAGE_INPUT, NATIVE_MCP, NATIVE_TOOL_EVENTS, PORTAL_TOOLS, SUBAGENT_EVENTS, SUBAGENT_STOP, SUBAGENTS, TURN_REASONING_EFFORT

LOGGER = logging.getLogger(__name__)

# The slash commands a Provider's session may answer, in menu order.  Which
# of them it answers follows from what it declares (``native_commands``).
NATIVE_COMMANDS = ("status", "goal", "plan", "model", "fast", "permissions", "compact")

NATIVE_LOGIN = 'management_portal.execution.accounts.login.native_login'
KIMI_LOGIN_SCHEMA = {
    "type": "object", "additionalProperties": False,
    "properties": {"region": {
        "type": "string", "default": "mainland-cn",
        "oneOf": [{"const": "mainland-cn", "title": "中国区"}, {"const": "global", "title": "国际区"}],
    }},
}
CODEX_CONFIGURATION_SCHEMA = {
    "type": "object", "additionalProperties": False, "required": ["model_provider"],
    "properties": {"model_provider": {"type": "string", "pattern": r"^[A-Za-z0-9_-]{1,80}(?![\s\S])"}},
}


@dataclass(frozen=True)
class AgentProvider:
    # The one name of this Provider: ISA arguments, a Resident's backend,
    # execution requests, usage and on-disk runtime folders all use it.
    provider: str
    label: str
    operations: frozenset[str]
    runtime_settings: tuple[str, ...]
    catalog_module: str = ""
    default_route: str = ""
    media: bool = False
    active_turn_input: bool = False
    account_adapter: str = ""
    options_adapter: str = "NativeOptions"
    accepts_routes: bool = True
    resume_without_session: bool = False
    native_review: bool = False
    native_goals: bool = False
    session_commands: tuple[str, ...] = ()
    native_questions: bool = False
    local_catalog: bool = True
    session_model_default: bool = False
    # The Provider's Backend, as ``module.Class`` (``build_backend``).
    adapter: str = ""
    runtime_package: str = ""
    # Where a Resident's resident.md travels: ``user_prompt`` in front of the
    # turn's user message, or ``system_instructions`` with Portal's system
    # instructions (resident_execution_provider.INITIAL_INSTRUCTION_TRANSPORTS,
    # ``initial_instructions_transport_for``).
    initial_instructions_transport: str = "user_prompt"
    # Portal's system instructions reach this Provider as process
    # configuration its session history does not keep: Claude Code is given
    # its system prompt anew at every CLI start, and a resumed process given
    # none runs with an empty one.  Every turn sends the same instructions, so
    # every process of the session has them and the daemon reuses the process
    # from one turn to the next.
    system_context_every_turn: bool = False
    system_context_survives_compaction: bool = False
    image_input_transport: str = "native"
    # The Backend can receive an inherited context and compact it before the
    # first turn, so a Fork may start from a compacted copy of its source.
    seeded_compaction: bool = False
    # A Worker handover leaves the running turn to the Provider's own process:
    # the leaving Worker detaches without interrupting it, and the next
    # Worker attaches to the same turn (same session and turn id).  A turn
    # that is no longer running follows that Adapter's recovery protocol.
    # A durable session/id alone does not prove this capability: ACP cannot
    # reattach an unfinished prompt. Such turns must drain in their owner.
    handover_keeps_turn: bool = False
    # What the Agent Harness may rely on in this Backend's Adapter, beyond the
    # fields above (names and meanings in ``harness_capabilities``).  The
    # Harness enables a feature only when the capabilities it needs are here.
    harness: frozenset[str] = frozenset()
    # A new Resident of this Provider may start subagents (needs ``subagents``).
    subagents_by_default: bool = False
    # The service the model requests go to (``provider_egress.UPSTREAMS``); a
    # route's catalog may name another (``upstream_provider``), as Claude
    # Code's DeepSeek routes do.
    upstream: str = ""
    # The Model API wire protocol (``ai_provider_registry.HARNESS_PROTOCOLS``)
    # an ``api_profile`` account of this Provider speaks; "" when its API-key
    # routes are fixed to one service.
    api_protocol: str = ""
    api_protocol_conversion: bool = False
    # A session keeps the Portal tools it started with: resuming or forking
    # it cannot add one, so a session started without a required tool needs
    # a new one (``session_tools``).
    session_tools_fixed: bool = False
    # Shared native hosts expose Resident environment data through the turn's tool gateway.
    session_environment_via_tool: bool = False
    # Where the Provider keeps Portal's system instructions, as the prompt
    # injection settings tell a user (``prompt_injection.placements``).
    system_instructions_place: str = "Provider 的系统位置"
    # Home-relative globs of the Provider's own credentials and session
    # stores; scripts Portal runs for others never see them.
    credential_globs: tuple[str, ...] = ()
    # Provider-owned function returning absolute credential/session directories.
    credential_paths_provider: str = ""
    # ``module.function(agent_data, scheduler)`` that counts the requests of
    # turns the Provider takes on its own, outside Portal's turns; the
    # ExecutionService calls it periodically.
    self_started_usage: str = ""
    # The class (in ``provider_updates``) that checks, stages and switches
    # the Provider's shared local runtime; none for a Provider Portal does
    # not install.
    runtime_updater: str = ""
    # Nominal native reading support, never per-path access or authorization.
    # Final policy belongs to the Backend (local_file_read.assess_local_file_read).
    local_file_read: bool = False
    account_operations: dict[str, AccountOperation] = field(default_factory=dict)
    # How the Provider's login program is run and read (``account_login``).
    login: LoginProfile | None = None
    # ``() -> bool``: whether this host can run the Provider's subscription accounts; none means always.
    platform_hook: str = ""
    subscription_platform_error: str = ""
    shared_service_hook: str = ""
    # ``(account, accounts) -> dict``: reads the account's subscription tier; none means it reports none.
    subscription_profile_hook: str = ""
    # The request metadata key that carries a replacement of the bound session
    # (``{"session_id", "route"}``): the next turn starts on a fresh session
    # and the binding is replaced when it succeeds.
    session_reset_key: str = ""
    session_controls_entry: str = ""
    session_controls_executable: bool = False
    previous_session_settings: dict[str, Any] = field(default_factory=dict)
    # The account check discovers the model during the check instead of
    # naming one, and runs with ``check_permission_preset``.
    check_discovers_model: bool = False
    check_permission_preset: str = ""
    scoped_lifecycle_operations: frozenset[str] = frozenset()
    compact_requires_session: bool = False
    fork_accepts_context: bool = False
    resident_tool_instructions: str = ""
    paid_session_credits: bool = False

    account_kinds: tuple[str, ...] = ()
    account_config_fields: tuple[str, ...] = ()
    request_receipt_methods: tuple[str, ...] = ()
    implicit_account_route: bool = False
    canonical_history_import: str = ""
    display_only_segment_hook: str = ""

    def display_only_segment_predicate(self):
        if self.display_only_segment_hook:
            return self._adapter_class(self.display_only_segment_hook, "")
        return None

    def supports_platform(self) -> bool:
        if not self.platform_hook:
            return True
        return bool(self._adapter_class(self.platform_hook, "")())

    def advertised_account_kinds(self, kinds: tuple[str, ...]) -> tuple[str, ...]:
        if "subscription_login" in kinds and not self.supports_platform():
            kinds = tuple(kind for kind in kinds if kind != "subscription_login")
        if "service" in kinds and self.shared_service_hook:
            configured = self._adapter_class(self.shared_service_hook, "")
            if not configured():
                kinds = tuple(kind for kind in kinds if kind != "service")
        return kinds

    @property
    def api_upstream_protocols(self):
        from management_portal.execution.providers.ai_provider_registry import AIProviderRegistry
        return (AIProviderRegistry.harness_upstream_protocols(self.api_protocol)
                if self.api_protocol_conversion else (self.api_protocol,))

    def supports_api(self, entry):
        from management_portal.execution.providers.ai_provider_registry import AIProviderRegistry
        offered = AIProviderRegistry.harness_protocols(entry)
        return not self.api_protocol or any(p in offered for p in self.api_upstream_protocols)

    def __post_init__(self) -> None:
        if self.subagents_by_default and SUBAGENTS not in self.harness:
            raise ValueError(f"{self.provider} cannot start subagents by default without the subagents capability")

    def allows_subagents(self, options: Any) -> bool:
        """Whether a turn with these runtime options lets the model start subagents."""

        value = options.get("allow_subagents", self.subagents_by_default) if isinstance(options, dict) else False
        return SUBAGENTS in self.harness and value is not False

    def native_commands(self) -> tuple[str, ...]:
        """The slash commands this Provider's session answers, from what it declares."""

        offered = {
            "status": True,
            "goal": self.native_goals,
            "plan": "collaboration_mode" in self.runtime_settings,
            "model": "model" in self.runtime_settings,
            "fast": "service_tier" in self.runtime_settings,
            "permissions": "permissions" in self.runtime_settings,
            "compact": "compact" in self.operations,
        }
        return tuple(name for name in NATIVE_COMMANDS if offered[name]) + self.session_commands

    def upstream_for(self, route: str = "") -> str:
        """The service this route sends its model requests to."""

        if not self.catalog_module:
            hook = self._account_hook("route_upstream")
            return (hook(route) if hook else "") or self.upstream
        try:
            return str(self.catalog(route).get("upstream_provider") or self.upstream)
        except (KeyError, ValueError):  # an unknown or disabled route keeps the Provider's own service
            return self.upstream
        except Exception:  # noqa: BLE001 - an unreadable catalog keeps the Provider's own service
            LOGGER.warning("%s route %r catalog unreadable; using %s", self.provider, route, self.upstream, exc_info=True)
            return self.upstream

    def harness_capabilities(self, route: str = "") -> frozenset[str]:
        """Every Harness capability of this Backend, for the given route."""

        capabilities = set(self.harness)
        if self.active_turn_input:
            capabilities.add(ACTIVE_TURN_INPUT)
        if self.media and self.image_input_transport == "native" and self._route_takes_images(route):
            capabilities.add(NATIVE_IMAGE_INPUT)
        return frozenset(capabilities)

    def _route_takes_images(self, route: str) -> bool:
        """Some Backends reach several model routes; not all of them read images."""

        if not self.catalog_module:
            hook = self._account_hook("route_takes_images")
            return hook(route) if hook else True
        try:
            return bool(self.capability_catalog(route)["capabilities"]["media"])
        except (KeyError, ValueError):  # an unknown route, or one that declares no media, offers no image input
            return False
        except Exception:  # noqa: BLE001 - an unreadable catalog offers no image input
            LOGGER.warning("%s route %r catalog unreadable; no image input", self.provider, route, exc_info=True)
            return False

    @property
    def subscription_profile_reader(self):
        return self._account_hook("read_subscription_profile")

    def _account_hook(self, name: str):
        """A route-level answer from a Provider without a catalog module, if its account adapter gives one."""

        if not self.account_adapter:
            return None
        return getattr(self._adapter_class(self.account_adapter, 'management_portal.execution.accounts.adapters'), name, None)

    @staticmethod
    def _adapter_class(path: str, default_module: str):
        module, _, name = path.rpartition(".")
        return getattr(import_module(module or default_module), name or path)

    def runtime_adapter(self):
        return self._adapter_class(self.options_adapter, 'management_portal.execution.native.options')()

    def updater(self):
        """The Provider's runtime updater, ``None`` when Portal does not install its runtime."""

        if not self.runtime_updater:
            return None
        return self._adapter_class(self.runtime_updater, 'management_portal.execution.providers.updates')()

    def self_started_usage_counter(self):
        """The function counting the turns the Provider takes on its own, ``None`` when it takes none."""

        if not self.self_started_usage:
            return None
        module, _, name = self.self_started_usage.rpartition(".")
        return getattr(import_module(module), name)

    def runtime_capabilities(self) -> dict[str, Any]:
        return {**self.runtime_adapter().capabilities(self), "native_questions": self.native_questions,
                "session_model_default": self.session_model_default}

    def backend_class(self):
        module, _, name = self.adapter.rpartition(".")
        return getattr(import_module(module), name)

    def build_backend(self):
        return self.backend_class()()

    def unqualified_route(self) -> str:
        """The route a request that names none runs on: the declared default, else the catalog module's own choice."""
        if self.default_route or not self.catalog_module:
            return self.default_route
        choose = getattr(import_module(self.catalog_module), "unqualified_route", None)
        try:
            return choose() if callable(choose) else ""
        except ValueError:  # no account is registered; the route's own lookup explains it
            return ""

    def capability_catalog(self, route: str = "") -> dict[str, Any]:
        """Passive capability facts; native discovery belongs to the catalog owner."""
        if self.catalog_module:
            module = import_module(self.catalog_module)
            return getattr(module, "catalog_snapshot", module.catalog)(route or self.unqualified_route())
        return self.catalog(route)

    def catalog(self, route: str = "") -> dict[str, Any]:
        if not self.catalog_module:
            from ..accounts import adapters as account_adapters
            adapter = getattr(account_adapters, self.account_adapter)()
            return adapter.catalog(adapter.resolve(route, {}))
        return import_module(self.catalog_module).catalog(route or self.unqualified_route())

    def routes(self) -> list[dict[str, Any]]:
        return import_module(self.catalog_module).routes() if self.catalog_module else []

    def validate_settings(self, route: str, model: str, effort: str = "") -> tuple[str, str]:
        catalog = self.catalog(route)
        model = model or catalog.get("default_model", "")
        if model not in catalog.get("models", ()):
            raise ValueError(f"Model {model!r} is not enabled for {self.label}")
        if effort and effort not in catalog.get("efforts_by_model", {}).get(model, []):
            raise ValueError(f"Effort {effort!r} is not supported for {model!r}")
        return model, effort


class ProviderCatalog(UserDict):
    """Keep menus and admission in step with the atomically selected runtime."""
    def __init__(self, definitions):
        super().__init__(definitions)
        self.previous = {name: replace(p, session_commands=(), **p.previous_session_settings)
                         for name, p in definitions.items()}
        self.original = definitions

    def supports_paid_session_credits(self, name: str) -> bool:
        provider = self.declaration(name)
        return bool(provider and provider.paid_session_credits)

    def declaration(self, name: str) -> AgentProvider | None:
        """Read the registered adapter declaration without inspecting the active runtime."""
        return self.data.get(name)

    def __getitem__(self, name):
        definition = self.data[name]
        if self.original.get(name) is definition and not session_features_enabled(name):
            definition = self.previous[name]
        return definition


AGENT_PROVIDERS = ProviderCatalog({
    p.provider: p for p in (
        AgentProvider("antigravity", "Google Antigravity", frozenset({"create", "turn", "compact", "release"}),
                      ("model", "permissions", "collaboration_mode"), 'management_portal.execution.providers.antigravity_accounts',
                      account_kinds=('subscription_login',),
                      active_turn_input=True, media=True,
                      account_adapter="AntigravityAccounts", session_model_default=True,
                      adapter='management_portal.execution.providers.antigravity.cli_backend.AntigravityCliBackend',
                      options_adapter='management_portal.execution.providers.antigravity.backend.AntigravityOptions',
                      initial_instructions_transport="system_instructions", system_context_every_turn=True,
                      harness=frozenset({PORTAL_TOOLS, NATIVE_TOOL_EVENTS, CONTEXT_USAGE_EVENTS}),
                      upstream="google",
                      account_operations={"login": AccountOperation(
                          NATIVE_LOGIN, authorization_kind="callback_url",
                          authorization_hint="使用 Google 登录后，若浏览器无法打开 localhost，请粘贴地址栏中的完整回调 URL。",
                      )},
                      login=LoginProfile(
                          home_env="GEMINI_HOME", hosts=("accounts.google.com",),
                          command_hook='management_portal.execution.providers.antigravity_accounts.login_command',
                          environment_hook='management_portal.execution.providers.antigravity_runtime.credential_environment',
                          logged_in_hook='management_portal.execution.providers.antigravity_accounts.logged_in',
                          error_hook='management_portal.execution.providers.antigravity_accounts.login_error',
                      ),
                      platform_hook="management_common.antigravity_platform.supports_account_isolation",
                      subscription_platform_error="当前平台暂不支持 Antigravity 订阅账号，未创建账号登记",
                      subscription_profile_hook='management_portal.execution.providers.antigravity_accounts.read_subscription_profile',
                      session_reset_key="antigravity_session_reset", compact_requires_session=True,
                      resident_tool_instructions=(
                          "以当前 Resident 身份操作 Portal 时使用本轮 hatg_instruction；"
                          "需要身份的命令或批量调用，用 RunScript 运行工作区脚本，通过其 Portal 客户端调用指令。"
                          "普通文件操作和不依赖身份的终端命令可用 Google 原生工具。\n"
                      ),
                      scoped_lifecycle_operations=frozenset({"create", "turn"}),
                      previous_session_settings={"runtime_settings": ("model", "permissions"), "active_turn_input": False},
                      check_discovers_model=True, check_permission_preset="portal-tools-only",
                      system_instructions_place="ACP session 的 systemPrompt.append，恢复时完整替换",
                      credential_globs=(".gemini*",),
                      session_environment_via_tool=True,
                      session_controls_entry="antigravity_runtime_current", runtime_updater='management_portal.execution.providers.antigravity_runtime.AntigravityRuntime'),
        AgentProvider("codex", "Codex", frozenset({"create", "turn", "fork", "compact", "release"}),
                      ("model", "reasoning_effort", "service_tier", "permissions", "collaboration_mode"), media=True, local_file_read=True, active_turn_input=True, adapter='management_portal.execution.providers.codex.backend.CodexBackend', account_adapter="CodexAccounts", options_adapter="CodexOptions", session_reset_key="codex_history_reset", native_questions=True, session_commands=("rename", "archive", "unarchive"), native_review=True, native_goals=True, local_catalog=False, seeded_compaction=True,
                      request_receipt_methods=("turn/start", "review/start"),
                      canonical_history_import="validated_codex_history",
                      display_only_segment_hook="management_portal.execution.providers.codex.history.is_display_only_reasoning",
                      account_kinds=('subscription_login', 'api_profile'),
                      # App-server owns the running turn and its native processes.
                      # Interrupting a follower's handover can abandon those processes.
                      handover_keeps_turn=True, upstream="openai", api_protocol="openai_responses", api_protocol_conversion=True, session_tools_fixed=True, paid_session_credits=True,
                      system_context_survives_compaction=True,
                      system_instructions_place="thread 的开发者指令，原生压缩后仍保留",
                      credential_globs=(".codex*",), session_controls_entry="codex_binary", session_controls_executable=True, runtime_updater="CodexRuntime",
                      login=LoginProfile(
                          home_env="CODEX_HOME", hosts=("auth.openai.com", "chatgpt.com"),
                          login_args=("login", "--device-auth"), status_args=("login", "status"),
                          device_code=True, npm_package="codex",
                          runtime_binary_hook='management_portal.execution.accounts.login.codex_runtime_binary',
                          after_login_hook='management_portal.execution.accounts.login.reload_codex_after_login',
                      ),
                      subscription_profile_hook="management_portal.execution.subscription_profile.read_codex_profile",
                      account_operations={
                          "login": AccountOperation(NATIVE_LOGIN),
                          "configuration": AccountOperation(
                              'management_portal.execution.providers.codex.account_configuration.configuration',
                              schema=CODEX_CONFIGURATION_SCHEMA, references=True,
                          ),
                          "usage_events": AccountOperation(
                              'management_portal.execution.providers.usage_events.codex_usage_events',
                              kinds=("subscription_login", "api_profile"),
                          ),
                      },
                      # Codex subagents stay off until a Resident turns them on.
                      # A subagent runs in a thread of its own, whose turn is interrupted alone.
                      harness=frozenset({NATIVE_MCP, CONTEXT_USAGE_EVENTS, PORTAL_TOOLS, NATIVE_TOOL_EVENTS, AUTO_COMPACT_THRESHOLD,
                                         ERROR_CONTINUATION, INPUT_IMAGE_DETAIL, TURN_REASONING_EFFORT,
                                         SUBAGENTS, SUBAGENT_EVENTS, SUBAGENT_STOP})),
        AgentProvider("claude", "Claude Code", frozenset({"turn", "fork", "compact", "release"}),
                      ("model", "reasoning_effort", "permissions"), 'management_portal.execution.providers.claude_provider_catalog', adapter='management_portal.execution.providers.claude.backend.ClaudeBackend', account_adapter="ClaudeAccounts", options_adapter="ClaudeOptions", session_commands=("checkpoints", "rewind"), resume_without_session=True,
                      account_kinds=('subscription_login', 'api_profile'), account_config_fields=("models", "default_model"),
                      initial_instructions_transport="system_instructions", system_context_every_turn=True, media=True, local_file_read=True,
                      # The CLI takes a user message that arrives during a turn after the
                      # turn's current step (the daemon's ``turn/steer``).
                      active_turn_input=True,
                      # The daemon keeps the turn across Worker connections (``turn_reattach``).
                      handover_keeps_turn=True,
                      harness=frozenset({NATIVE_MCP, CONTEXT_USAGE_EVENTS, PORTAL_TOOLS, NATIVE_TOOL_EVENTS, AUTO_COMPACT_THRESHOLD, ERROR_CONTINUATION,
                                         SUBAGENTS, SUBAGENT_EVENTS, SUBAGENT_STOP}),
                      subagents_by_default=True, upstream="anthropic", api_protocol="anthropic_messages", api_protocol_conversion=True,
                      system_instructions_place="系统提示，每次进程启动都带；关闭以外的时机效果相同",
                      credential_globs=(".claude*",), session_controls_entry="claude_app_server_current", runtime_updater="ClaudeRuntime",
                      login=LoginProfile(
                          home_env="CLAUDE_CONFIG_DIR",
                          hosts=("claude.ai", "claude.com", "console.anthropic.com", "platform.claude.com"),
                          login_args=("auth", "login", "--claudeai"), status_args=("auth", "status", "--json"),
                          status_json=True, path_lookup=True,
                          runtime_binary_hook='management_portal.execution.accounts.login.claude_runtime_binary',
                      ),
                      subscription_profile_hook="management_portal.execution.subscription_profile.read_claude_profile",
                      account_operations={"login": AccountOperation(NATIVE_LOGIN, authorization_kind="authorization_code")},
                      # Claude Code starts turns by itself (task notifications, messages).
                      self_started_usage="management_portal.execution.unattributed_usage.record_self_started_claude_usage"),
        AgentProvider("kimi", "Kimi Code", frozenset({"create", "turn", "fork", "compact", "release"}),
                      ("model", "permissions"), media=True, local_file_read=True, adapter='management_portal.execution.providers.kimi.backend.KimiBackend', native_questions=True, account_adapter="KimiAccounts", options_adapter="KimiOptions", previous_session_settings={"native_questions": False}, api_protocol="openai_chat",
                      account_kinds=('subscription_login', 'service', 'api_profile'),
                      # Kimi Code steers a prompt queued during a turn into the running one.
                      implicit_account_route=True,
                      shared_service_hook="management_portal.execution.providers.kimi_code_server.service_configured",
                      active_turn_input=True,
                      # The Kimi Code server runs the prompt; a Worker only follows it.
                      handover_keeps_turn=True,
                      initial_instructions_transport="system_instructions", image_input_transport="path_reference",
                      # Transcript v2 reports child activity but cannot cancel a single child.
                      harness=frozenset({CONTEXT_USAGE_EVENTS, PORTAL_TOOLS, NATIVE_TOOL_EVENTS, ERROR_CONTINUATION, SUBAGENTS, SUBAGENT_EVENTS}),
                      subagents_by_default=True, upstream="moonshot",
                      account_operations={"login": AccountOperation(
                          'management_portal.execution.providers.kimi.account_login.account_login',
                          schema=KIMI_LOGIN_SCHEMA,
                      )},
                      system_instructions_place="新 session 的系统提示；之后到期时附在本轮消息前",
                      login=LoginProfile(logged_in_hook='management_portal.execution.providers.kimi.account_login.logged_in'),
                      subscription_profile_hook="management_portal.execution.subscription_profile.read_kimi_profile",
                      credential_globs=(".kimi*",),
                      credential_paths_provider='management_portal.execution.providers.kimi_code_client.credential_paths',
                      session_environment_via_tool=True,
                      session_controls_entry="kimi_runtime_current", runtime_updater="KimiRuntime"),
        AgentProvider("dsh", "DeepSeek Harness", frozenset({"turn", "fork", "compact", "release"}),
                      ("model", "reasoning_effort"), 'management_portal.execution.providers.dsh_provider_catalog', "deepseek", previous_session_settings={"operations": frozenset({"turn", "compact", "release"})}, options_adapter="DshOptions", fork_accepts_context=True,
                      account_kinds=('api_profile',),
                      adapter='management_portal.execution.providers.dsh.dsh_backend.DshBackend', runtime_package="management_portal/dsh_runtime", resume_without_session=True,
                      # The agent takes steering at the running turn's next step (bridge ``turn/steer``).
                      active_turn_input=True,
                      # The bridge keeps the turn across Worker connections.
                      handover_keeps_turn=True,
                      # A subagent is an agent of its own, which the bridge cancels alone.
                      harness=frozenset({NATIVE_MCP, CONTEXT_USAGE_EVENTS, PORTAL_TOOLS, NATIVE_TOOL_EVENTS, AUTO_COMPACT_THRESHOLD, ERROR_CONTINUATION,
                                         SUBAGENTS, SUBAGENT_EVENTS, SUBAGENT_STOP}),
                      subagents_by_default=True, upstream="deepseek", api_protocol="anthropic_messages",
                      credential_paths_provider='management_portal.execution.providers.dsh_client.credential_paths',
                      system_context_every_turn=True,
                      system_instructions_place="每轮完整替换运行时系统提示", session_commands=("goal",), session_controls_entry="dsh_runtime_current", runtime_updater="DshRuntime"),
        AgentProvider("opencode", "OpenCode", frozenset({"turn", "fork", "compact", "release"}),
                      ("model", "reasoning_effort"), 'management_portal.execution.providers.opencode_provider_catalog', "zen_free", api_protocol="openai_chat",
                      account_kinds=('service', 'api_profile'),
                      previous_session_settings={"operations": frozenset({"turn", "compact", "release"})}, options_adapter="OpenCodeOptions", fork_accepts_context=True,
                      adapter='management_portal.execution.providers.opencode_backend.OpenCodeBackend', session_commands=("diff", "revert", "unrevert"), resume_without_session=True,
                      # OpenCode keeps a message's system instructions with that message only.
                      initial_instructions_transport="system_instructions", system_context_every_turn=True,
                      # A message sent during a run is taken at the run's next step.
                      active_turn_input=True,
                      # The bridge keeps the turn across Worker connections.
                      handover_keeps_turn=True,
                      # A subagent runs in a child session, which the bridge aborts alone.
                      harness=frozenset({NATIVE_MCP, CONTEXT_USAGE_EVENTS, PORTAL_TOOLS, NATIVE_TOOL_EVENTS, ERROR_CONTINUATION, SUBAGENTS, SUBAGENT_EVENTS,
                                         SUBAGENT_STOP}),
                      subagents_by_default=True, upstream="opencode",
                      system_instructions_place="每轮消息的 system 字段（OpenCode 只让它作用于这一轮）",
                      credential_paths_provider='management_portal.execution.providers.opencode_client.credential_paths',
                      session_controls_entry="opencode_runtime_current", runtime_updater='management_portal.execution.providers.opencode_runtime.OpenCodeRuntime'),
    )
})


# Model API accounts use a configured API route without a native Agent runtime.
PROVIDER_KINDS = {
    **{name: definition.account_kinds for name, definition in AGENT_PROVIDERS.data.items()},
    "provider_api": ("api_profile",),
}


def provider_name(value: object) -> str:
    """A stored or requested backend name; empty when there is none (deleted Residents may have none)."""

    return str(value or "").strip().lower()


def initial_instructions_transport_for(backend: object) -> str:
    """Instruction transport is a Provider contract, independent of its account or live Session.

    A Model API Resident (``provider_api``) gets its resident.md with Portal's system
    instructions, as ``resident_execution_provider.ProviderApiExecutionProvider`` says.
    """
    backend = provider_name(backend)
    if backend == "provider_api":
        return "system_instructions"
    definition = AGENT_PROVIDERS.get(backend)
    if definition is None:
        raise ValueError(f"Unsupported Resident execution provider: {backend}")
    return definition.initial_instructions_transport
