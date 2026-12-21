"""Article owner reads through the real instruction gate and HTTP handlers.

:module: workflow.article
"""
from types import SimpleNamespace
from urllib.parse import urlsplit

import pytest

from tests.support.article_http_identity_test_support import article_http  # noqa: F401

from management_portal.features.article import registry, registration, build_results, build_store, http
from management_portal.hatg import routing
from management_portal.hatg.contracts import InstructionContext
from management_portal.resources import get_resource_service
from tests.support.permission_test_support import permissions, Fact
from tests.support.registry_support import write_projects


def call(name, actor='alice', **arguments):
    return routing.execute({'instruction': name, 'arguments': arguments}, InstructionContext(caller=actor, entry='web'))


def ok(name, **arguments):
    result = call(name, **arguments)
    assert result.status == 'committed', result.error
    return result.result


@pytest.fixture
def article(tmp_path, permissions):
    root = tmp_path / 'project'
    root.mkdir()
    write_projects({'projects': [{'id': 'ArticleReadTest', 'path': str(root), 'status': 'active'}]})
    manuscripts = root / 'manuscript'
    manuscripts.mkdir()
    (manuscripts / 'main.tex').write_text('\\documentclass{article}\n\\title{Fixture}\n\\begin{document}\nNeedle\n\\end{document}')
    (manuscripts / 'other.tex').write_text('Needle too')
    (manuscripts / 'z.txt').write_text('Needle last')
    record = registration.register_article(manuscripts)
    index = get_resource_service()._index()
    adapter = index.adapter_layer.adapters["resource_registry"]
    index.store.publish_snapshot(adapter.name, *adapter.scan())
    permissions.users('alice', 'bob', category='intern')
    permissions.place(Fact(record['id'], 'article', {'project_ids': []}))
    permissions.grant('alice', record['id'], '@viewer')
    return record['id'], manuscripts, permissions


def http_reader(actor='alice'):
    reader = object.__new__(http.ArticlesHttp)
    reader.session_actor = lambda request: actor
    reader.resource_service = get_resource_service
    reader.require_resource = lambda rid, who: get_resource_service().get(rid, actor=who)
    reader.respond = lambda request, status, body: (status, body)
    reader.exception_response = lambda request, exc: (_ for _ in ()).throw(exc)
    return reader


def test_catalog_matches_http_pdf_and_hidden_records(article, tmp_path, monkeypatch):
    identifier, _, permissions = article
    pdf_root = tmp_path / 'pdfs'
    pdf_root.mkdir()
    monkeypatch.setattr(build_results, 'DEFAULT_BUILD_ROOT', pdf_root)
    reader = http_reader()
    result = ok('ListArticles')
    assert result == reader.list_articles(None, None, 'ignored')[1]
    item = next(row for row in result['articles'] if row['id'] == identifier)
    assert item['compiled_pdf'] == {'available': False}
    pdf = pdf_root / (identifier + '.pdf')
    pdf.write_bytes(b'%PDF-1.4 fixture')
    result = ok('ListArticles')
    assert result == reader.list_articles(None, None, 'ignored')[1]
    item = next(row for row in result['articles'] if row['id'] == identifier)
    assert item['compiled_pdf']['size'] == pdf.stat().st_size
    assert item['compiled_pdf']['modified_at']
    assert item['compiled_pdf']['url'] == f'/api/articles/{identifier}/pdf'
    permissions.deny('alice', identifier)
    assert identifier not in {row['id'] for row in ok('ListArticles')['articles']}


def test_versioned_pdf_range_reads_original_open_file(article, tmp_path, monkeypatch):
    from io import BytesIO
    from unittest.mock import Mock

    article_id, _, _ = article
    monkeypatch.setattr(build_results, 'DEFAULT_BUILD_ROOT', tmp_path)
    path = tmp_path / (article_id + '.pdf')
    path.write_bytes(b'first document')
    version = build_results.pdf_version(path.stat())
    replacement = tmp_path / 'replacement.pdf'
    replacement.write_bytes(b'other document')
    handler = Mock(command='GET', headers={'Range': 'bytes=0-4'}, path='/pdf', wfile=BytesIO())
    handler.end_headers.side_effect = lambda: replacement.replace(path)
    reader = http_reader()
    query = urlsplit('/pdf?artifact_version=' + version)
    reader.pdf_read(handler, query, '', {'article_id': article_id})
    handler.send_response.assert_called_once_with(206)
    assert handler.wfile.getvalue() == b'first'
    assert reader.pdf_read(handler, query, '', {'article_id': article_id})[0] == 409


