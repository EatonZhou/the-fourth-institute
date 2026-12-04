"""Release test samples through product owners before removing their files."""
from __future__ import annotations

from management_common.feature_contributions import contribution, contributions

import json
import hashlib
import re
import uuid
from pathlib import Path

from management_portal.hatg.contracts import InstructionError
from management_portal.runtime.shared_state import atomic_replace_json, exclusive_file_lock
from management_portal.features.test_framework.tau_residents import TAU_ACTOR
from management_common.directory.paths import remove_path
from management_common.resource.identity import get_resource_type_registry


def _resource_type(resource_id: str) -> str:
    """Project names are identity exceptions, not resource-ID prefixes."""
    identity = get_resource_type_registry()
    try:
        return identity.parse(resource_id).resource_type
    except ValueError:
        identity.validate(resource_id, 'project')
        return 'project'


def resource_release_order(resource_id: str) -> int:
    # Business owners release their own projections before direct allocations.
    return {'resident': 1, 'lineage': 2, 'workspace': 3}.get(_resource_type(resource_id), 0)


def release_scoped_wall(lifecycle, scope, *, root=None, timeout=30):
    """Release typed registrations before either Case or Run cleanup can touch dependencies."""
    from . import tau_fixture_paths
    from .paths import state_root

    if not scope:
        return []
    scope_id = scope['id']
    pending = [rid for rid in lifecycle.pending(scope_id) if re.fullmatch(r'project-[0-9a-f]{16}', rid)]
    content = tau_fixture_paths.content_root_for_scope(scope_id)
    key = 'project-' + hashlib.sha256(str(content).encode()).hexdigest()[:16]
    # Run cleanup can settle the allocation before Case cleanup writes its
    # receipt. Read the owner's proof again without mutating that generation.
    confirm_legacy = (root is not None and key not in pending and (root / 'wall-registration.json').is_file()
                      and lifecycle.owns(scope_id, key))
    if not pending and not confirm_legacy:
        return []
    release = contribution('test.release_scoped_wall')
    if release is None:
        raise RuntimeError('WALL fixture owner is unavailable')

    def original_registration():
        nonlocal root
        if root is None:
            case = scope['case_id']
            run = scope['run_id']
            if Path(case).name != case or Path(run).name != run:
                raise ValueError('Invalid case identity in lifecycle')
            base = state_root() / 'run-artifacts' / run
            roots = [p / case for p in base.iterdir() if p.is_dir() and not p.is_symlink()
                     and hashlib.sha256(str(p / case).encode()).hexdigest() == scope_id]
            root = roots[0] if len(roots) == 1 else None
        if (root is None or hashlib.sha256(str(root.resolve()).encode()).hexdigest() != scope_id
                or tau_fixture_paths.inspect_content(root) != content):
            raise ValueError(f'{key}: legacy WALL allocation requires its original fixture scope')
        receipt = root / 'wall-registration.json'
        if receipt.is_symlink() or not receipt.is_file():
            raise ValueError(f'{key}: legacy WALL registration receipt is missing')
        legacy = json.loads(receipt.read_text())['project']
        if legacy.get('id') != key or legacy.get('root') != str(content) or not legacy.get('project_id'):
            raise ValueError(f'{key}: legacy WALL registration does not match the allocated directory')
        return legacy

    receipts = release(scope_id, TAU_ACTOR, pending, content=content, root_key=key,
                       original_registration=original_registration, confirm_legacy=confirm_legacy, timeout=timeout)
    for receipt in receipts:
        if receipt['wall_id'] in pending:
            lifecycle.released(scope_id, receipt['wall_id'])
    return receipts


def _release_resource(resource_id: str, key: str) -> None:
    """Resume an ambiguous release; replace only a definitively failed request."""
    from management_common.instance.manifest import instance_runtime_root
    directory = instance_runtime_root() / 'test-resource-cleanup'
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / (hashlib.sha256(key.encode()).hexdigest() + '.json')
    if key.startswith('test-release:') and _resource_type(resource_id) == 'project':
        # Case cleanup and Run cleanup may overlap. Once a receipt is pinned,
        # neither caller may renew the identity deletion under a different key.
        with exclusive_file_lock(path.with_suffix('.lock')):
            return _journaled_release(resource_id, key, path)
    return _journaled_release(resource_id, key, path)


