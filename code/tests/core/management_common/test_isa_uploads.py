"""Uploads: CreateUpload, its data channel and browser file removal.

:module: isa.instructions
:importance: P2
"""

from __future__ import annotations
from tests.support.runtime_configuration_support import configure_runtime, configure_service_mode, configure_socket, configure_option
from management_common.runtime_configuration import configuration
from pathlib import Path

import io
import json
import os

import pytest

from management_portal.web import asgi
from management_portal.hatg import catalog
from management_portal.hatg.contracts import InstructionCall, InstructionContext, InstructionError
from management_portal.hatg.kernel import Invocation
from management_portal.resources import isa as resource_isa, upload_records
from tests.support.permission_test_support import permissions  # noqa: F401

# Cases isolate uploads below; this keeps the instance's own store to check it.
_INSTANCE_UPLOAD_ROOT = upload_records.upload_root


def png_bytes() -> bytes:
    from PIL import Image

    buffer = io.BytesIO()
    Image.new("RGB", (4, 3), (10, 20, 30)).save(buffer, format="PNG")
    return buffer.getvalue()


@pytest.fixture(autouse=True)
def upload_root(tmp_path, monkeypatch):
    monkeypatch.setattr(upload_records, "upload_root", lambda: tmp_path / "uploads")
    return tmp_path / "uploads"


def invoke(name: str, arguments: dict, caller: str = "alice") -> Invocation:
    declaration = catalog.declaration(name)
    declaration.validate_arguments(arguments)
    return Invocation(declaration, InstructionCall(instruction=name, arguments=arguments),
                      InstructionContext(caller=caller, entry="web"), "inst_res_00000000000000000000")


def create(purpose: str, data: bytes, *, caller: str = "alice", target: str = "", media_type="image/png") -> str:
    created = resource_isa.create_upload(invoke("CreateUpload", {
        "purpose": purpose, "file_name": "picture.png", "media_type": media_type, "size": len(data),
        **({"target": target} if target else {}),
    }, caller))
    assert created["ready"] is False
    assert created["upload_url"] == f"/api/uploads/{created['upload_id']}"
    return created["upload_id"]


@pytest.mark.parametrize('creator', ['alice', 'resident_123456789abc'])
def test_bytes_complete_an_upload_once_under_par(creator, monkeypatch):
    """锁内核验 PAR，拒绝不写；中断后同身份同字节可续办，完成后冲突。"""
    data = png_bytes()
    upload_id = create("conversation_attachment", data, caller=creator)
    meta_path = upload_records.upload_root() / upload_id / "meta.json"
    original_meta = meta_path.read_bytes()
    meta = resource_isa.read_upload(upload_id)
    assert meta["created_by"] == creator
    payload = Path(meta["path"])
    from management_portal import permission_system
    monkeypatch.setattr(permission_system, "allows", lambda actor, name, args: actor == creator and name == "CreateUpload")
    for actor in ("bob", "", "user:" + creator):
        with pytest.raises(InstructionError) as denied:
            resource_isa.complete_upload(upload_id, data, actor=actor)
        assert denied.value.code == "instruction.forbidden"
        assert meta_path.read_bytes() == original_meta
        assert not payload.exists()
    # Invalid stored ownership cannot grant the caller a write.
    for bad_creator in (None, "", {"id": creator}):
        stored = json.loads(original_meta)
        stored['created_by'] = bad_creator
        bad_meta = json.dumps(stored).encode()
        meta_path.write_bytes(bad_meta)
        with pytest.raises(InstructionError) as denied:
            resource_isa.complete_upload(upload_id, data, actor=creator)
        assert denied.value.code == "instruction.forbidden"
        assert meta_path.read_bytes() == bad_meta
        assert not payload.exists()
    meta_path.write_bytes(original_meta)
    with pytest.raises(InstructionError) as short:
        resource_isa.complete_upload(upload_id, data[:-1], actor=creator)
    assert short.value.code == "instruction.invalid_arguments"
    assert meta_path.read_bytes() == original_meta
    assert not payload.exists()

    def interrupted(_meta):
        raise OSError("injected metadata interruption")

    with monkeypatch.context() as failure:
        failure.setattr(resource_isa, '_write_meta', interrupted)
        with pytest.raises(OSError, match='injected metadata interruption'):
            resource_isa.complete_upload(upload_id, data, actor=creator)
    assert payload.read_bytes() == data
    assert meta_path.read_bytes() == original_meta
    with pytest.raises(InstructionError) as denied_retry:
        resource_isa.complete_upload(upload_id, data, actor="bob")
    assert denied_retry.value.code == "instruction.forbidden"
    assert payload.read_bytes() == data and meta_path.read_bytes() == original_meta
    with pytest.raises(InstructionError) as changed_retry:
        resource_isa.complete_upload(upload_id, b'x' * len(data), actor=creator)
    assert changed_retry.value.code == "instruction.conflict"
    assert payload.read_bytes() == data and meta_path.read_bytes() == original_meta
    monkeypatch.setattr(permission_system, "allows", lambda actor, name, args: name == "CreateUpload")
    # Granting CreateUpload does not transfer the unfinished upload.
    with pytest.raises(InstructionError) as wrong_creator:
        resource_isa.complete_upload(upload_id, data, actor="bob")
    assert wrong_creator.value.code == "instruction.forbidden"
    assert payload.read_bytes() == data and meta_path.read_bytes() == original_meta
    assert resource_isa.complete_upload(upload_id, data, actor=creator)["ready"] is True
    completed_meta = meta_path.read_bytes()
    for actor, code in (("bob", "instruction.forbidden"), (creator, "instruction.conflict")):
        with pytest.raises(InstructionError) as again:
            resource_isa.complete_upload(upload_id, data, actor=actor)
        assert again.value.code == code
        assert meta_path.read_bytes() == completed_meta
        assert payload.read_bytes() == data
    assert resource_isa.read_upload(upload_id)["ready"] is True


