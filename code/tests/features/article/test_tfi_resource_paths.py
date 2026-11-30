"""
:module: resource.service
"""
import importlib
import json
from pathlib import Path
import pytest

from tests.support.instance_test_support import select_instance

@pytest.fixture
def isolated(tmp_path,monkeypatch):
    home=tmp_path/'home';home.mkdir()
    monkeypatch.setattr(Path,'home',classmethod(lambda cls:home))
    for name in ['HTTP_PROXY','HTTPS_PROXY','ALL_PROXY','NO_PROXY','http_proxy','https_proxy','all_proxy','no_proxy']:
        monkeypatch.delenv(name,raising=False)
    instance=select_instance(monkeypatch,tmp_path/'instance')
    return home,instance

def put(path,data):
    path.parent.mkdir(parents=True,exist_ok=True);path.write_text(data);return path

def stamp(path):return (path.read_bytes(),path.stat().st_mtime_ns)

def test_network_settings_belong_to_the_instance_secrets(isolated):
    from management_common.portal import network as n
    _,instance=isolated
    assert n.config_path()==instance.root/'secrets/network.env'
    assert n.saved_proxy_environment() is None
    saved=put(n.config_path(),'HTTPS_PROXY="http://saved.invalid:8080"\n');before=stamp(saved)
    assert n.saved_proxy_environment()['HTTPS_PROXY']=='http://saved.invalid:8080'
    assert stamp(saved)==before

def test_allowed_networks_follow_the_listening_address_and_site_settings(tmp_path,monkeypatch):
    from management_common.portal import network as n
    root=select_instance(monkeypatch,tmp_path/'local').root
    assert n.allowed_networks()==list(n.LOOPBACK_NETWORKS)
    remote=select_instance(monkeypatch,tmp_path/'remote',bind='0.0.0.0',
                           site={'deployment':{'router':{'allowed_networks':['192.0.2.0/24']}}}).root
    assert n.allowed_networks()==['192.0.2.0/24',*n.LOOPBACK_NETWORKS]
    assert root!=remote

def test_provider_egress_file_precedes_inherited_proxy_and_is_never_written(isolated,monkeypatch):
    from management_common.portal import network as n
    _,instance=isolated
    monkeypatch.setenv('HTTPS_PROXY','http://inherited.invalid:8080')
    assert n.inherited_proxy_environment()['HTTPS_PROXY']=='http://inherited.invalid:8080'
    egress=put(instance.root/'secrets/host/provider-egress.env','HTTPS_PROXY="http://egress.invalid:8080"\n')
    before=stamp(egress)
    assert n.inherited_proxy_environment()['HTTPS_PROXY']=='http://egress.invalid:8080'
    assert stamp(egress)==before

def test_invalid_network_file_is_rejected_without_rewriting_it(isolated):
    from management_common.portal import network as n
    _,instance=isolated
    bad=put(n.config_path(),'not-an-environment-file\n');before=stamp(bad)
    with pytest.raises(ValueError):n.saved_proxy_environment()
    with pytest.raises(ValueError):n.read_settings()
    assert stamp(bad)==before

def test_ssh_defaults_to_user_home_and_article_tools_to_program_dependencies(isolated,monkeypatch):
    home,_=isolated
    from management_portal.resources import resource_identity_backend as rid; from management_portal.resources.git import network as repo; from management_portal.features.article import texlab_backend as texlab
    from management_common.latex import toolchain as latex_toolchain; from management_common import tex_tool_paths
    importlib.reload(rid);importlib.reload(repo)
    assert rid.DEFAULT_SSH_KEY_ROOT==repo._SSH_KEY_ROOT==home/'.ssh'
    monkeypatch.setattr(tex_tool_paths, 'DEPENDENCIES_ROOT', home.parent / 'program/dependencies/article')
    tiny=tex_tool_paths.tinytex_root()/'bin/x86_64-linux';tiny.mkdir(parents=True)
    assert str(tiny) in latex_toolchain._tex_search_path().split(':')
    executable=put(tex_tool_paths.texlab_bin()/'texlab','#!/bin/sh\n');executable.chmod(0o700)
    monkeypatch.setenv('PATH', str(home/'empty-bin'))
    assert texlab._texlab_command()==str(executable)
    executable.chmod(0o600)
    with pytest.raises(RuntimeError):texlab._texlab_command()

def test_ssh_selected_existing_key_preserves_bytes(isolated,monkeypatch):
    from management_portal.resources import resource_identity_backend as rid; from management_portal.resources.git import checkout as checkout, network as repo
    home,_=isolated
    importlib.reload(rid);importlib.reload(repo)
    private=put(home/'.ssh/id_fixture','test-only-not-a-key\n')
    public=put(home/'.ssh/id_fixture.pub','test-only-not-a-public-key\n')
    before=(stamp(private),stamp(public))
    assert repo._repo_ssh_identity({'ssh_key':'id_fixture'})==private
    assert (stamp(private),stamp(public))==before
    with pytest.raises(checkout.RepoWorkspaceConflict):repo._repo_ssh_identity({'ssh_key':'../wrong'})


def test_disabled_instance_proxy_clears_stale_parent_and_saved_values(tmp_path, monkeypatch):
    from management_common.portal import network as portal_network
    from management_portal.execution.resident.shell_environment import resident_process_environment
    from management_common.service_launch_environment import clean_environment

    monkeypatch.delenv(portal_network.PROVIDER_EGRESS_ENV, raising=False)
    instance = select_instance(monkeypatch, tmp_path/'instance', site={'deployment': {'proxy_environment': 'disabled'}})
    for key in portal_network.PROXY_KEYS:
        monkeypatch.setenv(key, 'http://old.invalid')
    put(instance.root/'secrets/network.env', 'HTTPS_PROXY=http://saved.invalid\n')
    put(instance.root/'secrets/host/provider-egress.env', 'https_proxy=http://host.invalid\n')
    assert portal_network.inherited_proxy_environment(instance) == {}
    assert not portal_network.PROXY_KEYS.intersection(clean_environment(instance, component='nats'))
    assert not portal_network.PROXY_KEYS.intersection(resident_process_environment({})[0])