def _journaled_release(resource_id, key, path):
    if path.is_symlink():
        raise ValueError('Resource cleanup journal cannot be a symlink')
    state = json.loads(path.read_text()) if path.exists() else {}
    if state and (state.get('resource_id') != resource_id or state.get('scope_key') != key):
        raise ValueError('Resource cleanup journal identity changed')
    if state.get('completed'):
        return
    if state.get('project_deleted_at'):
        _resume_project(resource_id, state)
        state['completed'] = True
        atomic_replace_json(path, state)
        return
    if state and not state.get('rejected'):
        # An old RPC failure may not have carried a reliable commit_state.
        # Resolve its durable execution before renewing a cleanup attempt;
        # executing/unknown requests retain their original key.
        from management_portal.hatg import isa_client
        instruction = {'project': 'DeleteProject', 'family': 'Unfamilize'}.get(
            _resource_type(resource_id), 'UnregisterResource')
        try:
            previous = isa_client.call(TAU_ACTOR, 'GetInstructionExecution', {
                'instruction': instruction, 'idempotency_key': state['key'],
            })
        except InstructionError:
            previous = {}
        if previous.get('status') == 'failed':
            state['rejected'] = previous.get('instruction_id') or 'failed'
            state.setdefault('previous_attempts', []).append({
                'key': state['key'], 'execution': previous,
            })
            atomic_replace_json(path, state)
    if not state or state.get('rejected'):
        state = {**state, 'resource_id': resource_id, 'scope_key': key,
                 'key': key + ':' + uuid.uuid4().hex}
        state.pop('rejected', None)
        atomic_replace_json(path, state)
    try:
        pending = _release_resource_once(resource_id, state['key'])
    except InstructionError as error:
        if error.commit_state == 'not_committed' and error.code != 'instruction.in_progress':
            state['rejected'] = error.code
            atomic_replace_json(path, state)
        raise
    if pending is not None:
        # Pin the committed receipt before any effect can run. Subsequent
        # cleanup passes resume it without submitting another DeleteProject.
        state['project_deleted_at'] = pending['deleted_at']
        state['project_deletion_id'] = pending.get('deletion_id')
        atomic_replace_json(path, state)
        _resume_project(resource_id, state)
    state['completed'] = True
    atomic_replace_json(path, state)


def _resume_project(project_id, state):
    from management_portal.resources import get_resource_service

    scope_id = _release_scope_id(project_id, state['key'])
    effects = get_resource_service().resume_scoped_project_deletion(
        project_id, scope_id=scope_id, actor=TAU_ACTOR, deleted_at=state['project_deleted_at'],
        deletion_id=state.get('project_deletion_id'))
    if effects['status'] != 'complete':
        raise RuntimeError('Project deletion has unfinished owner effects')


def _denied_confirmation(error, resource_id, instruction, *, result=None, failure=None):
    """Keep the original refusal and the same actor's limited read diagnosis."""
    confirmation = {'actor': TAU_ACTOR, 'resource_id': resource_id,
                    'instruction': instruction, 'outcome': 'unconfirmed'}
    if failure is not None:
        confirmation['error'] = {'code': failure.code,
                                 'reason': failure.details.get('reason', '')}
        outcome = failure.code
    else:
        record = (result or {}).get('resource') or {}
        if record.get('resource_id') == resource_id:
            confirmation['outcome'] = 'resource_exists'
            confirmation['status'] = (record.get('attributes') or {}).get('status', '')
        outcome = confirmation['outcome']
    return InstructionError(
        error.code,
        f'{error}; cleanup confirmation {instruction}: {outcome}; actor={TAU_ACTOR}',
        http_status=error.http_status, retryable=error.retryable,
        commit_state=error.commit_state,
        details={**error.details, 'cleanup_confirmation': confirmation},
    )


def _release_scope_id(resource_id, key):
    match = re.fullmatch(r'test-release:([0-9a-f]{64}):' + re.escape(resource_id) + r':[0-9a-f]{32}', key)
    return match[1] if match else ''