@pytest.mark.parametrize('media_type', ['image/png', 'image/jpeg', 'image/svg+xml', ' IMAGE/PNG '])
def test_empty_image_upload_is_not_completed(media_type):
    """Empty image data must never become a ready attachment."""
    upload_id = create('conversation_attachment', b'', media_type=media_type)
    with pytest.raises(InstructionError, match='图片内容为空') as failure:
        resource_isa.complete_upload(upload_id, b'', actor='alice')
    assert failure.value.code == 'instruction.invalid_arguments'
    assert resource_isa.read_upload(upload_id)['ready'] is False


def test_source_copy_rejects_empty_images_before_creating_upload(monkeypatch, upload_root):
    from types import SimpleNamespace
    monkeypatch.setattr(resource_isa, '_service', lambda: SimpleNamespace(
        read_content=lambda *args, **kwargs: (b'', 'image/png', {'filename': 'image.png'})))
    with pytest.raises(InstructionError, match='图片内容为空'):
        resource_isa.create_upload_from_file(invoke('CreateUploadFromFile', {
            'purpose': 'conversation_attachment', 'source_address': 'workspace_fixture/file/image.png'}))
    assert not upload_root.exists()


def test_empty_text_upload_is_still_valid():
    upload_id = create('conversation_attachment', b'', media_type='text/plain')
    assert resource_isa.complete_upload(upload_id, b'', actor='alice')['ready'] is True
    assert Path(resource_isa.read_upload(upload_id)['path']).read_bytes() == b''


@pytest.mark.parametrize('name', ['meta.json', 'META.JSON', '.write.lock', 'files', '中文 空格 🧪.bin'])
def test_original_filename_is_separate_from_upload_records(name, permissions):
    from management_portal.resources import upload_files
    permissions.users('alice')
    data = b'original payload bytes'
    value = resource_isa.create_upload(invoke('CreateUpload', {
        'purpose': 'conversation_attachment', 'file_name': name,
        'media_type': 'application/octet-stream', 'size': len(data)}))
    identifier = value['upload_id']
    resource_isa.complete_upload(identifier, data, actor='alice')
    meta = resource_isa.read_upload(identifier)
    assert meta['file_name'] == name
    assert Path(meta['path']) == upload_records.upload_root() / identifier / 'files' / name
    stored = json.loads((upload_records.upload_root() / identifier / 'meta.json').read_text())
    assert stored['storage_layout'] == 'named-v1' and 'path' not in stored
    body, _, resolved = upload_files.read_content({'upload_id': identifier}, actor='alice')
    assert body == data and resolved['filename'] == name


@pytest.mark.parametrize('name', ['CON.txt', 'report:stream.txt', 'report.txt.'])
def test_native_reserved_names_are_rejected_or_preserved_without_renaming(name):
    arguments = {'purpose': 'conversation_attachment', 'file_name': name,
                 'media_type': 'text/plain', 'size': 4}
    if os.name == 'nt':
        with pytest.raises(InstructionError, match='reserved Windows'):
            resource_isa.create_upload(invoke('CreateUpload', arguments))
        return
    created = resource_isa.create_upload(invoke('CreateUpload', arguments))
    resource_isa.complete_upload(created['upload_id'], b'data', actor='alice')
    assert Path(resource_isa.read_upload(created['upload_id'])['path']).name == name


