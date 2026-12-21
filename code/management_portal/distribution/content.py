"""Bundle placement and transformations for approved resource content."""
from dataclasses import dataclass

from management_common.knowledge.resource_types import KNOWLEDGE_TYPES
from management_portal.resources.registered_content import registered_content

from . import layout


def explicit_location(identity, locations):
    """The exporter's chosen area location for a resource, if one was given."""
    value = (locations or {}).get(identity)
    return layout.split_reference(value) if value is not None else None


@dataclass(frozen=True)
class ExportPolicy:
    area: str
    template: str
    anonymize: bool
    knowledge: bool

    def target(self, identity, content, locations):
        if self.area == "projects":
            explicit = explicit_location(identity, locations)
            if explicit:
                return layout.target(*explicit)
            if len(content.projects) != 1:
                reason = "multiple owning projects" if content.projects else "no owning project"
                raise ValueError(f"{content.kind} has {reason}; give its export location in file_locations")
            project, = content.projects
        else:
            project = None
        relative = self.template.format(project=project, identity=identity, kind=content.kind, name=content.path.name)
        return layout.target(self.area, relative)


_DOCUMENT = ExportPolicy("projects", "{project}/knowledge_base/{kind}/{name}", anonymize=True, knowledge=True)
_FILES = {kind: _DOCUMENT for kind in (*KNOWLEDGE_TYPES, "review")}
_FILES["skill"] = ExportPolicy("projects", "{project}/knowledge_base/{kind}/{name}", anonymize=True, knowledge=False)
_DIRECTORIES = {
    "repo": ExportPolicy("projects", "{project}/codes/{identity}", anonymize=False, knowledge=False),
    "article": ExportPolicy("projects", "{project}/articles/{identity}", anonymize=True, knowledge=True),
    "paper": ExportPolicy("papers", "items/selected/{identity}", anonymize=True, knowledge=True),
    "skill": ExportPolicy("skills", "{identity}", anonymize=True, knowledge=False),
}


def resource_file_scope(identity, record, locations=None, *, relocate=None):
    """Select one validated copy and reuse its destination for stored references."""
    if record.get("resource_type") in {"lineage", "family", "workbench"}:
        return None
    content = registered_content(record)
    if content is None:
        if record.get("resource_type") in _FILES:
            raise ValueError("Selected document has no registered content")
        return None
    policy = (_DIRECTORIES if content.is_directory else _FILES).get(content.kind)
    if policy is None:
        raise ValueError(f"No file export policy for {content.kind} with this content shape")
    target = policy.target(identity, content, locations)
    if relocate:
        relocate(content.stored, layout.target_reference(target))
    return {"source": str(content.path), "target": target,
            "anonymize": policy.anonymize, "knowledge": policy.knowledge}