def test_compiled_translation_cache_rechecks_article_pdf_and_access(article, tmp_path, monkeypatch):
    from management_portal.features.paper.reader_annotations import Conflict
    from management_portal.features.paper.translation_service import ReaderTranslationService, authorize_translation_document
    from tests.support.paper_translation_service_test_support import FakeGoogle, fake_engines, request

    article_id, _, permissions = article
    monkeypatch.setattr(build_results, 'DEFAULT_BUILD_ROOT', tmp_path)
    pdf = tmp_path / (article_id + '.pdf')
    pdf.write_bytes(b'first PDF')
    version = build_results.load_article_build_report(article_id)['pdf_version']
    google = FakeGoogle()
    service = ReaderTranslationService(authenticate=lambda user: user, authorize_document=authorize_translation_document,
                                       execution=None, engines=fake_engines(google))
    selection = request('google')
    selection['document'] = {'article_id': article_id, 'pdf_version': version}
    def translate(op):
        return service.request('alice', operation_id=op, request=selection)
    first = translate('first')
    assert first['status'] == 'succeeded' and translate('repeat')['cache'] == 'hit'
    assert google.calls == 1
    replacement = tmp_path / 'new.pdf'
    replacement.write_bytes(b'other PDF')
    replacement.replace(pdf)
    with pytest.raises(Conflict):
        service.get('alice', first['task_id'])
    with pytest.raises(Conflict):
        translate('old-selection')
    with pytest.raises(Conflict):
        service.cancel('alice', first['task_id'])
    assert http_reader().pdf_read(None, urlsplit('/?artifact_version=' + version), '', {'article_id': article_id})[0] == 409
    selection['document']['pdf_version'] = build_results.pdf_version(pdf.stat())
    second = translate('new-build')
    assert second['task_id'] != first['task_id'] and google.calls == 2
    permissions.deny('alice', article_id)
    with pytest.raises((KeyError, PermissionError)):
        service.get('alice', second['task_id'])
    with pytest.raises((KeyError, PermissionError)):
        translate('revoked')


def test_compiled_pdf_check_requires_current_access_before_inspecting_build(article, tmp_path, monkeypatch):
    from management_common.feature_contributions import contribution

    article_id, _, permissions = article
    permissions.deny('bob', article_id)
    monkeypatch.setattr(build_results, 'DEFAULT_BUILD_ROOT', tmp_path)
    matches = contribution('resource.article_pdf_version_matches')
    selection = dict(article_id=article_id, expected_version='old')
    with pytest.raises(PermissionError):
        matches(actor='', **selection)
    with pytest.raises((KeyError, PermissionError)):
        matches(actor='bob', **selection)
    with pytest.raises(FileNotFoundError):
        matches(actor='alice', **selection)
    (tmp_path / (article_id + '.pdf')).write_bytes(b'new PDF')
    assert matches(actor='alice', **selection) is False


def test_search_only_reports_truncation_if_another_line_matches(article):
    identifier, root, _ = article
    source = root / 'other.tex'
    source.write_text('hit\n' * 200 + 'unrelated\n')
    page = ok('SearchArticleFiles', article_id=identifier, query='hit')
    assert len(page['results']) == 200
    assert not page['truncated']
    source.write_text('hit\n' * 201)
    overflow = ok('SearchArticleFiles', article_id=identifier, query='hit')
    assert overflow['results'] == page['results']
    assert overflow['truncated']


def test_search_columns_point_to_original_editor_text(article):
    identifier, root, _ = article
    (root / 'other.tex').write_text('Straße match\n📝 match\nSTRASSE MATCH\n')
    page = ok('SearchArticleFiles', article_id=identifier, query='match')
    assert [(row['line'], row['column']) for row in page['results']] == [(1, 8), (2, 4), (3, 9)]
    page = ok('SearchArticleFiles', article_id=identifier, query='strasse')
    assert [row['line'] for row in page['results']] == [1, 3]


def test_tree_search_paging_primary_file_and_revocation(article):
    identifier, root, permissions = article
    build_store.save_settings(identifier, {'compiler': 'pdflatex', 'primary_file': 'other.tex',
        'use_project_latexmkrc': False, 'shell_escape': False, 'auto_compile': False,
        'compile_mode': 'normal', 'syntax_check': True, 'error_handling': 'continue', 'updated_at': None})
    reader = http_reader()
    first = ok('ListArticleFiles', article_id=identifier, limit=1)
    old = reader.workspace_read(None, urlsplit('/?limit=1'), 'ignored', {'article_id': identifier, 'action': 'files'})
    assert old == (200, first)
    assert first['primary_file'] == 'other.tex'
    assert first['record_primary_file'] == 'main.tex'
    paths = [entry['path'] for entry in first['entries']]
    cursor = first['next_cursor']
    while cursor:
        page = ok('ListArticleFiles', article_id=identifier, cursor=cursor, limit=1)
        paths.extend(row['path'] for row in page['entries'])
        cursor = page['next_cursor']
    assert len(paths) == len(set(paths))
    assert {'main.tex', 'other.tex', 'z.txt'} <= set(paths)
    search = ok('SearchArticleFiles', article_id=identifier, query='Needle')
    assert reader.workspace_read(None, urlsplit('/?q=Needle'), '', {'article_id': identifier, 'action': 'search'}) == (200, search)
    assert {row['path'] for row in search['results']} == {'main.tex', 'other.tex', 'z.txt'}
    assert ok('SearchArticleFiles', article_id=identifier, query='')['results'] == []
    permissions.deny('alice', identifier)
    for name, args in [('ListArticleFiles', {'cursor': first['next_cursor']}), ('SearchArticleFiles', {'query': 'Needle'})]:
        result = call(name, article_id=identifier, **args)
        # PAR deliberately masks denied reads as absent resources.
        assert result.error['code'] == 'instruction.not_found'


