"""Register a fixed explanation reference in the Report lifecycle.

The original package remains the only owner of its page, review and media.
Report owns the identity, immutable reference snapshot and deletion receipt.
"""
from __future__ import annotations

import hashlib
import json
import re
from management_common.file.lock import lock_stream
from contextlib import contextmanager

from management_common.clock import utc_now_offset_auto as now
from .explanation_package import PackageReader, load, target
from .quality import quality
from .report_reader import COLLECTION, ORIGINS, EXPLANATIONS, ReportReader


def _fixed_source(value, actor):
    if isinstance(value, dict) and set(value) == {'address'}:
        if not actor:
            raise PermissionError('解释包登记需要认证主体')
        if not isinstance(value['address'], str) or len(value['address']) > 2048:
            raise ValueError('无效的解释包地址')
        return PackageReader().current_manifest(value['address'], actor)[0]
    return target(value)


def fields(value):
    ref = target(value)
    key = hashlib.sha256(json.dumps(['report-explanation/v1', ref['address'], ref['sha256']],
                                    ensure_ascii=False, separators=(',', ':')).encode()).hexdigest()
    return {'explanation_target': ref, 'origin_key': 'home-message/v1:' + key}


def snapshot(ref, actor):
    from management_portal.features.home_report.report import digest
    ref = target(ref)
    manifest = load(ref, actor)
    result = {'schema': 'tfi.home-report', 'content_kind': 'explanation',
              'explanation_target': ref, 'explanation_manifest': manifest,
              'target': {'kind': 'explanation', **ref},
              'title': manifest.get('title') or '解释', 'goal': manifest.get('summary', ''),
              'quality': quality(manifest.get('quality')), 'format': 'explanation',
              'rows': [], 'relations': [], 'counts': {}, 'warnings': [], 'empty': False,
              'sources': [{'id': digest(ref)[:20], 'label': '固定解释包',
                           'address': ref['address'], 'version': ref['sha256'],
                           'version_kind': 'content_sha256',
                           'read': {'instruction': 'ResolveResource', 'arguments': {'address': ref['address']}}}],
              'checked_at': now()}
    result['version'] = digest({k: v for k, v in result.items() if k != 'checked_at'})
    return result


class ExplanationReports:
    def __init__(self, store):
        self.store = store

    def lookup(self, value, actor):
        return self._lookup(_fixed_source(value, actor), actor, self.store.response)

    def _lookup(self, value, actor, read):
        payload = fields(value)
        origin = self.store.origin_id(actor, payload['origin_key'])
        # Look up the origin bound by this actor’s creation request.
        if self.store.registry.get(ORIGINS, origin):
            binding = self.store.origin_binding(actor, payload['origin_key'])
            return read(binding['report_id'], actor, binding['revision'])
        indexed = self.store.registry.get(EXPLANATIONS, payload['origin_key']) or {}
        for candidate in indexed.get('bindings', []):
            if not self.store.registry.get(COLLECTION, candidate['report_id']):
                continue
            try:
                return read(candidate['report_id'], actor, candidate['revision'])
            except (PermissionError, FileNotFoundError):
                # Neither private identities nor another principal's deletion
                # affect the visible result or permission to create a new one.
                continue
        raise FileNotFoundError('此解释包尚无可读的汇报登记')

    @contextmanager
    def creation_lock(self, value):
        # Held only inside the mutation provider, never by a Web caller across
        # RegisterResource RPC. All formal creators share this package lock.
        key = fields(value)['origin_key'].split(':', 1)[1]
        locks = self.store.root / '.locks'
        locks.mkdir(parents=True, exist_ok=True, mode=0o700)
        with (locks / ('explanation-' + key)).open('a+b') as stream, lock_stream(stream):
            yield

    def bind(self, value, actor, result):
        key = fields(value)['origin_key']
        origin = self.store.origin_id(actor, key)
        identifier = result['report_id']
        # Serialize against deletion and recheck both Report and source ACLs.
        with self.store.lock(identifier):
            result = self.store.response(identifier, actor, result['revision'])
            with self.store.writer(identifier) as writer:
                if writer.get(ORIGINS, origin):
                    return self.store.origin(actor, key)
                writer.put(ORIGINS, origin, {'report_id': identifier,
                           'revision': result['revision'], 'created_by': actor})
        return result

    def register(self, value, actor):
        from management_portal import permission_system
        from management_portal.resources import get_resource_service
        value = _fixed_source(value, actor)
        payload = fields(value)
        operation = 'home-report-explanation:' + self.store.origin_id(actor, payload['origin_key'])

        try:
            existing = self.lookup(value, actor)
        except FileNotFoundError:
            existing = None
        if existing:
            return self.bind(value, actor, existing)
        if not permission_system.allows(actor, 'RegisterResource', {'resource_type': 'report', 'fields': payload}):
            raise PermissionError('无权创建汇报')
        try:
            result = get_resource_service().register('report', payload, actor=actor, operation_id=operation)
        except FileExistsError:
            # A competing formal or HTTP registration committed while this
            # caller was reserving its identity. Formal callers receive the
            # conflict; Web can now reuse the readable canonical reference.
            return self.bind(value, actor, self.lookup(value, actor))
        identifier = result.get('resource_id') or result['resource']['resource_id']
        return self.store.response(identifier, actor, 1)


def registered_responsible(ref, actor):
    """Use the authenticated creator of a currently readable fixed Report."""
    store = ReportReader()
    try:
        record, _, snapshot = ExplanationReports(store)._lookup(ref, actor, store.get)
    except FileNotFoundError:
        return ''
    if snapshot.get('content_kind') != 'explanation' or snapshot.get('explanation_target') != ref:
        raise ValueError('汇报登记与解释创作的固定来源不一致')
    creator = record.get('created_by', '')
    return creator if re.fullmatch(r'resident_[0-9a-f]{12}', creator) else ''
