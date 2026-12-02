"""Resolve registered account operations through their Provider declarations."""

from .account_declarations import AccountOperation as AccountOperation, LoginProfile

from jsonschema import Draft202012Validator

from management_portal.hatg.contracts import InstructionError, invalid, not_found


def login_profile(provider: str) -> LoginProfile | None:
    from .declarations import DECLARATIONS

    definition = DECLARATIONS.get(provider)
    return definition.login if definition else None


def account_operation(account_id: str, capability: str):
    from ..accounts.registrations import registration
    from .declarations import DECLARATIONS

    row = registration(account_id)
    if row is None:
        raise not_found("执行账号不存在")
    provider = DECLARATIONS.get(row["provider"])
    operation = provider.account_operations.get(capability) if provider else None
    if operation is None or row["kind"] not in operation.kinds:
        raise unsupported(capability)
    return row, operation


def unsupported(capability: str) -> InstructionError:
    return InstructionError("instruction.invalid_arguments", "该账号不支持请求的 Provider 能力",
                            details={"reason": "provider.capability_unsupported", "capability": capability})


EMPTY_SCHEMA = {"type": "object", "additionalProperties": False}


def validate_fields(value, schema, *, argument: str):
    errors = Draft202012Validator(schema if schema is not None else EMPTY_SCHEMA).iter_errors(value)
    error = next(errors, None)
    if error is not None:
        # Validation reprs can contain a submitted value. Only name the field.
        path = ".".join(str(item) for item in error.absolute_path)
        raise invalid(f"{argument}{'.' + path if path else ''} 不符合 Provider 声明")
    return value
