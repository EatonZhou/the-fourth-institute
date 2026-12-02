"""Instance lifecycle: create from the example instance, configure, retire.

:module: operations.deployment
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import pytest

from management_common import host_instances
from management_common.instance.manifest import load
from management_common import instance_services
from scripts import tfi_release_install as installer
from scripts import tfi_release_native_dependencies as native
from tests.support.instance_test_support import write_instance


def _digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def engineering(tmp_path, *, files=None, mappings=()):
    """A minimal prepare_install bundle: code, SQL and data/<area>/ content."""
    bundle = tmp_path / "bundle"
    contents = {
        "code/scripts/tfi_release_install.py": b"# installer\n",
        "database/distribution.sql": b"SELECT '${code_root}';\n",
        "data/projects/Demo/knowledge_base/plan/a.md": b"plan in ${code_root}\n",
        "data/features/workbench/app.js": b"console.log(1)\n",
        **(files or {}),
    }
    for relative, data in contents.items():
        path = bundle / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    inventory = sorted(({"path": p, "sha256": _digest(d), "size": len(d)} for p, d in contents.items()),
                       key=lambda row: row["path"])
    code_rows = [{**row, "path": row["path"][5:]} for row in inventory if row["path"].startswith("code/")]
    canonical = json.dumps(code_rows, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    manifest = {"schema": "tfi.release-engineering.v1", "run_id": "seed-run", "supervisor_resident_id": "",
                "unresolved": [], "inventory": inventory,
                "database": {"path": "database/distribution.sql", "format": "postgresql-sql",
                             "sha256": _digest(contents["database/distribution.sql"])},
                "files": {"projects": "data/projects", "features": "data/features"},
                "directory_mappings": list(mappings),
                "code": {"path": "code", "sha256": hashlib.sha256(canonical.encode()).hexdigest()},
                "installer": {"entrypoint": "code/scripts/tfi_release_install.py"}}
    (bundle / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    return bundle / "manifest.json"


CODE_MAPPING = {"placeholder": "${code_root}", "root": "code_root", "path": "."}


@pytest.fixture
def host(monkeypatch):
    # A short home keeps the default root's PostgreSQL socket path valid.
    home = Path(tempfile.mkdtemp(prefix="h")).resolve()
    monkeypatch.setattr(host_instances, "user_home", lambda: home)
    monkeypatch.setattr(installer, "platform_preflight", lambda manifest: {"ok": True})
    monkeypatch.setattr(installer, "port_free", lambda port, bind: True)
    yield home
    shutil.rmtree(home)


def test_engineering_inventory_and_area_layout_are_enforced(tmp_path):
    path = engineering(tmp_path, mappings=[CODE_MAPPING])
    manifest, bundle = installer.validate_engineering(path)
    assert manifest["files"] == {"projects": "data/projects", "features": "data/features"}
    (bundle / "data/projects/unlisted.txt").write_text("x")
    with pytest.raises(ValueError, match="inventory"):
        installer.validate_engineering(path)
    (bundle / "data/projects/unlisted.txt").unlink()
    (bundle / "data/features/workbench/app.js").write_text("tampered")
    with pytest.raises(ValueError, match="checksum"):
        installer.validate_engineering(path)
    # Skipping verification avoids reading content but still checks the layout.
    assert installer.validate_engineering(path, skip_file_verification=True)[0]["run_id"] == "seed-run"
    for index, (change, error) in enumerate((
            ({"files": {"share_root": "data/share_root"}}, "area"),
            ({"files": {"projects": "data/elsewhere"}}, "data/<area>"),
            ({"directory_mappings": [{"placeholder": "${share_root}", "root": "share_root", "path": "."}]},
             "placeholder"))):
        candidate = engineering(tmp_path / str(index))
        value = json.loads(candidate.read_text())
        value.update(change)
        candidate.write_text(json.dumps(value))
        with pytest.raises(ValueError, match=error):
            installer.validate_engineering(candidate, skip_file_verification=True)


@pytest.mark.parametrize('schema', [None, 'tfi.release-engineering.v0', 'tfi.release-engineering.v999'])
def test_engineering_uses_content_contract_instead_of_version_label(tmp_path, schema):
    path = engineering(tmp_path)
    document = json.loads(path.read_text())
    if schema is None:
        document.pop('schema')
    else:
        document['schema'] = schema
    path.write_text(json.dumps(document))
    loaded, bundle = installer.validate_engineering(path)
    assert loaded == document
    assert bundle == path.parent
    (bundle / 'database/distribution.sql').write_text('changed content')
    with pytest.raises(ValueError, match='checksum'):
        installer.validate_engineering(path)
    (bundle / 'GENERATION_FAILED').touch()
    with pytest.raises(ValueError, match='incomplete'):
        installer.validate_engineering(path, skip_file_verification=True)


def test_default_root_is_outside_code_and_registered_ports_are_avoided(host, tmp_path):
    root = installer.instance_root("accept_tmp")
    assert root == host / ".local/share/tfi/instances/accept_tmp"
    with pytest.raises(ValueError, match="code directory"):
        installer.instance_root("x", installer.SOURCE_ROOT.parent / "instance/x")
    occupied = tmp_path / "occupied"
    occupied.mkdir()
    (occupied / "file").write_text("x")
    with pytest.raises(ValueError, match="empty"):
        installer.instance_root("x", occupied)
    other = write_instance(tmp_path / "other")
    host_instances.register(load(other))
    ports = installer.allocate_ports({}, "127.0.0.1")
    assert not set(ports.values()) & host_instances.ports(load(other))
    with pytest.raises(ValueError, match="another registered instance"):
        installer.allocate_ports({"web": 28086}, "127.0.0.1")
    assert installer.service_prefix("Accept_Tmp-01") == "tfi-accept-tmp-01"
    with pytest.raises(ValueError, match="three"):
        installer.service_prefix("ab")


def test_plan_writes_nothing_and_manifest_has_no_python(host, tmp_path):
    path = engineering(tmp_path)
    planned = installer.plan(path, name="accept_tmp", postgres=tmp_path / "pg", skip_file_verification=True)
    instance = planned["instance"]
    assert not instance.root.exists() and not host_instances.registry_path().exists()
    document = instance.document
    assert document["deployments"] == {"release": {"kind": "release", "code_root": str(installer.SOURCE_ROOT),
                                                   "web_port": document["network"]["entry_port"]}}
    assert document["services"]["prefix"] == "tfi-accept-tmp"
    assert document["services"]["components"] == list(installer.CORE_COMPONENTS)
    linux_accounts = document["services"].get("linux_accounts")
    if sys.platform.startswith("linux"):
        import pwd

        account = pwd.getpwuid(os.geteuid())
        default = linux_accounts["default"]
        assert (default["account"], default["uid"], default["gid"]) == (
            account.pw_name, account.pw_uid, account.pw_gid)
        assert default["origin"] == "unknown"
        assert linux_accounts["host_units"] == {}
    else:
        assert linux_accounts is None
    assert document["dependencies"] == {"postgres": {k: str(tmp_path / "pg" / k) for k in ("bin", "lib", "share")}}
    assert "python" not in json.dumps(document).lower() and document["seed_version"] == "seed-run"
    clash = write_instance(tmp_path / "clash")
    value = json.loads((clash / "instance.json").read_text())
    value["services"]["prefix"] = "tfi-accept-tmp"
    (clash / "instance.json").write_text(json.dumps(value))
    host_instances.register(load(clash))
    with pytest.raises(ValueError, match="prefix"):
        installer.plan(path, name="accept_tmp", postgres=tmp_path / "pg", skip_file_verification=True)


class FakeControl:
    def __init__(self):
        self.calls = []

    def start(self, name):
        self.calls.append(("start", name))

    def stop(self, name):
        self.calls.append(("stop", name))

    def status(self, name):
        return {"active": "inactive", "pid": 0, "load": "not-found"}


@pytest.fixture
def creation(host, tmp_path, monkeypatch):
    calls = []
    control = FakeControl()
    monkeypatch.setattr(installer, "prepare_code", lambda code, **kw: calls.append(("prepare", code, kw)))
    monkeypatch.setattr(native, "postgres_dependency", lambda directory: None)
    monkeypatch.setattr(installer, "binary_architectures", lambda path: {"x86_64", "aarch64"})
    monkeypatch.setattr(installer, "initialize_database", lambda instance: calls.append(("initdb",)))
    monkeypatch.setattr(installer, "import_database",
                        lambda instance, sql: calls.append(("import", sql.read_text())))
    monkeypatch.setattr(installer, "initialize_features",
                        lambda instance, path, manifest, evidence=None: {"work_dispatched": False})
    monkeypatch.setattr(instance_services, "install_definitions", lambda instance, selected_components=None: calls.append(("define",)))
    monkeypatch.setattr(instance_services, "controller", lambda instance: control)
    monkeypatch.setattr(instance_services, "wait_database", lambda instance: None)
    monkeypatch.setattr(instance_services, "lifecycle",
                        lambda action, root, **kw: calls.append(("lifecycle", action, kw)) or {"status": action})
    monkeypatch.setattr(installer, "wait_for_ready",
                        lambda instance, **kw: {"status": "running", "url": "http://127.0.0.1:1"})
    return SimpleNamespace(calls=calls, control=control, engineering=engineering(tmp_path, mappings=[CODE_MAPPING]),
                           postgres=tmp_path / "pg")


def test_create_writes_manifest_site_secrets_and_areas_then_registers(creation):
    result = installer.create(creation.engineering, name="accept_tmp", postgres=creation.postgres,
                              skip_file_verification=True)
    instance = host_instances.find("accept_tmp")
    root = instance.root
    assert result["status"] == "running" and result["root"] == str(root)
    assert sorted(p.name for p in root.iterdir()) == ["cache", "data", "database", "instance.json",
                                                       "runtime", "secrets", "site.json"]
    assert json.loads((root / "site.json").read_text())["deployment"]["auth"] == {
        "session_cookie_name": "db_session_tfi-accept-tmp"}
    url = (root / "secrets/postgres.env").read_text().strip().partition("=")[2]
    parsed = urlsplit(url)
    assert parsed.username == installer.DATABASE_ROLE and parsed.path == "/" + installer.DATABASE_NAME
    assert parse_qs(parsed.query) == {"host": [str(root / "runtime/s")],
                                      "port": [str(instance.document["network"]["postgres_port"])]}
    # data/<area>/ content is copied with the code placeholder materialized.
    assert (instance.area("projects") / "Demo/knowledge_base/plan/a.md").read_text() == \
        f"plan in {installer.SOURCE_ROOT}\n"
    assert (instance.area("features") / "workbench/app.js").is_file()
    assert ("import", f"SELECT '{installer.SOURCE_ROOT}';\n") in creation.calls
    assert not (root / "runtime/distribution.sql").exists()
    assert ("start", "tfi-accept-tmp-postgres.service" if installer.os.name != "nt" else "tfi-accept-tmp-postgres") \
        in creation.control.calls
    assert ("lifecycle", "start", {"creating": True}) in creation.calls
    assert instance_services.creation_record(instance) is None
    assert instance_services.start_blocker(instance) == ""


def test_create_reallocates_ports_claimed_during_dependency_preparation(creation, monkeypatch):
    options = {"postgres": creation.postgres, "skip_file_verification": True}
    provisional = installer.plan(creation.engineering, name="first_install", **options)["instance"]
    original_prepare = installer.prepare_code

    def concurrent_creation(code, **kwargs):
        monkeypatch.setattr(installer, "prepare_code", original_prepare)
        installer.create(creation.engineering, name="competing_install", **options)

    monkeypatch.setattr(installer, "prepare_code", concurrent_creation)
    installer.create(creation.engineering, name="first_install", **options)

    competitor = host_instances.find("competing_install")
    installed = host_instances.find("first_install")
    assert host_instances.ports(competitor) == host_instances.ports(provisional)
    assert host_instances.ports(installed).isdisjoint(host_instances.ports(competitor))


def test_standalone_install_keeps_bundle_unchanged_after_runtime_preparation(creation, monkeypatch):
    bundle = creation.engineering.parent
    monkeypatch.setattr(installer, "SOURCE_ROOT", bundle / "code")

    def prepare_runtime(code, **kwargs):
        dependencies = code.parent / "dependencies"
        dependencies.mkdir()
        (dependencies / "installed-runtime").write_text("generated")

    def initialize(instance, manifest_path, manifest, evidence=None):
        installer.validate_engineering(manifest_path)
        assert instance.code_root() != bundle / "code"
        return {"work_dispatched": False}

    monkeypatch.setattr(installer, "prepare_code", prepare_runtime)
    monkeypatch.setattr(installer, "initialize_features", initialize)
    installer.create(creation.engineering, name="portable_bundle", postgres=creation.postgres)

    instance = host_instances.find("portable_bundle")
    running_code = instance.code_root()
    assert not running_code.is_relative_to(bundle)
    assert (running_code.parent / "dependencies/installed-runtime").is_file()
    assert (instance.area("projects") / "Demo/knowledge_base/plan/a.md").read_text() == f"plan in {running_code}\n"
    installer.validate_engineering(creation.engineering)


def test_create_without_start_stops_initialization_services(creation):
    result = installer.create(creation.engineering, name="accept_tmp", postgres=creation.postgres,
                              skip_file_verification=True, start=False)
    assert result["status"] == "created"
    assert ("lifecycle", "stop", {}) in creation.calls
    assert not any(call[:2] == ("lifecycle", "start") for call in creation.calls)
    assert instance_services.creation_record(host_instances.find("accept_tmp")) is None


def test_create_without_start_records_shutdown_failure(creation, monkeypatch):
    def broken(action, root, **kwargs):
        raise RuntimeError("initialization service did not stop")
    monkeypatch.setattr(instance_services, "lifecycle", broken)
    with pytest.raises(RuntimeError, match="did not stop"):
        installer.create(creation.engineering, name="accept_tmp", postgres=creation.postgres,
                         skip_file_verification=True, start=False)
    record = instance_services.creation_record(host_instances.find("accept_tmp"))
    assert record["status"] == "failed" and record["phase"] == "stop"


def test_failed_creation_keeps_a_blocking_record_until_retired(creation, monkeypatch):
    def broken(instance, sql):
        raise RuntimeError("psql exited 3")
    monkeypatch.setattr(installer, "import_database", broken)
    with pytest.raises(RuntimeError, match="psql"):
        installer.create(creation.engineering, name="accept_tmp", postgres=creation.postgres,
                         skip_file_verification=True)
    instance = host_instances.find("accept_tmp")
    record = instance_services.creation_record(instance)
    assert record["phase"] == "database" and record["status"] == "failed" and "psql" in record["error"]
    assert "creation has not completed" in instance_services.start_blocker(instance)
    assert ("lifecycle", "stop", {}) in creation.calls


def test_retire_stops_removes_unregisters_and_keeps_external_areas(creation, tmp_path, monkeypatch):
    installer.create(creation.engineering, name="accept_tmp", postgres=creation.postgres,
                     skip_file_verification=True)
    instance = host_instances.find("accept_tmp")
    external = tmp_path / "big-disk/papers"
    external.mkdir(parents=True)
    document = json.loads((instance.root / "instance.json").read_text())
    document["areas"] = {"papers": str(external)}
    (instance.root / "instance.json").write_text(json.dumps(document))
    removed = []
    monkeypatch.setattr(instance_services, "remove_definitions", lambda inst: removed.append(inst.name) or ["x"])
    result = installer.retire(host_instances.find("accept_tmp"))
    assert result["external_areas"] == [str(external)] and result["external_areas_deleted"] is False
    assert result['external_owned_deleted'] == []
    assert 'external_created_deleted' not in result
    assert removed == ["accept_tmp"] and ("lifecycle", "stop", {}) in creation.calls
    assert not instance.root.exists() and external.is_dir()
    assert "accept_tmp" not in host_instances.read_registry()
    with pytest.raises(ValueError, match="registered"):
        installer.retire(load(write_instance(tmp_path / "unregistered")))


def test_retire_cleanup_failure_keeps_registry_and_database_for_retry(creation, monkeypatch):
    installer.create(creation.engineering, name='accept_tmp', postgres=creation.postgres, skip_file_verification=True)
    instance = host_instances.find('accept_tmp')
    instance.directory('database').mkdir(parents=True, exist_ok=True)
    (instance.directory('database') / 'PG_VERSION').write_text('16')
    events = []
    monkeypatch.setattr(instance_services, 'controller', lambda _: SimpleNamespace(
        start=lambda _: events.append('postgres-start'), stop=lambda _: events.append('postgres-stop')))
    monkeypatch.setattr(instance_services, 'wait_database', lambda _: None)
    monkeypatch.setattr(instance_services, 'remove_definitions', lambda _: pytest.fail('cleanup pending'))
    def fail(*args, **kwargs):
        raise RuntimeError('owned directory occupied')
    monkeypatch.setattr(installer, 'code_child', fail)
    with pytest.raises(RuntimeError, match='occupied'):
        installer.retire(instance)
    assert host_instances.find('accept_tmp').root == instance.root
    assert instance.root.exists()
    assert events == ['postgres-start', 'postgres-stop']


def test_retire_retained_database_restores_only_its_service_definition(creation, monkeypatch):
    installer.create(creation.engineering, name='accept_tmp', postgres=creation.postgres,
                     skip_file_verification=True)
    instance = host_instances.find('accept_tmp')
    instance.directory('database').mkdir(parents=True, exist_ok=True)
    (instance.directory('database') / 'PG_VERSION').write_text('16')
    events = []
    defined = set()  # Program-only uninstall removed the definitions.
    def define(inst, selected_components):
        assert inst.root == instance.root
        assert selected_components == ('postgres',)
        defined.update(selected_components)
        events.append('define')
    def start(unit):
        assert 'postgres' in defined
        events.append('start')
    monkeypatch.setattr(instance_services, 'install_definitions', define)
    monkeypatch.setattr(instance_services, 'controller', lambda _: SimpleNamespace(
        start=start, stop=lambda _: events.append('stop')))
    monkeypatch.setattr(instance_services, 'wait_database', lambda _: events.append('ready'))
    monkeypatch.setattr(installer, 'code_child', lambda *a: events.append('cleanup') or '{"external_owned_deleted":[]}')
    monkeypatch.setattr(instance_services, 'remove_definitions', lambda _: events.append('remove') or [])
    installer.retire(instance)
    assert events == ['define', 'start', 'ready', 'cleanup', 'stop', 'remove']
    assert not instance.root.exists()
    assert instance.name not in host_instances.read_registry()


def test_retire_partial_file_failure_preserves_registration_and_manifest(creation,monkeypatch):
    installer.create(creation.engineering,name='accept_tmp',postgres=creation.postgres,skip_file_verification=True)
    instance=host_instances.find('accept_tmp')
    # Definition removal is a preceding boundary, not the file-deletion fault
    # under test. Never consult or modify the host's service manager here.
    monkeypatch.setattr(instance_services, 'remove_definitions', lambda _: [])
    def failed(root):
        (root/'instance.json').unlink()
        raise PermissionError('occupied runtime log')
    monkeypatch.setattr(installer,'remove_tree',failed)
    with pytest.raises(PermissionError,match='occupied'):
        installer.retire(instance)
    assert host_instances.find(instance.name).document==instance.document


def test_ports_change_only_while_stopped_and_follow_into_database_url(host, tmp_path, monkeypatch):
    root = write_instance(tmp_path / "site")
    instance = load(root)
    host_instances.register(instance)
    installer.write_secret(root / "secrets/postgres.env",
                           "PORTAL_DATABASE_URL=" + installer.database_url(instance, "tfi", "portal_db") + "\n")
    running = {"active": "active", "pid": 7}
    monkeypatch.setattr(instance_services, "status", lambda inst: {"postgres": running})
    with pytest.raises(RuntimeError, match="Stop the instance"):
        installer.configure_ports(instance, {"postgres": 25999})
    monkeypatch.setattr(instance_services, "status", lambda inst: {"postgres": {"active": "inactive", "pid": 0}})
    result = installer.configure_ports(instance, {"postgres": 25999, "release": 28999})
    assert result["network"]["postgres_port"] == 25999
    # A single Release Web is also the entry.
    assert load(root).document["network"]["entry_port"] == 28999
    url = urlsplit((root / "secrets/postgres.env").read_text().strip().partition("=")[2])
    assert parse_qs(url.query)["port"] == ["25999"] and url.path == "/portal_db"
    other = write_instance(tmp_path / "other")
    value = json.loads((other / "instance.json").read_text())
    value.update(name="other", instance_id="other-id")
    value["services"]["prefix"] = "tfi-other"
    value["network"].update(postgres_port=26111, nats_port=26112, entry_port=26113)
    value["deployments"]["release"]["web_port"] = 26113
    (other / "instance.json").write_text(json.dumps(value))
    host_instances.register(load(other))
    with pytest.raises(ValueError, match="port"):
        installer.configure_ports(load(root), {"nats": 26112})


def test_first_admin_keeps_invitation_in_secrets(host, tmp_path, monkeypatch):
    root = write_instance(tmp_path / "site")
    commands = []

    def run(command, **kwargs):
        commands.append((command, kwargs["env"]))
        return SimpleNamespace(returncode=0, stdout="https://portal/join#invite=secret\n", stderr="")
    monkeypatch.setattr(installer, "run_utf8_capture", run)
    monkeypatch.setattr(installer, "runtime_python", lambda code: Path("/venv/bin/python"))
    monkeypatch.setattr('management_common.service_launch_environment.clean_environment',
                        lambda instance, **kw: {"PORTAL_INSTANCE_ROOT": str(instance.root)})
    result = installer.first_admin(load(root), "admin")
    assert "invite=" not in json.dumps(result)
    assert Path(result["setup_file"]) == root / "secrets" / installer.FIRST_ADMIN_FILE
    assert "invite=secret" in Path(result["setup_file"]).read_text()
    assert commands[0][1] == {"PORTAL_INSTANCE_ROOT": str(root)}
    assert commands[0][0][-2:] == ["--url", "http://127.0.0.1:28086"]


def test_health_requires_this_instance_and_release_deployment(tmp_path, monkeypatch):
    root = write_instance(tmp_path / "site")
    instance = load(root)
    monkeypatch.setattr(instance_services, "status",
                        lambda inst: {c: {"active": "active", "pid": 1} for c in instance_services.components(inst)})
    payloads = {"/api/health": {"ok": True, "instance": "someone-else", "deployment": "release",
                                "execution_layer": {"ok": True}, "society_service": {"ok": True}}}

    class Response:
        def __init__(self, route):
            self.status, self.route = 200, route

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self):
            return json.dumps(payloads.get(self.route, {})).encode()
    monkeypatch.setattr(installer._LOCAL_HTTP, "open", lambda url, timeout: Response(urlsplit(url).path))
    (root / "runtime").mkdir(exist_ok=True)
    (root / "runtime/worker-health.json").write_text(json.dumps(
        {"ok": True, "instance": "fixture", "updated_at": installer.time.time()}))
    assert installer.observed_status(instance)["status"] == "unhealthy"
    payloads["/api/health"]["instance"] = "fixture"
    assert installer.observed_status(instance)["status"] == "running"


def test_cli_reports_failures_as_json_without_traceback_detail(host, capsys):
    assert installer.main(["list"]) == 0
    assert json.loads(capsys.readouterr().out) == {"status": "listed", "instances": {}}
    assert installer.main(["start", "--instance", "missing"]) == 1
    output = capsys.readouterr()
    assert json.loads(output.out.splitlines()[-1])["error"] == "Instance is not registered on this host"


def test_health_failure_names_unready_layers_and_failed_component_logs(tmp_path, monkeypatch):
    """A 503 health body and a stopped Worker are reported with the Worker's log tail."""
    import io
    from urllib.error import HTTPError
    root = write_instance(tmp_path / "site")
    instance = load(root)
    (root / "runtime").mkdir(exist_ok=True)
    monkeypatch.setattr(instance_services, "status", lambda inst: {
        c: {"active": "inactive" if c == "worker" else "active", "pid": 0} for c in instance_services.components(inst)})
    payload = {"ok": False, "instance": "fixture", "deployment": "release",
               "execution_layer": {"ok": False}, "society_service": {"ok": True}}
    responses = [HTTPError("http://x/api/health", 503, "Unavailable", {}, io.BytesIO(json.dumps(payload).encode())),
                 OSError("not ready")]

    def open_url(url, timeout):
        raise responses.pop(0)
    monkeypatch.setattr(installer._LOCAL_HTTP, "open", open_url)
    (root / "runtime/worker.log").write_text("earlier\n" * 100 + "RuntimeError: fixture startup failure\n")
    (root / "runtime/web.log").write_text("old-start-marker\n" + "old output\n" * 2000 + "ValueError: web failure\n")
    result = installer.observed_status(instance)
    assert result["checks"][0]["payload"] == payload and result["checks"][0]["http_status"] == 503
    failures = installer.health_failures(result)
    assert "worker: inactive" in failures
    assert "/api/health: HTTP 503; 未就绪: execution_layer" in failures
    error = installer.health_failure(instance, result)
    assert "RuntimeError: fixture startup failure" in error and "ValueError: web failure" in error
    assert "old-start-marker" not in error


