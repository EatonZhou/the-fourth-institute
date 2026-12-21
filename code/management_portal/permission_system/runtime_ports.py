"""Authoritative runtime inputs used by permission policy and principal resolution."""
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from typing import Any, Protocol, TypedDict


Record = Mapping[str, Any]
# Reads the records a ``via`` decision slot names: (record IDs, the call's arguments) -> record ID -> the
# record's fields naming objects ("" for none); a record that does not exist is left out.  It is declared
# here, apart from the request adapter, so binding a reader loads no permission engine code.
RecordReader = Callable[[list[str], Mapping[str, Any]], Mapping[str, Mapping[str, str]]]


class PermissionRecords(TypedDict):
    """Domain snapshots, not PAR Fact objects or a compiled permission instance.

    Resource owns retrieval. Permission owns converting these records to policy
    facts when PAR or an explicit permission instruction requests an instance.
    Readers stay callable where the existing collection contract needs them.
    """
    users: Mapping[str, Record]
    stored_categories: Mapping[str, str]
    projects: Iterable[Record]
    collaboration: Mapping[str, Iterable[Record]]
    owned: Mapping[str, str]
    workspace_records: Iterable[Record]
    feature_records: Iterable[Record]
    index_snapshot: Callable[[], Mapping[str, Any]]


class ResidentDescriptors(Protocol):
    def get(self, resource_id: str) -> Record: ...
    def attributes_for_records(self, records: Iterable[Record]) -> Mapping[str, Record]: ...


@dataclass(frozen=True)
class UserScope:
    """An existing item for bulk lookup, or a new/list recipient validated per call."""
    resource_id: str = ""
    recipient: Callable[[str], str] | None = None


@dataclass(frozen=True)
class UserScopeReader:
    """Match without I/O, then read stored owners for one instruction batch."""
    identify: Callable[[Record], UserScope | None]
    owners: Callable[[list[str]], Mapping[str, str]]


@dataclass(frozen=True)
class ResourceFacts:
    descriptors: Callable[[], ResidentDescriptors]
    readonly_residents: Callable[[], Iterable[Record]]
    projects: Callable[[], Iterable[Record]]
    registered_paths: Callable[..., Iterable[str]]
    user_scopes: Callable[[str], UserScopeReader]
    live_records: Callable[[Any], PermissionRecords]
    readonly_records: Callable[..., PermissionRecords]


@dataclass(frozen=True)
class SocietyFacts:
    execution_initiator: Callable[[str, str], str]
    input_prepared: Callable[[str, str, str, Any], bool]


_backend_readers: dict[str, RecordReader] = {}
_resources: ResourceFacts | None = None
_society: SocietyFacts | None = None


def bind_backend_readers(*, provider_account: RecordReader, model_api: RecordReader) -> None:
    _backend_readers.update(provider_account=provider_account, model_api=model_api)


def backend_readers() -> Mapping[str, RecordReader]:
    return _backend_readers


def bind_resource_facts(provider: ResourceFacts) -> None:
    global _resources
    _resources = provider


def bind_society_facts(provider: SocietyFacts) -> None:
    global _society
    _society = provider


def resource_facts() -> ResourceFacts:
    if _resources is None:
        raise RuntimeError("Permission Resource facts are not configured")
    return _resources


def society_facts() -> SocietyFacts:
    if _society is None:
        raise RuntimeError("Permission Society facts are not configured")
    return _society
