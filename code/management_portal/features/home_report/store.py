"""Persistent report presentations. Registry owns identity; assets are never cache.

All entry points reauthorize both the report and its original source reads.
No caller-supplied file path, HTML or source snapshot is accepted for writes.
"""
from __future__ import annotations

import copy
from management_common.clock import utc_now_offset_auto as now
from management_common.file.lock import lock_stream
import hashlib
import json
import re
import shutil
import uuid
from io import BytesIO
from zipfile import ZipFile, BadZipFile
from contextlib import contextmanager, nullcontext

from management_portal.features.home_report.report import build_report, reauthorize
from management_portal.features.home_report.quality import bind, quality, correction
from management_portal.resources.errors import ResourceVersionConflict
from management_portal.resources.registry_store import get_registry_store

from .report_reader import (
    COLLECTION, EXPLANATIONS, IDENTITY, ORIGINS, ReportReader,
    require_permission as require_permission, revision_number,
)


def authored_package_required():
    """A source snapshot is evidence, not a newly authored deliverable."""
    from management_portal.resources.errors import ResourceOperationError
    raise ResourceOperationError(
        'report.authored_package_required',
        '新汇报需要作者完成的固定解释包；请使用 /api/home-report/explanations 用清单地址登记。',
        422,
    )


class ReportStore(ReportReader):
    def origin(self, actor, key):
        binding = self.origin_binding(actor, key)
        return self.response(binding["report_id"], actor, binding["revision"])

    def reopen_origin(self, payload, actor):
        """Compatibility for existing saved origins; never materialize a source."""
        origin = self.origin_id(actor, payload.get("origin_key"))
        if not self.registry.get(ORIGINS, origin):
            authored_package_required()
        existing = self.origin(actor, payload['origin_key'])
        if 'quality' in payload and quality(payload['quality']) != existing.get('quality', 'medium'):
            raise ResourceVersionConflict('此请求已绑定其他质量的固定汇报；请显式刷新为新版本')
        return existing

    @contextmanager
    def writer(self, identifier, *, creating=False):
        """Short directory/registry transaction; no long media work in this lock."""
        from management_portal.resources.directory.registrations import directory_writer, is_deleted
        from management_common.directory.cleanup_store import get_directory_cleanup_store
        with directory_writer(COLLECTION, ORIGINS, EXPLANATIONS) as writer:
            if is_deleted(identifier, connection=writer.connection):
                raise FileNotFoundError('汇报已删除')
            get_directory_cleanup_store().assert_available(self.directory(identifier), connection=writer.connection)
            if not creating and writer.get(COLLECTION,identifier) is None:
                raise FileNotFoundError('汇报已删除')
            yield writer

    @contextmanager
    def lock(self, identifier):
        # Cross-process lock outside the asset subtree also serializes deletion.
        self.directory(identifier)
        locks = self.root / ".locks"
        locks.mkdir(parents=True, exist_ok=True, mode=0o700)
        with (locks / identifier).open("a+b") as stream, lock_stream(stream):
            yield

    @staticmethod
    def require_template(snapshot):
        if snapshot.get('content_kind') == 'explanation':
            raise ValueError('此汇报引用固定解释包；请通过explanation_target使用解释页的创作、审核和媒体入口')

    def reference(self, identifier, number, snapshot):
        return {"view": "report", "target": {"kind": "report", "id": identifier, "revision": number},
                "title": str(snapshot['title']),
                "address": f"{identifier}/revision/{number}", "version": snapshot["version"],
                "checked_at": snapshot["checked_at"]}

    def response(self, identifier, actor, revision=None):
        record, number, snapshot = self.get(identifier, actor, revision)
        if snapshot.get('content_kind') == 'explanation':
            return {**snapshot, 'report_id': identifier, 'revision': number, 'latest_revision': record['revision'],
                    'reference': self.reference(identifier, number, snapshot),
                    'exports': self.exports(identifier, number, snapshot)}
        from management_portal.features.home_report.media_bundles import PersistentMedia
        from management_portal.features.home_report.review import status
        return {**snapshot, "report_id": identifier, "revision": number, "latest_revision": record["revision"],
                "reference": self.reference(identifier, number, snapshot),
                "review": status(self, identifier, number, actor),
                "media": PersistentMedia(self).status(identifier, number, actor),
                "exports": self.exports(identifier, number, snapshot)}

    @staticmethod
    def exports(identifier, number, snapshot):
        base = f"/api/home-report/reports/{identifier}/{number}/file/"
        if snapshot.get('content_kind') == 'explanation':
            return [{'name': 'report.json', 'url': base + 'report.json'}]
        names = ['report.html','report.json','slides.pptx'] + [a['filename'] for a in snapshot.get('attachments',[])]
        if snapshot.get('quality') == 'low':
            names = ['report.json'] + [a['filename'] for a in snapshot.get('attachments',[])]
        if 'markdown' in snapshot:
            names.insert(0, 'report.md')
        return [{"name": name, "url": base + name} for name in names]

    def _save_revision(self, identifier, number, snapshot, attachments=None):
        from management_portal.features.home_report.exports import write_exports
        parent = self.directory(identifier)
        parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        destination = parent / str(number)
        if destination.exists():
            previous = json.loads((destination / 'report.json').read_text(encoding='utf-8'))
            if previous.get('version') != snapshot.get('version'):
                raise FileExistsError('未完成版本与当前快照不符，需要恢复原创建请求')
            names = ['report.json','report.html','slides.pptx'] + [item['filename'] for item in previous.get('attachments',[])]
            if previous.get('quality') == 'low' or previous.get('content_kind') == 'explanation':
                names = ['report.json'] + [item['filename'] for item in previous.get('attachments',[])]
            if 'markdown' in previous:
                names.append('report.md')
            return {'report':previous,'assets':{name:hashlib.sha256((destination/name).read_bytes()).hexdigest()
                                               for name in names}}
        stage = parent / (".revision-" + uuid.uuid4().hex)
        stage.mkdir(mode=0o700)
        try:
            if snapshot.get('content_kind') == 'explanation':
                (stage / 'report.json').write_text(json.dumps(snapshot, ensure_ascii=False, indent=2), encoding='utf-8')
            else:
                write_exports(snapshot, stage)
            for name, content in (attachments or {}).items():
                if not re.fullmatch(r'attachment-[1-9][0-9]*\.pptx',name):
                    raise ValueError('无效PPT资产名')
                (stage/name).write_bytes(content)
            hashes = {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in stage.iterdir() if p.is_file()}
            if destination.exists():
                # A crashed uncommitted revision cannot be silently overwritten.
                raise FileExistsError("汇报版本资产已存在，需要核对未完成写入")
            stage.rename(destination)
            return {"report": snapshot, "assets": hashes}
        finally:
            if stage.exists():
                shutil.rmtree(stage)

    def _append_revision(self, identifier, actor, expected_revision, snapshot, attachments=None):
        """Publish a new bundle; only registered revisions are immutable.

        A process or registry transaction can fail after the atomic filesystem
        rename. Under the same writer lock, an unregistered next revision is a
        disposable prepared bundle, not a version readers have been promised.
        Creation uses its separate reserved-ID/first-snapshot recovery contract.
        """
        expected = revision_number(expected_revision)
        with self.lock(identifier), self.writer(identifier) as writer:
            record = self.record(identifier)
            self.authorize(actor, 'UpdateResource', identifier)
            if expected != record['revision']:
                raise ResourceVersionConflict('汇报已有新版本，请重新读取',
                                              expected_version=expected, current_version=record['revision'])
            reauthorize(snapshot, actor=actor, read=self.read)
            number = expected + 1
            if str(number) in record['revisions']:
                raise ValueError('汇报版本登记不一致，不能覆盖已有版本')
            destination = self.directory(identifier) / str(number)
            if destination.is_symlink():
                raise PermissionError('汇报版本目录不能是符号链接')
            if destination.exists():
                shutil.rmtree(destination)
            stored = self._save_revision(identifier, number, snapshot, attachments)
            record['revisions'][str(number)] = stored
            record.update(revision=number, title=snapshot['title'], updated_at=now())
            writer.put(COLLECTION, identifier, record)
        return record

    def _complete_existing_registration(self, identifier):
        from management_portal.resources.registration import complete_reserved
        with self.writer(identifier) as writer:
            record = writer.get(COLLECTION, identifier)
            complete_reserved(identifier, writer.connection)
            return self.metadata(record)

    def create(self, identifier, payload, actor):
        if 'explanation_target' in payload:
            from .explanation_package import load, validate_for_registration
            from .explanations import ExplanationReports, fields, snapshot as explanation_snapshot
            normalized = fields(payload['explanation_target'])
            if set(payload) - {'explanation_target', 'origin_key'} or payload.get('origin_key', normalized['origin_key']) != normalized['origin_key']:
                raise ValueError('解释包登记仅接受固定explanation_target；来源键由Report生成')
            explanations = ExplanationReports(self)
            with explanations.creation_lock(normalized['explanation_target']), self.lock(identifier):
                existing = self.registry.get(COLLECTION, identifier)
                if existing:
                    _, _, original = self.get(identifier, actor)
                    if original.get('explanation_target') != normalized['explanation_target']:
                        raise ResourceVersionConflict('固定身份已绑定其他解释包')
                    return self._complete_existing_registration(identifier)
                try:
                    explanations.lookup(normalized['explanation_target'], actor)
                except FileNotFoundError:
                    pass
                else:
                    raise FileExistsError('此解释包已有可读汇报；请查询固定解释包引用')
                frozen = self.directory(identifier) / '1/report.json'
                if frozen.exists():
                    snapshot = json.loads(frozen.read_text(encoding='utf-8'))
                    if snapshot.get('explanation_target') != normalized['explanation_target']:
                        raise ResourceVersionConflict('未完成创建的解释包与重试不一致')
                    load(snapshot['explanation_target'], actor)
                else:
                    snapshot = explanation_snapshot(normalized['explanation_target'], actor)
                validate_for_registration(snapshot['explanation_manifest'])
                return self._create_locked(identifier, normalized, actor, snapshot)
        allowed = {"target", "version", "import_job", "origin_key", "quality", "origin_context"}
        if set(payload) - allowed:
            raise ValueError("汇报创建仅接受target/version/import_job")
        # Previously committed resources retain read/idempotent-save semantics.
        # Reserved IDs and uncommitted disk snapshots are not existing reports;
        # they cannot resume the retired source-to-deliverable creation path.
        existing = self.registry.get(COLLECTION, identifier)
        if existing:
            _, _, original = self.get(identifier, actor)
            if 'quality' in payload and quality(payload['quality']) != original.get('quality', 'medium'):
                raise ResourceVersionConflict('固定身份的质量不能通过重试改写')
            return self._complete_existing_registration(identifier)
        authored_package_required()

    def _create_locked(self, identifier, payload, actor, snapshot):
        if payload.get("version") is not None and payload["version"] not in {snapshot["version"], snapshot.get('source_version')}:
            raise ResourceVersionConflict("来源已改变，请重新核对后保存")
        imported = None
        if payload.get("import_job"):
            from management_portal.features.home_report.media_bundles import import_candidate
            imported = import_candidate(payload["import_job"], snapshot, actor, read=self.read)
        elif snapshot.get('content_kind') != 'explanation':
            from management_portal.features.home_report.media_bundles import discover_candidate
            imported = discover_candidate(snapshot,actor,read=self.read)
        with self.writer(identifier, creating=True) as writer:
            existing = self.registry.get(COLLECTION, identifier)
            if existing:
                self.get(identifier, actor)
                from management_portal.resources.registration import complete_reserved
                complete_reserved(identifier, writer.connection)
                return self.metadata(existing)
            if payload.get('origin_key') and writer.get(ORIGINS, self.origin_id(actor, payload['origin_key'])):
                raise FileExistsError('此来源已绑定报告；请读取原固定引用')
            stored = self._save_revision(identifier, 1, snapshot)
            snapshot = stored['report']
            from management_portal import permission_system
            record = {"resource_id": identifier, "resource_type": "report", "title": snapshot["title"],
                      **permission_system.creation_fields(actor), "created_at": now(), "updated_at": now(), "revision": 1,
                      "revisions": {"1": stored}}
            from management_common.instance.locations import stored_location
            record['directories'] = [{'path':stored_location(self.directory(identifier)), 'owner_id':identifier}]
            record['directory'] = {'owner_id':identifier}
            if imported:
                from management_portal.features.home_report.media_bundles import install_import
                try:
                    install_import(self, identifier, 1, imported, version=snapshot['version'])
                except (OSError,ValueError):
                    if payload.get('import_job'):
                        raise
                    # Cache eviction may win the copy race. Text still commits;
                    # no ready media is advertised unless the full import commits.
                    pass
            writer.put(COLLECTION, identifier, record)
            from management_portal.resources.registration import complete_reserved
            complete_reserved(identifier, writer.connection)
            permission_system.sync_resource(self.metadata(record), resource_type='report', connection=writer.connection)
            if payload.get('origin_key'):
                origin = self.origin_id(actor,payload['origin_key'])
                if writer.get(ORIGINS,origin):
                    raise FileExistsError('此来源已绑定报告')
                writer.put(ORIGINS,origin,{'report_id':identifier,'revision':1,'created_by':actor})
            if snapshot.get('content_kind') == 'explanation':
                key = payload['origin_key']
                index = writer.get(EXPLANATIONS, key) or {'bindings': []}
                index['bindings'].append({'report_id': identifier, 'revision': 1})
                writer.put(EXPLANATIONS, key, index)
        return self.metadata(record)

    def _verified_asset(self, identifier, record, number, name):
        expected = record["revisions"][str(number)]["assets"].get(name)
        if not expected:
            raise FileNotFoundError('该版本没有此资产')
        path = self.directory(identifier) / str(number) / name
        if path.is_symlink() or not path.is_file():
            raise FileNotFoundError("汇报资产不存在或摘要不符")
        content = path.read_bytes()
        if hashlib.sha256(content).hexdigest() != expected:
            raise FileNotFoundError("汇报资产不存在或摘要不符")
        return path, content

    def _revision_attachments(self, identifier, record, number, snapshot):
        # get() authorized this revision. Copy exactly the bytes we verify.
        # _append_revision rechecks the sources under the writer lock.
        assets = {}
        for item in snapshot.get('attachments', []):
            name = item['filename']
            assets[name] = self._verified_asset(identifier, record, number, name)[1]
        return assets

    def attach(self, identifier, actor, expected_revision, address):
        """Explicitly import a readable PPT resource into a new report revision."""
        if not isinstance(address,str) or not address or address.startswith('/') or len(address)>2048:
            raise ValueError('请提供正式PPT资源地址')
        record, old_number, snapshot = self.get(identifier,actor)
        self.require_template(snapshot)
        self.authorize(actor,'UpdateResource',identifier)
        from management_portal.resources import get_resource_service
        content, mime, metadata = get_resource_service().read_content(address,actor=actor,max_bytes=32*1024*1024)
        if len(content)>32*1024*1024:
            raise ValueError('PPT超过32MiB限制')
        try:
            with ZipFile(BytesIO(content)) as archive:
                if 'ppt/presentation.xml' not in archive.namelist() or '[Content_Types].xml' not in archive.namelist():
                    raise ValueError('资源不是有效的PPTX')
                if sum(item.file_size for item in archive.infolist())>128*1024*1024:
                    raise ValueError('PPT解压内容过大')
        except BadZipFile as exc:
            raise ValueError('资源不是有效的PPTX') from exc
        from management_portal.features.home_report.report import digest
        sha=hashlib.sha256(content).hexdigest()
        name=f'attachment-{len(snapshot.get("attachments",[]))+1}.pptx'
        assets = self._revision_attachments(identifier, record, old_number, snapshot)
        assets[name]=content
        snapshot.setdefault('source_version',snapshot['version'])
        snapshot.setdefault('attachments',[]).append({'address':address,'filename':name,'sha256':sha,'imported_at':now()})
        snapshot['sources'].append({'id':digest(['ppt',address,sha])[:20],'label':'关联PPT','address':address,
            'read':{'instruction':'ResolveResource','arguments':{'address':address}},'version':sha,
            'version_kind':'content_sha256','snapshot':{'sha256':sha,'bytes':len(content)}})
        snapshot.pop('version',None)
        snapshot['modified_by'] = actor
        snapshot.pop('video_authoring',None)
        snapshot['checked_at']=now()
        snapshot['version']=digest(snapshot)
        record = self._append_revision(identifier, actor, expected_revision, snapshot, assets)
        return self.response(identifier, actor, record['revision'])

    def refresh(self, identifier, actor, expected_revision, *, quality_level=None, content=None):
        record, number, previous = self.get(identifier, actor)
        self.require_template(previous)
        self.authorize(actor, "UpdateResource", identifier)
        level = quality(quality_level if quality_level is not None else previous.get('quality'))
        attachments = None
        authoring_id = content.get('authoring_id') if isinstance(content,dict) else None
        if content is not None:
            attachments = self._revision_attachments(identifier, record, number, previous)
            snapshot = correction(previous, {key:value for key,value in content.items() if key!='authoring_id'})
            snapshot.pop('video_authoring',None)
            snapshot['quality'] = level
            snapshot['format'] = 'markdown' if level == 'low' else 'interactive'
        else:
            snapshot = bind(build_report(previous["target"], actor=actor, read=self.read), level, author=previous.get('author',actor))
            snapshot['authoring'] = copy.deepcopy(previous.get('authoring'))
            snapshot['origin_key'] = previous.get('origin_key')
        snapshot['modified_by'] = actor
        from management_portal.features.home_report.quality import fingerprint
        from management_portal.features.home_report.review import AuthoringService, accept_authoring
        service=AuthoringService() if authoring_id else None
        # Cancellation and the actual fixed revision commit share the task lock.
        with service._lock(authoring_id) if service else nullcontext():
            if service:
                snapshot['video_authoring']=accept_authoring(self,identifier,expected_revision,actor,previous,snapshot,authoring_id,service)
            snapshot['version'] = fingerprint(snapshot)
            record = self._append_revision(identifier, actor, expected_revision, snapshot, attachments)
        return self.metadata(record)

    def delete(self, identifier, actor, expected_revision=None):
        # Deletion needs the report admin, not access to sources already revoked.
        with self.lock(identifier):
            record = self.record(identifier)
            self.authorize(actor, "UnregisterResource", identifier)
            if expected_revision is not None and revision_number(expected_revision) != record["revision"]:
                raise ResourceVersionConflict("汇报已有新版本")
            from management_portal.resources.directory.registrations import unregister_registry
            document, cleanup_ids = unregister_registry(COLLECTION,identifier,actor=actor)
        return {**self.metadata(document),'deleted':True,'registration_status':'unregistered',
                'directory_cleanup':{'status':'pending','cleanup_ids':cleanup_ids}}

    def file(self, identifier, number, name, actor):
        record, number, snapshot = self.get(identifier, actor, number)
        if snapshot.get('content_kind') == 'explanation' and name != 'report.json':
            raise FileNotFoundError('此汇报的页面与媒体由原解释包提供')
        from management_portal.features.home_report.media import FILES
        matched = re.fullmatch(r'(low|medium|high)-(.+)', name)
        if matched and matched[2] in FILES:
            from management_portal.features.home_report.media_bundles import PersistentMedia
            return PersistentMedia(self).file(identifier, number, matched[2], actor, quality=matched[1])
        types = {"report.json": "application/json", "report.html": "text/html; charset=utf-8", "report.md": "text/markdown; charset=utf-8",
                 "slides.pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation"}
        for item in snapshot.get('attachments',[]):
            types[item['filename']]=types['slides.pptx']
        if name in types:
            path, _ = self._verified_asset(identifier, record, number, name)
            return path, types[name]
        if name not in FILES:
            raise FileNotFoundError("汇报资产不存在")
        from management_portal.features.home_report.media_bundles import PersistentMedia
        return PersistentMedia(self).file(identifier, number, name, actor)

    @staticmethod
    def metadata(record):
        return {key: value for key, value in record.items() if key != "revisions"}


def permission_records(*, read_only: bool = False):
    store = get_registry_store()
    documents = store.readonly_snapshot(COLLECTION)[1] if read_only else store.documents(COLLECTION)
    return [ReportStore.metadata(r) for r in documents.values()]


class RegistryProjection:
    resource_type = "report"
    collection = COLLECTION

    def validate(self, resource_id, raw):
        if raw.get("resource_id") != resource_id or not IDENTITY.fullmatch(resource_id):
            raise ValueError("Invalid report registry identity")
        return raw

    def project(self, item, *, adapter):
        from management_portal.resources.resource_index_records import resource_record
        # Discovery exposes identity only. Source-derived titles/body are served
        # by the resolver after its source checks, including after revocation.
        return resource_record(resource_id=item["resource_id"], resource_type="report", title="汇报",
                           summary="持久汇报", adapter=adapter, modified_at=item["updated_at"],
                           attributes={key:item[key] for key in ('created_by','created_for','created_at','updated_at','revision') if key in item}, facets=["report"])


REGISTRY_PROJECTION = RegistryProjection()