@pytest.fixture
def relocation(creation, monkeypatch):
    from scripts import tfi_relocate_instance
    installer.create(creation.engineering, name='accept_tmp', postgres=creation.postgres,
                     skip_file_verification=True, start=False)
    instance = host_instances.find('accept_tmp')
    monkeypatch.setattr(instance_services, 'verify_definitions', lambda *a, **kw: None)
    monkeypatch.setattr(instance_services, 'remove_definitions', lambda *a: ['owned.service'])
    monkeypatch.setattr(installer, 'validate_runtime_paths', lambda instance: None)
    monkeypatch.setattr(installer, 'code_child', lambda *a: json.dumps({'database': {'rows': 1}, 'provider_sessions': {}}))
    return tfi_relocate_instance, instance, creation.control


def test_relocation_preserves_identity_and_external_areas_and_stops_database(relocation, tmp_path):
    module, instance, control = relocation
    old = instance.root
    document = dict(instance.document)
    external = tmp_path / 'external'
    external.mkdir()
    document['areas'] = {'papers': str(external), 'uploads': str(old / 'data/uploads')}
    (old / 'instance.json').write_text(json.dumps(document))
    instance = load(old)
    (old / 'runtime/stale').write_text('stale')
    (old / 'cache/stale').write_text('stale')
    target = tmp_path / 'relocated'
    result = module.relocate(instance, target)
    updated = host_instances.find(instance.name)
    assert result['status'] == 'relocated' and not result['services_started']
    assert updated.instance_id == instance.instance_id and updated.root == target and not old.exists()
    assert updated.area('papers') == external and updated.area('uploads') == target / 'data/uploads'
    assert not (target / 'runtime/stale').exists() and not (target / 'cache/stale').exists()
    endpoint = (target / 'secrets/postgres.env').read_text().split('=', 1)[1].strip()
    assert parse_qs(urlsplit(endpoint).query)['host'] == [str(target / 'runtime/s')]
    assert control.calls[-1] == ('stop', instance_services.unit_name(updated, 'postgres'))
    assert instance_services.start_blocker(updated) == ''