def _closed_test_project_is_absent(resource_id, scope_id):
    """Settle an allocated test name with no live or pending owner, without deleting it."""
    from management_common.resource.lifecycle import LifecycleStore
    from management_portal.resources.project_deletion_effects import registration_release_complete

    lifecycle = LifecycleStore()
    scope = lifecycle.scope(scope_id)
    if (not scope or scope['state'] != 'closing' or scope['actor'] != TAU_ACTOR
            or resource_id not in lifecycle.pending(scope_id)):
        return False
    if not registration_release_complete(resource_id):
        return False
    absent = contribution("test.wall_project_absent")
    return absent is not None and absent(resource_id, TAU_ACTOR)


def _release_resource_once(resource_id: str, key: str) -> dict | None:
    """Use the lifecycle owner, including when the UI already removed it."""
    from management_portal.hatg import isa_client

    if resource_id.startswith('upload_'):
        from management_portal.resources.upload_files import remove_upload
        remove_upload(resource_id)
        return
    if resource_id.startswith('script_run_'):
        from .run_cleanup import delete_script_run
        delete_script_run(resource_id, _release_scope_id(resource_id, key))
        return

    try:
        if _resource_type(resource_id) == 'project':
            # Project is a registered identity exception, including names
            # beginning with "project-". Reuse the same deletion request even
            # after the identity is gone: its effects may still be pending.
            scope_id = _release_scope_id(resource_id, key)
            if key.startswith('test-release:'):
                from management_common.resource.lifecycle import LifecycleStore
                lifecycle = LifecycleStore()
                scope = lifecycle.scope(scope_id)
                if not scope or scope['actor'] != TAU_ACTOR:
                    raise ValueError('Project cleanup scope does not belong to the caller')
                if resource_id not in lifecycle.pending(scope_id):
                    if lifecycle.owns(scope_id, resource_id):
                        return  # Already released; a same-name successor is independent.
                    raise ValueError('Project cleanup requires an allocated Project')
                if scope['state'] != 'closing':
                    raise ValueError('Project cleanup requires a closing allocation')
            try:
                result = isa_client.call(TAU_ACTOR, 'DeleteProject', {'project_id': resource_id}, key=key)
            except InstructionError as error:
                if error.code == 'instruction.forbidden':
                    # A completed deletion removed its permission facts. Ask
                    # the owner for this actor's receipt; never infer absence
                    # from a denied read or bypass authorization to delete.
                    try:
                        result = isa_client.call(TAU_ACTOR, 'GetProjectDeletion', {'project_id': resource_id})
                    except InstructionError as confirmation_error:
                        if (confirmation_error.code == 'instruction.not_found'
                                and confirmation_error.details.get('reason') != 'no_permit'
                                and _closed_test_project_is_absent(resource_id, scope_id)):
                            return
                        raise _denied_confirmation(error, resource_id, 'GetProjectDeletion',
                                                   failure=confirmation_error) from error
                elif error.code == 'instruction.not_found' and error.details.get('reason') != 'no_permit':
                    return
                else:
                    raise
            if (result.get('project_id') != resource_id
                    or result.get('registration_status') != 'unregistered'):
                raise RuntimeError('Project deletion has unconfirmed owner effects')
            status = result.get('effects', {}).get('status')
            if status == 'complete':
                return
            if status == 'pending' and result.get('deleted_at') and scope_id:
                return result
            raise RuntimeError('Project deletion has unfinished owner effects')
        if resource_id.startswith('family_'):
            # Family is a domain-owned projection, not a registry mutation.
            # Unfamilize preserves members that may predate this test; the
            # allocation scope independently deletes only newly made members.
            resolved = isa_client.call(TAU_ACTOR, 'ResolveResource', {'address': resource_id})
            resource = resolved['resource']
            lineage_id = resource.get('attributes', {}).get('lineage_id', '')
            if resource.get('resource_id') != resource_id or not re.fullmatch(r'lineage_[0-9a-f]{12}', lineage_id):
                raise ValueError('Family cleanup requires its authoritative Lineage')
            isa_client.call(TAU_ACTOR, 'Unfamilize',
                            {'lineage_id': lineage_id, 'family_id': resource_id}, key=key)
            return
        isa_client.call(TAU_ACTOR, 'UnregisterResource', {'resource_id': resource_id}, key=key)
    except InstructionError as exc:
        if exc.code == 'instruction.not_found' and exc.details.get('reason') != 'no_permit':
            return
        if exc.code == 'instruction.forbidden' and _resource_type(resource_id) != 'project':
            # Unregistration removes permission facts too. A second deletion
            # can therefore fail authorization before reaching the owner.
            # Only the ordinary resolver's explicit absence confirms cleanup;
            # denial, unavailable services and existing resources stay pending.
            try:
                result = isa_client.call(TAU_ACTOR, 'ResolveResource', {'address': resource_id})
            except InstructionError as resolution:
                if resolution.code == 'instruction.not_found' and resolution.details.get('reason') != 'no_permit':
                    return
                raise _denied_confirmation(exc, resource_id, 'ResolveResource',
                                           failure=resolution) from exc
            raise _denied_confirmation(exc, resource_id, 'ResolveResource', result=result) from exc
        raise


