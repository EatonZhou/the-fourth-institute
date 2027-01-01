""":module: resource.identity"""
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import quote
import pytest
from management_portal.resources.address import AddressParser
from management_common.resource.identity import get_resource_type_registry
from management_portal.resources import resource_identity_backend as repo, indexed_content
from management_portal.features.article import sections as article
from management_portal.features.paper import resources as paper


@pytest.fixture(params=['repo','article','paper'])
def domain(request, tmp_path, monkeypatch):
    kind=request.param
    root=tmp_path/'package';root.mkdir();(root/'main.md').write_text('# Main\nText')
    identity=kind+'_0123456789ab'
    if kind=='repo':
        monkeypatch.setattr(repo,'get_repo_record',lambda _: {'id':identity})
        monkeypatch.setattr(repo,'_select_checkout',lambda _: {'path':str(root)})
        resolver=repo.resolve_repo_address
    elif kind=='article':
        monkeypatch.setattr(article.article_registry,'get_article_record',lambda _: {'id':identity,'roots':[{'path':str(root),'primary_file':'main.md'}]})
        monkeypatch.setattr(article.article_registry,'_select_root',lambda roots:roots[0])
        resolver=article.resolve_article_address
    else:
        store=SimpleNamespace(root=root,paper_by_id=lambda _: {'id':identity,'_store_root':str(root)})
        monkeypatch.setattr(paper,'_paper_store_for_root',lambda _:store)
        resolver=paper.resolve_paper_address
    return kind,identity,root,resolver


def test_file_names_decode_once_in_domain_and_registered_callback(domain):
    kind,identity,root,resolver=domain
    name='%2e%2e.txt';(root/name).write_bytes(b'literal percent; not traversal')
    address=identity+'/file/'+quote(name)
    result=resolver(address)
    assert result['relative_path']==name
    assert indexed_content.read_resolved_resource_content(result)[0]==b'literal percent; not traversal'
    from importlib import import_module
    callbacks={}
    readers = {}
    def register(key, callback, **kwargs):
        callbacks[key] = callback
        readers[key] = kwargs.get('read_content')

    def resolve_root(identifier, *, actor):
        assert identifier == identity and actor == 'authenticated-reader'
        return callbacks[kind](identifier, actor=actor)

    sink = SimpleNamespace(register_resolver=register, resolve=resolve_root)
    import_module(f'management_portal.features.{kind}.resource_provider').install_resolver(sink)
    parsed=AddressParser(get_resource_type_registry()).parse(address)
    resolved=callbacks[kind](parsed.value,actor='authenticated-reader')
    assert resolved['relative_path'] == name
    if kind == 'paper':
        assert Path(resolved['resolved_path']) == root/name
    else:
        data, _, _ = readers[kind](resolved, address=parsed.value, actor='authenticated-reader', max_bytes=1024)
        assert data == b'literal percent; not traversal'


@pytest.mark.parametrize('suffix',['../outside','%2e%2e/outside','a//b','a/./b'])
def test_all_file_domains_reject_traversal_and_empty_or_dot_segments(domain,suffix):
    _,identity,_,resolver=domain
    with pytest.raises(ValueError):resolver(identity+'/file/'+suffix)


def test_all_file_domains_reject_symlink_escape_and_keep_missing_files(domain,tmp_path):
    _,identity,root,resolver=domain
    outside=tmp_path/'outside';outside.write_text('protected')
    (root/'link').symlink_to(outside)
    with pytest.raises(ValueError,match='escapes'):resolver(identity+'/file/link')
    result=resolver(identity+'/file/missing')
    assert result['exists'] is False and result['relative_path']=='missing'
