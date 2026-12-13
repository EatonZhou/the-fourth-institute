"""Common validation for registered kinds and embedded structures."""
from . import values
from .registry import TemplateError


def normalize_template(template, kind):
    template.setdefault(
        "category",
        "structure"
        if kind.key == "structure"
        else "team"
        if kind.key == "familize"
        else "apply",
    )
    if template["category"] not in {"apply", "structure", "team"}:
        raise TemplateError("未知模板分组")
    title = template.get("title")
    if not isinstance(title, str) or not title.strip():
        raise TemplateError("模板需要标题")
    template["title"] = title.strip()
    template.setdefault("description", "")
    template.setdefault("targets", list(kind.targets))
    if (
        not isinstance(template["targets"], list)
        or not template["targets"]
        or any(item not in kind.targets for item in template["targets"])
    ):
        raise TemplateError("模板目标必须是模块支持的目标子集")
    template["targets"] = list(dict.fromkeys(template["targets"]))
    template["parameters"] = values.normalize_parameters(template.get("parameters", []))
    template.setdefault("body", {})
    if not isinstance(template["body"], dict):
        raise TemplateError("body 必须是对象")
    template = kind.normalize(template)
    roles = (
        {item["key"] for item in template["body"].get("roles", [])}
        if kind.key == "structure"
        else {"target"}
    )
    organization_keys = ()
    if kind.key == 'structure' and 'organization' in template['body']:
        from .family_duty_sources import CONTEXT_KEYS
        organization_keys = CONTEXT_KEYS
    reference_body = template["body"]
    if kind.key in {"role", "familize"}:
        # Each embedded structure already validated its own parameter and binding scope.
        reference_body = {key:value for key,value in reference_body.items() if key != "duties"}
    values.validate_references(reference_body, template["parameters"], roles, organization_keys)
    return template