def test_relocation_refuses_live_services_before_mutation(relocation, tmp_path, monkeypatch):
    module, instance, control = relocation
    monkeypatch.setattr(control, 'status', lambda name: {'active': 'active', 'pid': 123, 'load': 'loaded'})
    target = tmp_path / 'relocated'
    with pytest.raises(RuntimeError, match='Stop all'):
        module.relocate(instance, target)
    assert host_instances.find(instance.name).root == instance.root and not target.exists()


def test_relocation_migration_failure_blocks_startup_and_is_resumable(relocation, tmp_path, monkeypatch):
    module, instance, control = relocation
    target = tmp_path / 'relocated'
    def broken(*args):
        raise RuntimeError('session conflict')
    monkeypatch.setattr(installer, 'code_child', broken)
    with pytest.raises(RuntimeError, match='session conflict'):
        module.relocate(instance, target)
    updated = host_instances.find(instance.name)
    assert updated.root == target and not instance.root.exists()
    assert 'relocation has not completed' in instance_services.start_blocker(updated)
    assert control.calls[-1][0] == 'stop'
    monkeypatch.setattr(installer, 'code_child', lambda *a: json.dumps({'database': {'rows': 0}, 'provider_sessions': {}}))
    assert module.relocate(updated, target)['status'] == 'relocated'
    assert instance_services.start_blocker(updated) == ''