@pytest.mark.parametrize('name', ['CON.txt', 'report:stream.txt', 'report.txt.'])
def test_fixed_payload_legacy_names_stay_readable_on_every_host(name, permissions):
    from management_portal.resources import upload_files
    permissions.users('alice')
    identifier = create('conversation_attachment', b'data', media_type='text/plain')
    directory = upload_records.upload_root() / identifier
    meta = json.loads((directory / 'meta.json').read_text())
    meta.pop('storage_layout')
    meta.update(file_name=name, storage_name='payload', ready=True)
    (directory / 'meta.json').write_text(json.dumps(meta))
    (directory / 'payload').write_bytes(b'legacy')
    assert Path(resource_isa.read_upload(identifier)['path']).name == 'payload'
    data, _, resolved = upload_files.read_content({'upload_id': identifier}, actor='alice')
    assert data == b'legacy' and resolved['filename'] == name


@pytest.mark.parametrize('name', ['../outside', '/outside', r'path\outside', '.', '..', 'nul\0name'])
def test_upload_name_is_rejected_instead_of_silently_rewritten(name, upload_root):
    with pytest.raises(InstructionError, match="文件名"):
        resource_isa.create_upload(invoke('CreateUpload', {'purpose': 'conversation_attachment',
            'file_name': name, 'media_type': 'text/plain', 'size': 4}))
    assert not upload_root.exists()


@pytest.mark.parametrize('name', ['稿件 第一版.txt', 'meta.json'])
def test_real_create_put_read_download_and_copy_keep_original_name(name, permissions, monkeypatch):
    import asyncio
    from starlette.requests import Request
    from management_portal.resources import ResourceService

    permissions.users('alice', 'bob')
    service = ResourceService()
    monkeypatch.setattr(resource_isa, '_service', lambda: service)
    monkeypatch.setattr('management_portal.resources.get_resource_service', lambda: service)
    kernel = resource_isa.build_kernel()
    def call(instruction, actor='alice', **arguments):
        return kernel.execute(InstructionCall.from_payload({'instruction': instruction, 'arguments': arguments}),
                              InstructionContext(caller=actor, entry='web')).raise_for_error()

    data = '{"正文": "上传原文件"}\n'.encode()
    first = call('CreateUpload', purpose='conversation_attachment', file_name=name,
                 media_type='text/plain', size=len(data))
    identifier = first['upload_id']
    second = call('CreateUpload', purpose='conversation_attachment', file_name=name,
                  media_type='text/plain', size=len(data))
    assert first['upload_id'] != second['upload_id']
    monkeypatch.setattr(asgi, '_instruction_principal', lambda request: ('alice', 'web'))
    async def receive():
        return {'type': 'http.request', 'body': data, 'more_body': False}
    scope = {'type': 'http', 'scheme': 'http', 'server': ('testserver', 80),
             'method': 'PUT', 'path': first['upload_url'], 'query_string': b'',
             'headers': [(b'host', b'testserver'), (b'origin', b'http://testserver')],
             'path_params': {'upload_id': identifier}}
    response = asyncio.run(asgi.upload_bytes(Request(scope, receive)))
    assert response.status_code == 200, response.body
    resource_isa.complete_upload(second['upload_id'], b'X' * len(data), actor='alice')
    value = call('ReadResource', 'bob', address={'upload_id': identifier})
    assert value['text'] == data.decode() and value['name'] == name
    assert call('ReadResource', 'bob', address={'upload_id': second['upload_id']})['text'] == 'X' * len(data)
    assert Path(resource_isa.read_upload(identifier)['path']).name == name
    copied = call('CreateUploadFromFile', purpose='conversation_attachment', source_address=first['upload_url'])
    assert copied['ready'] is True and copied['upload_id'] != identifier
    assert Path(resource_isa.read_upload(copied['upload_id'])['path']).name == name
    assert call('ReadResource', 'bob', address={'upload_id': copied['upload_id']})['text'] == data.decode()

    monkeypatch.setattr(asgi, '_instruction_principal', lambda request: ('bob', 'web'))
    async def download(headers=()):
        response = await asgi.upload_content(Request({**scope, 'method': 'GET', 'query_string': b'download=1',
            'headers': [*scope['headers'], *headers]}))
        content = b''.join([chunk async for chunk in response.body_iterator]) if hasattr(response, 'body_iterator') else response.body
        return response, content
    response, content = asyncio.run(download())
    assert response.status_code == 200 and content == data
    from urllib.parse import quote
    assert quote(name) in response.headers['content-disposition']
    response, content = asyncio.run(download([(b'range', b'bytes=2-6')]))
    assert response.status_code == 206 and content == data[2:7]


