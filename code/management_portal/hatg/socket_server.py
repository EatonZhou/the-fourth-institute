"""Owner-side handling for instruction.execute and streaming batches."""
from __future__ import annotations

from typing import Any, Callable

from .contracts import InstructionCall, InstructionContext, InstructionError


def serve(
    params: Any,
    request_id: str,
    write_line: Callable[[dict[str, Any]], None],
    *,
    owner: str,
    verified_caller: str | None = None,
) -> None:
    """Answer one ``instruction.execute`` request on an owning service's socket."""

    from .routing import execute_local, stream_local

    def failure(exc: BaseException) -> dict[str, Any]:
        from .contracts import normalize_error

        error = normalize_error(exc)
        return {"id": request_id, "ok": False, "error": error.to_dict()}

    try:
        if not isinstance(params, dict):
            raise InstructionError("instruction.invalid_arguments", "params 必须是对象")
        context = InstructionContext.from_payload(params.get("context"))
        if verified_caller is None or verified_caller != context.caller:
            raise InstructionError("instruction.forbidden", "调用者断言与签名不一致")
        if "recovery_release" in params:
            ack = params["recovery_release"]
            if (not isinstance(ack, dict) or context.entry != "lineage" or not context.recovery_key
                    or ack.get("key") != context.recovery_key or "call" in params):
                raise InstructionError("instruction.forbidden", "恢复依赖释放缺少对应的运行身份")
            ids = ack.get("instruction_ids")
            if not isinstance(ids, list) or len(ids) > 4096 or not all(isinstance(i, str) for i in ids):
                raise InstructionError("instruction.invalid_arguments", "恢复依赖必须为有限的指令 ID 列表")
            from .routing import kernel_for
            released = kernel_for(owner, required=True).store.release_recovery(
                caller=context.caller, recovery_key=context.recovery_key, instruction_ids=ids,
            )
            write_line({"id": request_id, "ok": True, "result": {"released": released}})
            return
        call = InstructionCall.from_payload(params.get("call"))
        from .catalog import declaration

        scope = params.get("scope", "instruction")
        target = declaration(call.instruction, scope=scope)
        admission = None
        if target.page_access:
            if (owner != "resource" or target.owner_for(call.arguments) != owner or target.page_access != "principal"
                    or context.entry not in {"web", "cli"} or not isinstance(params.get("page_principal_lineage"), str)):
                raise InstructionError("instruction.forbidden", "此入口不能建立页面登录资格")
            from .page_admission import resource_principal
            admission = resource_principal(verified_caller, params["page_principal_lineage"], call, context)

    except Exception as exc:  # noqa: BLE001
        write_line(failure(exc))
        return
    if not target.streaming:
        from .page_admission import bind
        with bind(admission):
            result = execute_local(call, context, owner=owner, scope=scope, instruction_id=params.get("instruction_id", ""))
        write_line({"id": request_id, "ok": True, "result": result.to_payload()})
        return
    try:
        from .page_admission import bind
        with bind(admission):
            for batch in stream_local(call, context, owner=owner):
                write_line({"id": request_id, "ok": True, "batch": batch})
    except (BrokenPipeError, ConnectionResetError):
        return
    except Exception as exc:  # noqa: BLE001
        try:
            write_line(failure(exc))
        except (BrokenPipeError, ConnectionResetError):
            pass
        return
    write_line({"id": request_id, "ok": True, "end": True})