def test_relocation_registration_failure_restores_original_root(relocation, tmp_path, monkeypatch):
    module, instance, _control = relocation
    target = tmp_path / 'relocated'
    def broken(*args):
        raise ValueError('allocation changed')
    monkeypatch.setattr(host_instances, 'relocate_registration', broken)
    with pytest.raises(ValueError, match='allocation changed'):
        module.relocate(instance, target)
    assert instance.root.is_dir() and not target.exists()
    assert load(instance.root).document == instance.document
    assert host_instances.find(instance.name).root == instance.root
    assert instance_services.start_blocker(instance) == ''


def test_remove_tree_deep_readonly_provider_session(tmp_path):
    """A real long Provider session path must not leave a retired instance behind."""
    import stat
    from management_common.filesystem_paths import filesystem_path
    from scripts.tfi_release_install import remove_tree

    root = tmp_path / "retiring-instance"
    session = root / "provider-state" / ("project-" + "x" * 170) / ("session-" + "y" * 80)
    native = filesystem_path(session)
    native.mkdir(parents=True)
    transcript = native / "session.jsonl"
    transcript.write_text("test session", encoding="utf-8")
    transcript.chmod(stat.S_IREAD)
    assert len(str(session)) > 260
    remove_tree(root)
    assert not root.exists()