@pytest.mark.parametrize('target', ['directory', 'file'])
def test_named_upload_never_follows_payload_symlinks(target, permissions, tmp_path):
    from management_portal.resources import upload_files
    permissions.users('alice')
    identifier = create('conversation_attachment', b'data', media_type='text/plain')
    directory = upload_records.upload_root() / identifier
    outside = tmp_path / 'outside'
    outside.mkdir()
    (outside / 'picture.png').write_bytes(b'secret')
    if target == 'directory':
        (directory / 'files').rmdir()
        (directory / 'files').symlink_to(outside, target_is_directory=True)
    else:
        (directory / 'files' / 'picture.png').symlink_to(outside / 'picture.png')
    with pytest.raises(InstructionError):
        resource_isa.complete_upload(identifier, b'data', actor='alice')
    assert (outside / 'picture.png').read_bytes() == b'secret'
    meta = json.loads((directory / 'meta.json').read_text())
    (directory / 'meta.json').write_text(json.dumps({**meta, 'ready': True}))
    with pytest.raises((ValueError, OSError)):
        upload_files.read_content({'upload_id': identifier}, actor='alice')


def test_completed_bytes_can_be_recovered_after_metadata_write_interruption(monkeypatch):
    identifier = create('conversation_attachment', b'data', media_type='text/plain')
    original = resource_isa._write_meta
    monkeypatch.setattr(resource_isa, '_write_meta', lambda meta: (_ for _ in ()).throw(OSError('interrupted')))
    with pytest.raises(OSError, match='interrupted'):
        resource_isa.complete_upload(identifier, b'data', actor='alice')
    monkeypatch.setattr(resource_isa, '_write_meta', original)
    with pytest.raises(InstructionError, match='内容不同'):
        resource_isa.complete_upload(identifier, b'new!', actor='alice')
    assert resource_isa.complete_upload(identifier, b'data', actor='alice')['ready']
    assert Path(resource_isa.read_upload(identifier)['path']).read_bytes() == b'data'


@pytest.mark.parametrize('layout', ['named-v1', 'fixed', 'original'])
def test_consumption_uses_the_current_payload_path_and_ignores_internal_records(layout):
    from management_common.directory.retention import RetentionStore
    from management_portal.resources.upload_consumption import consume_file
    identifier = create('post_image', png_bytes(), media_type='image/png')
    resource_isa.complete_upload(identifier, png_bytes(), actor='alice')
    path = Path(resource_isa.read_upload(identifier)['path'])
    directory = upload_records.upload_root() / identifier
    if layout != 'named-v1':
        meta = json.loads((directory / 'meta.json').read_text())
        meta.pop('storage_layout')
        destination = directory / ('payload' if layout == 'fixed' else meta['file_name'])
        if layout == 'fixed':
            meta['storage_name'] = 'payload'
        path.rename(destination)
        path = destination
        (directory / 'meta.json').write_text(json.dumps(meta))
    retention = RetentionStore()
    with retention.database.transaction() as connection:
        consume_file(directory / 'meta.json', owner_id='paper_example', connection=connection)
    assert retention.registered_children(upload_records.upload_root(), categories=('unused_upload',)) == [directory]
    with retention.database.transaction() as connection:
        consume_file(path, owner_id='paper_example', connection=connection)
    assert retention.registered_children(upload_records.upload_root(), categories=('unused_upload',)) == []
    assert retention.registered_children(upload_records.upload_root(), categories=('object_data',)) == [directory]


def test_concurrent_upload_completion_accepts_one_writer(monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from pathlib import Path
    import threading
    import time
    first, second = b'a' * 4096, b'b' * 4096
    identifier = create('conversation_attachment', first, media_type='application/octet-stream')
    arrived = threading.Barrier(2)
    original = Path.write_bytes
    def slow_write(path, data):
        time.sleep(.05)  # Keep the first writer in the previously unguarded window.
        return original(path, data)
    monkeypatch.setattr(Path, 'write_bytes', slow_write)
    def finish(data):
        arrived.wait()
        try:
            resource_isa.complete_upload(identifier, data, actor='alice')
            return 'accepted'
        except InstructionError as error:
            return error.code
    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(finish, [first, second]))
    assert sorted(results) == ['accepted', 'instruction.conflict']
    assert Path(resource_isa.read_upload(identifier)['path']).read_bytes() in (first, second)