@pytest.mark.parametrize('name,args', [
    ('ListArticles', {'actor':'forged'}),
    ('ListArticleFiles', {'article_id':'article_0123456789ab', 'limit':0}),
    ('ListArticleFiles', {'article_id':'article_0123456789ab', 'limit':True}),
    ('SearchArticleFiles', {'article_id':'article_0123456789ab', 'query':'a'*201}),
])
def test_invalid_arguments_before_owner(name, args):
    result = routing.execute({'instruction': name, 'arguments': args}, InstructionContext(caller='alice', entry='cli'))
    assert result.error['code'] == 'instruction.invalid_arguments'


def test_discovery_and_schema():
    listing = ok('ListInstructions', group='application')
    assert {'ListArticles', 'ListArticleFiles', 'SearchArticleFiles'} <= {row['instruction'] for row in listing['instructions']}
    for name in ('ListArticles', 'ListArticleFiles', 'SearchArticleFiles'):
        schema = ok('GetInstructionSchema', instruction=name)
        assert schema


def test_http_entry_and_resident_caller_keep_read_boundary(article, article_http):
    import json
    import urllib.error
    import urllib.request
    identifier, root, permissions = article
    resident = 'resident_123456789abc'
    permissions.place(Fact(resident, 'resident', {}))
    permissions.grant(resident, identifier, '@viewer')
    context = InstructionContext(caller=resident, entry='harness')
    result = routing.execute({'instruction':'ListArticleFiles', 'arguments':{'article_id':identifier}}, context)
    assert result.status == 'committed', result.error
    path = f'/api/articles/{identifier}/files'
    with urllib.request.urlopen(article_http(path, actor='alice'), timeout=10) as response:
        assert response.status == 200
        assert json.load(response) == result.result
    search = article_http(f'/api/articles/{identifier}/search?q=Needle', actor='alice')
    with urllib.request.urlopen(search, timeout=10) as response:
        assert json.load(response) == ok('SearchArticleFiles', article_id=identifier, query='Needle')
    permissions.deny('bob', identifier)
    with pytest.raises(urllib.error.HTTPError) as error:
        urllib.request.urlopen(article_http(path, actor='bob'), timeout=10)
    with error.value:
        assert error.value.code == 404
    permissions.deny(resident, identifier)
    result = routing.execute({'instruction':'ListArticleFiles', 'arguments':{'article_id':identifier}}, context)
    assert result.error['code'] == 'instruction.not_found'


def test_cursor_errors_and_owner_missing(article):
    identifier, root, permissions = article
    result = call('ListArticleFiles', article_id=identifier, cursor='broken')
    assert result.error['code'] == 'instruction.invalid_arguments'
    # Missing Article identities remain absent, not an empty search success.
    missing = 'article_000000000000'
    result = call('SearchArticleFiles', article_id=missing, query='Needle')
    assert result.error['code'] == 'instruction.not_found'


def test_catalog_follows_visible_pages_before_inspecting_pdf_metadata(monkeypatch):
    from management_portal.features.article import read_views

    visible = ["article_aaaaaaaaaaaa", "article_bbbbbbbbbbbb"]
    seen = []

    def query(*, resource_types, actor, limit, offset):
        assert resource_types == ["article"] and actor == "viewer"
        return {"total": 2, "resources": [{"resource_id": visible[offset]}]}

    def pdf(identifier):
        seen.append(identifier)
        raise FileNotFoundError

    monkeypatch.setattr(registry, "load_article_records",
                        lambda: [{"id": key} for key in [*visible, "article_cccccccccccc"]])
    monkeypatch.setattr(build_results, "compiled_article_pdf", pdf)
    result = read_views.list_articles("viewer", resource_service=SimpleNamespace(query=query))
    assert seen == [item["id"] for item in result["articles"]] == visible