@pytest.mark.parametrize('command', ['start', 'stop', 'retire', 'update-code'])
def test_cli_lifecycle_rejects_other_control_owner_before_side_effects(tmp_path, monkeypatch, command):
    from scripts.tfi_instance_manager import control_lock
    instance = load(write_instance(tmp_path / 'control-owner'))
    monkeypatch.setattr(installer, 'select', lambda _: instance)
    effects = []
    def effect(*args, **kwargs):
        effects.append(command)
        return {'status': 'stopped'}
    monkeypatch.setattr(installer, 'lifecycle', effect)
    monkeypatch.setattr(installer, 'retire', effect)
    monkeypatch.setattr(installer, 'update_code', effect)
    with control_lock(instance.root):
        assert installer.main([command, '--instance', 'fixture']) == 1
    assert effects == []
    assert installer.main([command, '--instance', 'fixture']) == 0
    assert effects == [command]


def test_cli_lifecycle_other_instance_remains_independent(tmp_path, monkeypatch):
    from scripts.tfi_instance_manager import control_lock
    first = load(write_instance(tmp_path / 'first'))
    second = load(write_instance(tmp_path / 'second'))
    monkeypatch.setattr(installer, 'select', lambda _: second)
    monkeypatch.setattr(installer, 'update_code', lambda *a, **kw: {'status': 'running'})
    with control_lock(first.root):
        assert installer.main(['update-code', '--instance', 'fixture']) == 0