def test_post_images_must_be_real_pictures_and_are_readable_by_signed_in_users(permissions):
    """帖子图片校验真实内容并允许已登录用户读取"""
    from management_portal.resources import upload_files
    permissions.users("alice", "bob")
    upload_id = create("post_image", b"not a picture", media_type="image/png")
    with pytest.raises(InstructionError) as invalid:
        resource_isa.complete_upload(upload_id, b"not a picture", actor="alice")
    assert invalid.value.code == "instruction.invalid_arguments"
    data = png_bytes()
    upload_id = create("post_image", data, media_type="application/octet-stream")
    resource_isa.complete_upload(upload_id, data, actor="alice")
    meta = resource_isa.read_upload(upload_id)
    assert meta["media_type"] == "image/png"
    assert upload_files.resolve({"upload_id": upload_id}, actor="bob")["exists"] is True


def test_attachments_are_readable_by_authenticated_users(permissions):
    """上传附件对创建者、管理员和其他活跃调用者均可读"""
    from management_portal.resources import upload_files
    permissions.users("alice", "admin", "viewer", "stranger")
    data = png_bytes()
    upload_id = create("conversation_attachment", data)
    resource_isa.complete_upload(upload_id, data, actor="alice")
    for caller in ("alice", "admin", "viewer", "stranger"):
        assert upload_files.resolve({"upload_id": upload_id}, actor=caller)["exists"] is True


@pytest.mark.parametrize("caller", ["alice", "bob", "admin", "resident_111111111111"])
def test_browser_upload_removal_has_no_creator_restriction(permissions, caller, monkeypatch):
    """权限系统开启时，User 和 Resident 均可删除他人已被引用的上传。"""
    from management_common.upload.retention import consumed
    import asyncio
    from starlette.requests import Request

    permissions.users("alice", "bob", "admin")
    permissions.administrator("admin")
    data = png_bytes()
    upload_id = create("conversation_attachment", data)
    resource_isa.complete_upload(upload_id, data, actor="alice")
    consumed(resource_isa._upload_dir(upload_id), owner_id="msg_upload_delete_test")
    monkeypatch.setattr(asgi, "_instruction_principal", lambda request: (caller, "web"))
    request = Request({"type": "http", "method": "DELETE", "scheme": "http",
                       "path": f"/api/uploads/{upload_id}", "server": ("testserver", 80),
                       "headers": [(b"host", b"testserver"), (b"origin", b"http://testserver")],
                       "path_params": {"upload_id": upload_id}})
    response = asyncio.run(asgi.upload_delete(request))
    assert response.status_code == 200 and b'"deleted":true' in response.body
    with pytest.raises(InstructionError) as gone:
        resource_isa.read_upload(upload_id)
    assert gone.value.code == "instruction.not_found"
    response = asyncio.run(asgi.upload_delete(request))
    assert response.status_code == 200 and b'"deleted":false' in response.body


@pytest.mark.parametrize("caller,origin,status", [("", "http://testserver", 401), ("bob", "http://evil.invalid", 403)])
def test_browser_upload_removal_authenticates_and_rejects_cross_origin(monkeypatch, caller, origin, status):
    """删除使用浏览器登录与同源校验，被拒请求不改变文件。"""
    import asyncio
    from starlette.requests import Request
    upload_id = create("conversation_attachment", png_bytes())
    monkeypatch.setattr(asgi, "_instruction_principal", lambda request: (caller, "web"))
    request = Request({"type": "http", "method": "DELETE", "scheme": "http",
                       "path": f"/api/uploads/{upload_id}", "server": ("testserver", 80),
                       "headers": [(b"host", b"testserver"), (b"origin", origin.encode())],
                       "path_params": {"upload_id": upload_id}})
    assert asyncio.run(asgi.upload_delete(request)).status_code == status
    assert resource_isa.read_upload(upload_id)["created_by"] == "alice"


def test_upload_removal_is_not_an_isa_instruction():
    """上传删除不再出现在HATG目录或ResourceService指令实现中。"""
    assert "DeleteUpload" not in catalog.instruction_catalog()
    assert "DeleteUpload" not in resource_isa.HANDLERS


def test_upload_ids_cannot_escape_the_upload_root():
    """上传标识拒绝路径逃逸"""
    for bad in ("../etc", "upload_../../x", "upload_ab/cd", "notupload_1"):
        with pytest.raises(InstructionError):
            resource_isa.read_upload(bad)