def _fixture_workspaces(roots: list[Path]) -> list[str]:
    """Find registrations that must not be erased with the fixture directory.

    Location detects a blocker, never proves this case allocated the object.
    """
    from management_portal.resources.workspace.store import get_workspace_store
    roots = [root.resolve() for root in roots if not root.is_symlink()
             and (not root.exists() or root.is_dir())]
    if not roots:
        return []
    # A permission-filtered discovery query cannot prove there are no hidden
    # registrations below a directory. Keep the authoritative guard, including
    # its explicit offline-migration prerequisite, until its owner provides a
    # service-side inventory with the same complete semantics.
    return [wid for wid, record in get_workspace_store().descriptors().items()
            if record['status'] == 'active' and any(
                Path(record['attributes']['path']).is_relative_to(root) for root in roots)]


def cleanup(run_dir: Path, *, timeout: float = 30) -> dict:

    root = run_dir.resolve()
    from management_common.resource.lifecycle import LifecycleStore

    lifecycle = LifecycleStore()
    scope_id = hashlib.sha256(str(root).encode()).hexdigest()
    lifecycle.request_close(scope_id)
    manifest_path = root / 'test-fixtures.json'
    if manifest_path.is_symlink():
        raise ValueError('测试清理清单不能是符号链接')
    manifest = json.loads(manifest_path.read_text()) if manifest_path.exists() else {}
    if not isinstance(manifest, dict):
        raise ValueError('测试清理清单必须是对象')
    from management_portal.features.test_framework import tau_fixture_paths
    standalone = tau_fixture_paths.inspect(root)
    content = tau_fixture_paths.inspect_content(root)
    resources = manifest.get('resources', [])
    if not isinstance(resources, list) or any(
        not isinstance(resource_id, str)
        or not resource_id.strip() or '/' in resource_id or '\x00' in resource_id
        for resource_id in resources
    ):
        raise ValueError('测试清理清单 resources 必须是资源或 Project ID 字符串数组，不接受对象或删除状态声明')
    unowned = [rid for rid in resources if not lifecycle.owns(scope_id, rid)]
    if unowned:
        raise ValueError('测试清理对象缺少本轮分配记录，保留对象和文件：' + ', '.join(unowned))
    uploads = manifest.get('uploads', [])
    if not isinstance(uploads, list) or any(
        not isinstance(upload_id, str) or not re.fullmatch(r'upload_[0-9a-f]{24}', upload_id)
        for upload_id in uploads
    ):
        raise ValueError('测试清理清单 uploads 必须是 CreateUpload 返回的上传句柄字符串数组')
    if any(not lifecycle.owns(scope_id, uid) for uid in uploads):
        raise ValueError('测试上传缺少本轮分配记录，保留文件和清单')
    # Feature owners compare their creation provenance with the actual case,
    # not a scope supplied in a handwritten manifest.
    manifest['_resource_lifecycle_id'] = scope_id
    # Source/script folders are an execution contract, independent of whether
    # the report parsed or its author cited one of the files as evidence.
    scratch = [root / name for name in ('fixtures', 'helpers')]
    owned_content = [*([content] if content else []), *([standalone[0]] if standalone else [])]
    errors, released = [], {}
    wall = release_scoped_wall(lifecycle, lifecycle.scope(scope_id), root=root, timeout=timeout)
    if wall:
        released['wall_unregister_receipts'] = wall
        released['projects'] = [r['wall_id'] for r in wall]
    if manifest or any(p.exists() for p in [*scratch, *owned_content]):
        # Each feature releases what the run made in it (WALL: projects under
        # the run, recorded cards); its owner, not the test, does the work.
        for source in [root, *(path for path in owned_content if path.exists())]:
            for _feature, release in contributions('test.fixtures'):
                report, failed = release(source, manifest, TAU_ACTOR, timeout=timeout)
                for name, value in report.items():
                    if name in released and isinstance(value, (list, int)):
                        released[name] += value
                    else:
                        released[name] = value
                errors.extend(failed)
    if errors:
        raise RuntimeError('；'.join(errors))
    scoped_ids = {r['wall_id'] for r in wall}
    for project_id in released.get('projects', []):
        if project_id not in scoped_ids:
            lifecycle.released(scope_id, project_id)
    # WALL/background owners have stopped their work before waiting for the
    # last allocation lease; otherwise cleanup waits on the work it must stop.
    lifecycle.seal(scope_id, timeout=timeout)
    # A manifest is a reminder of actual allocations, never deletion authority.
    automatic = lifecycle.pending(scope_id)
    # Business objects own their projection members; release those objects
    # before any directly allocated members or temporary teams.
    # A manifest can still name an allocation already released by its owner
    # (notably a WALL registration whose ID also parses as a Project name).
    # Only the sealed lifecycle's pending set authorizes another release.
    resources[:] = [rid for rid in resources if rid in automatic]
    uploads[:] = [rid for rid in uploads if rid in automatic]
    targets = sorted(automatic, key=resource_release_order)
    released_resources = []
    released_uploads = []
    for resource_id in targets:
        try:
            key = f'test-release:{scope_id}:{resource_id}'
            _release_resource(resource_id, key)
            lifecycle.released(scope_id, resource_id)
            released_resources.append(resource_id)
            if resource_id in resources:
                resources.remove(resource_id)
            if resource_id.startswith('upload_'):
                released_uploads.append(resource_id)
                if resource_id in uploads:
                    uploads.remove(resource_id)
        except Exception as exc:
            errors.append(f'{resource_id}: {exc}')
    if manifest_path.exists():
        atomic_replace_json(manifest_path, manifest)
    remaining = _fixture_workspaces([root / 'fixtures', *owned_content])
    if remaining:
        errors.append('夹具目录仍有已登记 Workspace，不能凭路径删除或声称完成：' + ', '.join(remaining))
    if errors:
        # A registered/running project must keep its files for the next attempt.
        raise RuntimeError('；'.join(errors))
    from .tau_fixture_access import release_workspace_access
    from .tau_legacy_access import reconcile_readiness
    from management_portal.hatg import isa_client
    def instruction(name, args, **kwargs):
        return isa_client.call(TAU_ACTOR, name, args, **kwargs)
    legacy_access = reconcile_readiness(root, scope_id, lifecycle, TAU_ACTOR, instruction)
    permissions = [] if legacy_access else release_workspace_access(root, instruction=instruction)
    from management_portal.resources.creation import finish_scope_creations
    creation_errors = finish_scope_creations(scope_id) if lifecycle.scope(scope_id) else []
    if creation_errors:
        raise RuntimeError('；'.join(creation_errors))
    standalone_paths = tau_fixture_paths.cleanup(root)
    if content and content.exists():
        # Recheck the receipt after the product owners have finished.
        remove_path(tau_fixture_paths.inspect_content(root))
        standalone_paths.append(str(content))
    lifecycle.complete(scope_id)
    removed = standalone_paths
    for path in scratch:
        if path.is_symlink():
            path.unlink()
        elif path.exists():
            remove_path(path)
        removed.append(path.name)
    # Remove legacy helpers at the evidence root too. Logs/screenshots survive
    # failure and cancellation; executable helper files are never evidence.
    for path in root.rglob('*'):
        if path.is_file() and path.suffix.lower() in {'.py', '.pyc', '.js', '.cjs', '.mjs', '.sh'}:
            path.unlink()
            removed.append(str(path.relative_to(root)))
    return {**released, **({'legacy_access': legacy_access} if legacy_access else {}), 'paths': removed,
            'resource_lifecycle_id': scope_id, 'resources': released_resources, 'uploads': released_uploads,
            'permissions': permissions}