@pytest.mark.parametrize('command', ['start', 'stop', 'retire', 'update-code'])
@pytest.mark.parametrize('status', ['queued', 'running'])
def test_cli_lifecycle_preserves_accepted_management_job(tmp_path, monkeypatch, command, status):
    from scripts import tfi_instance_manager as manager
    instance = load(write_instance(tmp_path / 'accepted-job'))
    monkeypatch.setattr(installer, 'select', lambda _: instance)
    monkeypatch.setattr(manager, 'operation', lambda _: {'status': status})
    def unexpected(*args, **kwargs):
        pytest.fail('CLI must not interleave with the accepted management job')
    for name in ('lifecycle', 'retire', 'update_code'):
        monkeypatch.setattr(installer, name, unexpected)
    assert installer.main([command, '--instance', 'fixture']) == 1


def test_creation_records_keep_unicode_root_under_legacy_locale(creation, tmp_path, monkeypatch):
    original=Path.read_text
    def legacy_read(path, encoding=None, errors=None):
        return original(path,encoding=encoding or 'cp1252',errors=errors)
    monkeypatch.setattr(Path,'read_text',legacy_read)
    monkeypatch.setattr(installer,'validate_runtime_paths',lambda instance: None)
    root=tmp_path/'实例中文 🧪'
    result=installer.create(creation.engineering,name='accept_unicode',root=root,postgres=creation.postgres,start=False,skip_file_verification=True)
    assert result['root']==str(root)
    assert not (root/'runtime/creation.json').exists()