def test_avatar_uploads_must_belong_to_the_caller(monkeypatch):
    """头像设置遵守当前上传归属策略，且始终校验用途。"""
    from management_portal import permission_system
    from management_portal.web import web_isa

    data = png_bytes()
    upload_id = create("avatar", data)
    resource_isa.complete_upload(upload_id, data, actor="alice")
    stored = {}

    class Store:
        def update(self, username, payload, *, upload_directory=None):
            assert upload_directory is not None
            stored[username] = payload
            return {"kind": "upload", "version": "v1"}

    monkeypatch.setattr('management_portal.identity.user_avatar.user_avatar_store', lambda: Store())
    assert web_isa._set_avatar("bob", {"upload_id": upload_id}, "bob")["kind"] == "upload"
    assert web_isa._set_avatar("alice", {"upload_id": upload_id}, "alice") == {"kind": "upload", "version": "v1"}
    assert stored["alice"]["kind"] == "upload"
    other = create("conversation_attachment", data)
    resource_isa.complete_upload(other, data, actor="alice")
    with pytest.raises(InstructionError):
        web_isa._set_avatar("alice", {"upload_id": other}, "alice")


def test_an_oversized_declared_upload_is_refused_before_its_body_is_read(monkeypatch):
    """声明超大上传在读取请求体前返回拒绝"""
    import asyncio

    from starlette.requests import Request

    from management_portal.web import asgi
    from management_portal.resources.isa import MAX_UPLOAD_BYTES

    monkeypatch.setattr(asgi, "_instruction_principal", lambda request: ("alice", "cli"))

    async def receive():
        raise AssertionError("the body must not be read")

    scope = {
        "type": "http", "method": "PUT", "path": "/api/uploads/upload_0123456789ab",
        "headers": [(b"content-length", str(MAX_UPLOAD_BYTES + 1).encode())],
        "path_params": {"upload_id": "upload_0123456789ab"}, "query_string": b"",
    }
    response = asyncio.run(asgi.upload_bytes(Request(scope, receive)))
    assert response.status_code == 413


def test_resource_mutations_compare_the_version_get_resource_reports(monkeypatch):
    """资源变更采用 GetResource 返回的版本比较"""
    from types import SimpleNamespace

    monkeypatch.setattr(resource_isa, "_service", lambda: SimpleNamespace(
        get=lambda resource_id, actor: {"resource_id": resource_id, "version": "v7"}))
    resource_id = "article_0123456789ab"
    for name, arguments in (("UnregisterResource", {"resource_id": resource_id}),
                            ("UpdateKnowledgeFileName", {"resource_id": resource_id, "filename": "new.md", "expected_version": 7})):
        assert resource_isa.version_of(invoke(name, arguments), resource_id) == "v7"


def test_version_envelope_only_compares_the_target_resource(monkeypatch, tmp_path):
    """版本信封只比较本次指令的目标资源

    信封里写别的资源、资源下的文件地址或主机绝对路径都不读取，调用者不能借版本冲突探测文件是否存在或其内容摘要。
    """
    from types import SimpleNamespace

    probed = tmp_path / "secret.txt"
    probed.write_text("secret", encoding="utf-8")
    looked_up = []
    monkeypatch.setattr(resource_isa, "_service", lambda: SimpleNamespace(
        get=lambda resource_id, actor: looked_up.append(resource_id) or {"version": "v7"},
        read_content=lambda *args, **kwargs: looked_up.append(args[0]) or (b"secret", "text/plain", {})))
    resource_id = "article_0123456789ab"
    for name, arguments in (("UpdateResource", {"resource_id": resource_id, "changes": {"title": "x"}}),
                            ("UnregisterResource", {"resource_id": resource_id}),
                            ("UpdateKnowledgeFileName", {"resource_id": resource_id, "filename": "new.md", "expected_version": 7}),
                            ("MoveKnowledgeItems", {"project_id": "Target", "items": [{"resource_id": resource_id, "expected_version": 7}]})):
        for key in (str(probed), "/etc/hostname", f"{resource_id}/notes.md", "article_ba9876543210"):
            assert resource_isa.version_of(invoke(name, arguments), key) is None
    assert looked_up == []


