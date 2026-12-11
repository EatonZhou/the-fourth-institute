"""Upload consumption is an accepted write, never validation or a read.

:module: platform.core
"""
from tests.support.directory_task_support import run_directory_tasks
from tests.support.retention_consumers_test_support import artifact
from datetime import datetime, timezone

import pytest

from management_common.directory.retention import RetentionStore
from management_common.upload.retention import created
from tests.support.resident_conversation_deleted_contract_test_support import active_repository
from tests.support.resident_execution_test_support import resident_record, input_delivery


@pytest.fixture
def upload(tmp_path, monkeypatch):
    monkeypatch.setattr("management_portal.resources.upload_records.upload_root", lambda: tmp_path)
    identifier = 'upload_' + 'a' * 24
    directory = tmp_path / identifier
    directory.mkdir()
    created(directory, upload_id=identifier, created_at=datetime.now(timezone.utc))
    return identifier, directory




def test_delete_user_releases_owned_upload_in_identity_transaction(upload):
    from management_portal.permission_system.access.portal_access_control import PortalAccessStore
    from management_common.upload.retention import consumed
    users = PortalAccessStore()
    users.upsert_user('upload-owner', actor='sample_admin')
    _identifier, directory = upload
    consumed(directory, owner_id='upload-owner')
    users.delete_user('upload-owner', actor='sample_admin')
    queue = RetentionStore().queue
    assert queue.status(owner_id='upload-owner')
    run_directory_tasks(queue)
    assert not directory.exists()


def test_consumption_cannot_silently_accept_an_unmigrated_upload(tmp_path):
    from management_common.upload.retention import consumed
    directory = tmp_path / 'unmigrated'
    directory.mkdir()
    with pytest.raises(ValueError, match='migration'):
        consumed(directory, owner_id='resident_111111111111')


def message(upload_id, message_id='message_111111111111'):
    return {'message_id': message_id, 'role': 'user', 'author_id': 'alice',
            'created_at': '2026-11-02T00:00:00Z',
            'content_parts': [{'type': 'text', 'text': 'look'},
                              {'type': 'image', 'upload_id': upload_id}]}


@pytest.mark.parametrize('method', ['accept_user_message', 'commit_user_message'])
def test_accepted_chat_upload_survives_each_consumer(active_repository, upload, monkeypatch, method):
    repo = active_repository
    identifier, directory = upload
    import json
    from management_common.portal import paths
    real_path = paths.path
    monkeypatch.setattr(paths, 'path', lambda key: directory.parent if key == 'uploads' else real_path(key))
    first, second = 'resident_111111111111', 'resident_222222222222'
    (directory / 'photo').write_bytes(b'photo')
    (directory / 'meta.json').write_text(json.dumps({
        'upload_id': identifier, 'file_name': 'photo', 'purpose': 'conversation_attachment', 'ready': True,
    }))
    # Simulate a conversation attachment already adopted by a Resident before upgrade.
    store = RetentionStore()
    store.used(directory, owner_id=first)
    accept = getattr(repo, method)
    with pytest.raises(KeyError):
        accept('resident_333333333333', message(identifier))
    accept(first, message(identifier))
    accept(second, message(identifier))
    with pytest.raises(ValueError):
        accept(first, message('upload_' + 'b' * 24))
    for owner in (first, second):
        store.release_owner(owner)
    run_directory_tasks(store.queue)
    assert (directory / 'photo').read_bytes() == b'photo'


def test_avatar_consumes_only_after_valid_save(upload):
    from management_portal.identity.avatar_database import DatabaseAvatarStore
    from management_portal.identity.avatar_store import ScopeAvatarSubjects; from management_portal.resources.avatar_uploads import change_avatar
    from PIL import Image
    import json
    identifier, directory = upload
    image = directory / 'avatar.png'
    image.write_bytes(b'invalid image')
    (directory / 'meta.json').write_text(json.dumps({'upload_id': identifier, 'purpose': 'avatar',
        'ready': True, 'created_by': 'alice', 'file_name': image.name, 'path': str(image)}))
    store = DatabaseAvatarStore(ScopeAvatarSubjects(), 'scope')
    subject = 'lineage:lineage_111111111111'
    with pytest.raises(ValueError):
        change_avatar(store, subject, {'upload_id': identifier}, 'alice')
    assert artifact(directory)['category'] == 'unused_upload'
    Image.new('RGB', (32, 32), 'red').save(image)
    change_avatar(store, subject, {'upload_id': identifier}, 'alice')
    assert artifact(directory)['owner_id'] == 'lineage_111111111111'


@pytest.mark.usefixtures('registered_execution_defaults')
@pytest.mark.parametrize('route', ['bootstrap', 'queue', 'facade'])
def test_resident_intake_validates_before_consuming(input_delivery, upload, monkeypatch, route):
    import json
    from management_portal.society_service.resident import intake_domain as intake
    from management_portal.society_service.resident import backend as resident_backend; from management_portal.society_service.family import facade as family_facade, recovery as family_recovery
    from management_portal.society_service.resident import conversation_stream as resident_conversation_stream
    from tests.support.resident_execution_test_support import VALID_PNG_BYTES
    identifier, directory = upload
    image = directory / 'image.png'
    image.write_bytes(VALID_PNG_BYTES)
    meta = {'upload_id': identifier, 'purpose': 'conversation_attachment', 'ready': False,
            'created_by': 'CASE-A', 'file_name': image.name, 'media_type': 'image/png'}
    (directory / 'meta.json').write_text(json.dumps(meta))
    rid = input_delivery['resident_id']
    if route == 'bootstrap':
        monkeypatch.setattr(resident_backend, 'record_session_id', lambda record: '')
    elif route == 'queue':
        intake.deliver_resident_message_content(rid, 'CASE-A', 'first input', message_id='msg_3333333333333333')
    elif route == 'facade':
        monkeypatch.setattr(family_facade, 'is_facade', lambda record: True)
        monkeypatch.setattr(family_recovery, 'register', lambda *a, **k: None)
        monkeypatch.setattr(family_recovery, 'handle', lambda *a, **k: None)
        monkeypatch.setattr(family_facade, 'show_request', lambda *a, **k: None)
    media = [{'media_type': 'image', 'upload_id': identifier}]
    def send(message_id):
        return intake.deliver_resident_message_content(rid, 'CASE-A', 'look', message_id=message_id,
                                                       input_media=media)
    with pytest.raises(ValueError, match='上传完成'):
        send('msg_4444444444444444')
    assert artifact(directory)['category'] == 'unused_upload'
    meta['ready'] = True
    (directory / 'meta.json').write_text(json.dumps(meta))
    send('msg_5555555555555555')
    assert artifact(directory)['category'] == 'unused_upload'
    assert resident_conversation_stream.get_repository().messages.stored_message(rid, 'msg_5555555555555555')