def test_upload_target_and_purpose_rules_are_checked_before_bytes_are_kept(monkeypatch, upload_root):
    """保存上传字节前检查目标权限、用途和文件类型"""
    checked = []

    class Residents:
        def get_resident(self, target, caller):
            checked.append((target, caller))
            raise PermissionError("Resident is not visible to this caller")

    monkeypatch.setattr(
        "management_portal.society_service.get_society_service",
        lambda: type("Service", (), {"resident": Residents()})(),
    )
    with pytest.raises(InstructionError) as hidden:
        create("conversation_attachment", b"x", caller="stranger", target="resident_aaaaaaaaaaaa")
    assert hidden.value.code == "instruction.not_found"
    assert checked == [("resident_aaaaaaaaaaaa", "stranger")]
    assert not upload_root.exists()
    pdf = create("paper_pdf", b"not a pdf", media_type="application/pdf")
    with pytest.raises(InstructionError):
        resource_isa.complete_upload(pdf, b"not a pdf", actor="alice")
    with pytest.raises(InstructionError):
        create("post_image", b"x" * (resource_isa.POST_IMAGE_MAX_BYTES + 1))
    # A copy from an existing file follows the same type rules as the byte channel.
    monkeypatch.setattr(resource_isa, "_service", lambda: type("Service", (), {
        "read_content": staticmethod(lambda address, actor, max_bytes: (b"plain text", "text/plain", {"filename": "a.txt"})),
    })())
    with pytest.raises(InstructionError):
        resource_isa.create_upload_from_file(invoke("CreateUploadFromFile", {"purpose": "avatar", "source_address": "workspace_x/a.txt"}))


def test_oversized_read_returns_a_download_address_bound_to_its_caller(monkeypatch, tmp_path):
    """超限读取返回绑定调用者且支持分段的临时下载地址"""
    import asyncio
    import hashlib
    from types import SimpleNamespace

    from starlette.requests import Request

    blob = bytes(range(256)) * 40
    reads = []
    metadata = {"content_size": len(blob), "content_mtime_ns": 12345, "filename": "中文 download.bin", "media_type": "application/octet-stream"}

    def read_content(address, actor, max_bytes):
        raise ValueError("content exceeds the byte limit")

    def read_content_range(address, *, start, end, actor):
        reads.append((actor, start, end))
        return blob[start:end + 1], "application/octet-stream", dict(metadata)

    monkeypatch.setattr(upload_records, "upload_root", lambda: tmp_path)
    monkeypatch.setattr(resource_isa, "DOWNLOAD_CHUNK_BYTES", 4096)
    service = SimpleNamespace(
        parse_address=lambda address: SimpleNamespace(suffix=('file', 'big.bin')),
        read_content=read_content, read_content_range=read_content_range,
        resolve=lambda address, actor: dict(metadata),
    )
    monkeypatch.setattr(resource_isa, "_service", lambda: service)
    monkeypatch.setattr("management_portal.resources.get_resource_service", lambda: service)
    result = resource_isa.read_resource(invoke("ReadResource", {"address": "workspace_x/big.bin", "max_bytes": 16}))
    assert result["size"] == len(blob) and result["version"] == hashlib.sha256(blob).hexdigest()
    assert result["download_url"].startswith("/api/resources/download/") and result["expires_at"]
    token = result["download_url"].rsplit("/", 1)[-1]

    def get(caller, headers=()):
        monkeypatch.setattr(asgi, "_instruction_principal", lambda request: (caller, "web"))
        scope = {"type": "http", "method": "GET", "path": result["download_url"], "query_string": b"",
                 "headers": list(headers), "path_params": {"token": token},
                 "scheme": "http", "server": ("testserver", 80)}

        async def run():
            response = await asgi.resource_download(Request(scope))
            body = b""
            if hasattr(response, "body_iterator"):
                async for chunk in response.body_iterator:
                    body += chunk
            return response, body

        return asyncio.run(run())

    response, body = get("alice")
    assert response.status_code == 200 and body == blob
    response, body = get("alice", [(b"range", b"bytes=10-19")])
    assert response.status_code == 206 and body == blob[10:20]
    assert response.headers["content-range"] == f"bytes 10-19/{len(blob)}"
    assert 'filename*=' in response.headers['content-disposition']
    for value in ('bytes=0-1,3-4', 'invalid', 'bytes=9-2'):
        assert get('alice', [(b'range', value.encode())])[0].status_code == 416
    assert {actor for actor, _start, _end in reads} == {"alice"}
    assert get("bob")[0].status_code == 404
    original = service.read_content_range
    def deleted(*args, **kwargs):
        raise FileNotFoundError('source removed')
    service.read_content_range = deleted
    assert get('alice')[0].status_code == 404
    service.read_content_range = original
    monkeypatch.setattr(resource_isa, "_now", lambda: resource_isa.datetime.now(resource_isa.timezone.utc) + resource_isa.timedelta(hours=1))
    assert get("alice")[0].status_code == 404


def test_code_generations_of_one_instance_share_configured_upload_store(monkeypatch, session_instance_root):
    """同一实例的各部署使用该实例 uploads 区域中的同一上传目录

    :module: platform.core
    :importance: P1
    """
    from management_common.instance.manifest import load
    roots = set()
    for deployment in ("dev", "release"):
        configure_runtime(web_deployment=deployment)
        roots.add(_INSTANCE_UPLOAD_ROOT())
    assert roots == {load().root / "data" / "uploads"}


def test_unregister_preserves_post_commit_projection_receipt(monkeypatch):
    """注销指令保留已提交的领域结果和未确认索引回执"""
    from types import SimpleNamespace
    receipt = {"resource_id": "repo_123456789abc", "deleted": True,
               "index_projection": {"status": "unconfirmed", "reason": "refresh_incomplete"}}
    monkeypatch.setattr(resource_isa, "_service", lambda: SimpleNamespace(unregister=lambda *a, **kw: receipt))
    assert resource_isa.unregister_resource(invoke("UnregisterResource", {"resource_id": receipt["resource_id"]})) == receipt

def test_chat_upload_completes_and_is_accepted_while_directory_cleanup_holds_lock():
    from concurrent.futures import ThreadPoolExecutor
    from contextvars import copy_context
    from management_common.directory.retention import RetentionStore
    from management_portal.resources.upload_consumption import consume_message

    store = RetentionStore()

    def upload_and_send():
        identifier = create('conversation_attachment', b'data', media_type='text/plain')
        resource_isa.complete_upload(identifier, b'data', actor='alice')
        with store.database.transaction() as conn:
            consume_message({'role': 'user', 'content_parts': [{'upload_id': identifier}]},
                            owner_id='resident_111111111111', connection=conn)
        return identifier

    with ThreadPoolExecutor(1) as pool:
        with store.database.transaction() as blocker:
            store.queue.lock(blocker)
            identifier = pool.submit(copy_context().run, upload_and_send).result(timeout=5)
    assert Path(resource_isa.read_upload(identifier)['path']).read_bytes() == b'data'
    assert not store.registered_children(upload_records.upload_root(), categories=('object_data', 'unused_upload'))


def test_hourly_chat_expiry_includes_legacy_owners_and_preserves_avatar(upload_root, monkeypatch):
    from datetime import datetime, timedelta
    from management_common.directory.retention import RetentionStore
    from management_common.portal import paths
    from management_common.upload.retention import sweep_chat
    from tests.support.directory_task_support import run_directory_tasks

    store = RetentionStore()
    real_path = paths.path
    monkeypatch.setattr(paths, 'path', lambda key: upload_root if key == 'uploads' else real_path(key))
    identifier = create('conversation_attachment', b'data', media_type='text/plain')
    resource_isa.complete_upload(identifier, b'data', actor='alice')
    directory = upload_root / identifier
    stamp = datetime.fromisoformat(resource_isa.read_upload(identifier)['created_at'].replace('Z', '+00:00'))
    store.declare(directory, category='object_data', owner_id='resident_111111111111')
    old_unused = create('conversation_attachment', b'draft', media_type='text/plain')
    store.declare(upload_root / old_unused, category='unused_upload', owner_id=old_unused, created_at=stamp)
    store.sweep(now=stamp + timedelta(days=7), owner_id=old_unused)
    assert not store.queue.pending_at(upload_root / old_unused)
    avatar = create('avatar', png_bytes())
    resource_isa.complete_upload(avatar, png_bytes(), actor='alice')
    store.used(upload_root / avatar, owner_id='user_avatar')
    store.release_owner('resident_111111111111')
    assert not store.queue.pending_at(directory)
    assert sweep_chat(upload_root, now=stamp + timedelta(days=30, microseconds=-1)) == {'queued': 0, 'errors': []}
    from management_portal.workbench.integration.directory_maintenance import run
    report = run(test_roots=[], now=stamp + timedelta(days=30))
    assert report['chat_attachments']['errors'] == []
    assert store.queue.pending_at(directory)
    run_directory_tasks(store.queue)
    assert not directory.exists()
    assert Path(resource_isa.read_upload(avatar)['path']).exists()

def test_chat_cleanup_reconciles_directly_removed_bytes_and_retains_live_file():
    from management_common.upload.retention import sweep_chat
    from management_common.directory.retention import RetentionStore
    from tests.support.directory_task_support import run_directory_tasks
    root = upload_records.upload_root()
    handles = [create('conversation_attachment', b'data', media_type='text/plain') for _ in range(2)]
    for identifier in handles:
        resource_isa.complete_upload(identifier, b'data', actor='alice')
    Path(resource_isa.read_upload(handles[0])['path']).unlink()
    assert sweep_chat(root) == {'queued': 1, 'errors': []}
    run_directory_tasks(RetentionStore().queue)
    assert not (root / handles[0]).exists()
    assert Path(resource_isa.read_upload(handles[1])['path']).read_bytes() == b'data'
