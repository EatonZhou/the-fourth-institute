"""Real PG instruction receipts, Article comments and controlled build processes.

:module: workflow.article
"""
import json
import subprocess
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlsplit

import pytest
from management_portal.features.article import actions, build, build_results, build_profile, comments, dependencies, synctex, toolchain
from management_portal.hatg import routing
from management_portal.hatg.contracts import InstructionContext, ERROR_STATUS
from tests.features.article.test_article_read_instructions import article, http_reader
from tests.support.isolated_owner_test_support import wait_until
from tests.support.permission_test_support import permissions, Fact


def call(name, identifier, *, actor='alice', key=None, **args):
    body={'instruction': name, 'arguments': {'article_id':identifier, **args}}
    if key is not None: body['idempotency_key']=key
    return routing.execute(body, InstructionContext(caller=actor, entry='harness' if actor.startswith('resident_') else 'web'))


def success(result):
    assert result.status == 'committed', result.error
    return result.result


def grant(article):
    identifier, root, permission = article
    permission.grant('alice', identifier, '@full')
    permission.grant('bob', identifier, '@write')
    return identifier, root, permission


def create(identifier, root):
    source=(root/'main.tex').read_text()
    start=source.index('Needle')
    return dict(action='create', path='main.tex', start=start, end=start+6, quote='Needle', text='Please clarify')


def test_comments_owner_http_actor_anchor_author_cas_and_replay(article):
    identifier, root, permission = grant(article)
    payload=create(identifier,root)
    result=call('ApplyArticleCommentAction', identifier,key='create',**payload)
    thread=success(result)['thread']
    again=call('ApplyArticleCommentAction',identifier,key='create',**payload)
    assert again.replayed and again.result==result.result
    assert len(comments.list_threads(identifier))==1
    assert thread['messages'][0]['author']=='alice'
    reader=http_reader(); reader.read_json=lambda _:payload
    http_list=reader.comments(SimpleNamespace(command='GET'),None,None,{'article_id':identifier})
    listed=success(call('ListArticleComments',identifier))
    assert http_list==(200,listed)
    assert listed['actor']=='alice' and listed['can_write'] is True
    bad={**payload,'quote':'changed'}
    assert call('ApplyArticleCommentAction',identifier,key='badanchor',**bad).error['code']=='instruction.invalid_arguments'
    bad={**payload,'path':'../private.tex'}
    assert call('ApplyArticleCommentAction',identifier,**bad).status=='failed'
    forged=call('ApplyArticleCommentAction',identifier,**payload,author='bob')
    assert forged.error['code']=='instruction.invalid_arguments'
    assert success(call('ListArticleComments',identifier,actor='bob'))['threads'][0]['messages'][0]['can_edit'] is False
    message=thread['messages'][0]['id']; tid=thread['id']
    assert call('ApplyArticleCommentAction',identifier,actor='bob',action='edit',thread_id=tid,message_id=message,version=1,text='forged').error['code']=='instruction.forbidden'
    # Two real PG transactions race on the exact same thread CAS.
    with ThreadPoolExecutor(max_workers=2) as pool:
        results=list(pool.map(lambda text:call('ApplyArticleCommentAction',identifier,action='edit',thread_id=tid,message_id=message,version=1,text=text), ['one','two']))
    assert sorted(r.status for r in results)==['committed','failed']
    assert next(r for r in results if r.status=='failed').error['code']=='instruction.version_conflict'
    thread=success(call('ApplyArticleCommentAction',identifier,action='reply',thread_id=tid,text='reply',actor='bob'))['thread']
    assert thread['version']==3 and thread['messages'][-1]['author']=='bob'
    thread=success(call('ApplyArticleCommentAction',identifier,action='resolve',thread_id=tid,version=3))['thread']
    assert thread['resolved']
    conflict=call('ApplyArticleCommentAction',identifier,action='reply',thread_id=tid,text='late')
    assert conflict.error['code']=='instruction.version_conflict'
    reader.read_json=lambda _:dict(action='resolve',thread_id=tid,version=1)
    assert reader.comments(SimpleNamespace(command='POST'),None,None,{'article_id':identifier})[0]==409
    thread=success(call('ApplyArticleCommentAction',identifier,action='reopen',thread_id=tid,version=4))['thread']
    thread=success(call('ApplyArticleCommentAction',identifier,action='delete',thread_id=tid,version=5,message_id=message))['thread']
    assert thread['messages'][0]['deleted'] and len(thread['messages'])==2
    permission.users('viewer', category='intern')
    permission.grant('viewer',identifier,'@read')
    assert success(call('ListArticleComments',identifier,actor='viewer'))['can_write'] is False
    assert call('ApplyArticleCommentAction',identifier,actor='viewer',**payload).error['code']=='instruction.forbidden'
    permission.deny('alice',identifier,'@full')
    assert call('ListArticleComments',identifier).error['code']=='instruction.not_found'
    assert call('ApplyArticleCommentAction',identifier,key='create',**payload).error['code']=='instruction.forbidden'
    assert len(comments.list_threads(identifier))==1


@pytest.fixture
def controlled_build(article,tmp_path,monkeypatch):
    identifier, root, permission=grant(article)
    out=tmp_path/'outputs'; out.mkdir()
    monkeypatch.setattr(build_results,'DEFAULT_BUILD_ROOT',out)
    executable=tmp_path/'fixture-latexmk'
    executable.write_text('''#!/usr/bin/python3
import sys,time
from pathlib import Path
root=Path(__file__).parent
with (root/'calls').open('a') as f: f.write('run\\n')
(root/'started').touch()
while (root/'hold').exists(): time.sleep(.02)
if (root/'fail').exists(): print('fixture compilation failed'); sys.exit(12)
out=Path(next(v.split('=',1)[1] for v in sys.argv if v.startswith('-outdir=')))
(out/'main.pdf').write_bytes(b'%PDF fixture output')
print('Output written')
'''); executable.chmod(0o700)
    monkeypatch.setattr(toolchain,'_latexmk_command',lambda:str(executable))
    monkeypatch.setattr(toolchain,'_tex_which',lambda name:str(executable) if name!='synctex' else None)
    monkeypatch.setattr(toolchain,'latex_environment',lambda:{'version':'fixture','latexmk':str(executable),'profile_id':'fixture','policy':'fixture','available_compilers':['pdflatex']})
    monkeypatch.setattr(build_profile,'inspect_article_build_profile',lambda *a,**kw:{'status':'ready','issues':[],'dependencies':[]})
    return identifier,root,permission,tmp_path,out


def test_compile_open_document_and_chapter_fallback(article, tmp_path, monkeypatch):
    identifier, root, _ = grant(article)
    monkeypatch.setattr(build_results, "DEFAULT_BUILD_ROOT", tmp_path / "pdfs")
    supplement = root / "supplement/main.tex"
    supplement.parent.mkdir()
    supplement.write_text((root / "main.tex").read_text().replace("Needle", "Supplement"))
    for path, entry, text in [
        ("supplement/main.tex", "supplement/main.tex", "Supplement"),
        ("other.tex", "main.tex", "Needle"),
    ]:
        result = success(call("CompileArticle", identifier, active_file=path))["build"]
        assert result["primary_file"] == entry
        pdf = subprocess.check_output(["pdftotext", result["pdf_path"], "-"], text=True)
        assert text in pdf
        _, cached, sync, actual = synctex._article_synctex_artifacts(identifier)
        assert actual == entry and sync.is_file()
        assert cached.read_bytes() == Path(result["pdf_path"]).read_bytes()
    assert success(call("GetArticleBuildSettings", identifier))["settings"]["primary_file"] == "main.tex"
    assert call("CompileArticle", identifier, active_file="../outside.tex").status == "failed"
    supplement.write_text(r"\documentclass{article}\usepackage{portal-missing-test-package}")
    assert call("CompileArticle", identifier, active_file="supplement/main.tex").status == "failed"
    assert synctex._article_synctex_artifacts(identifier)[3] == "main.tex"


def test_build_state_settings_notifications_http_and_permissions(controlled_build,monkeypatch):
    identifier,root,permission,tmp,out=controlled_build
    from management_portal.web import web_resources
    hints=[];monkeypatch.setattr(web_resources,'_notify_resource_index',lambda **kw:hints.append(kw))
    reader=http_reader()
    for name,action,field in [('GetArticleBuild','build','build'),('GetArticleBuildSettings','settings','settings'),('GetArticleBuildPreflight','preflight','preflight')]:
        actual=success(call(name,identifier))[field]
        assert reader.workspace_read(None,urlsplit('/'),None,{'article_id':identifier,'action':action})==(200,actual)
    first=call('UpdateArticleBuildSettings',identifier,key='settings',auto_compile=True,syntax_check=False)
    assert success(first)['settings']['auto_compile']
    again=call('UpdateArticleBuildSettings',identifier,key='settings',auto_compile=True,syntax_check=False)
    assert again.replayed and again.result==first.result and len(hints)==1
    assert call('UpdateArticleBuildSettings',identifier,primary_file='../escape.tex').error['code']=='instruction.invalid_arguments'
    permission.deny('alice',identifier,'@full')
    for name in ('CompileArticle','StopArticleBuild','InstallArticleDependencies','UpdateArticleBuildSettings'):
        assert call(name,identifier).error['code']=='instruction.forbidden'
    assert not (tmp/'calls').exists()


def wait_for_compiler(tmp, running):
    started = tmp / 'started'
    wait_until(lambda: started.is_file() or running.done(), timeout=60)
    if not started.is_file():
        pytest.fail(f'CompileArticle finished before compiler startup: {running.result()}')


def test_compile_real_process_concurrent_receipt_and_full_replay(controlled_build):
    identifier,root,permission,tmp,out=controlled_build
    (tmp/'hold').touch()
    with ThreadPoolExecutor(max_workers=1) as pool:
        running=pool.submit(call,'CompileArticle',identifier,key='once')
        try:
            wait_for_compiler(tmp, running)
            duplicate=call('CompileArticle',identifier,key='once')
            assert duplicate.error['code']=='instruction.in_progress'
            assert success(call('GetArticleBuild',identifier))['build']['status']=='running'
        finally: (tmp/'hold').unlink(missing_ok=True)
        result=running.result(20)
    payload=success(result)
    assert payload['build']['pdf_available'] and payload['build']['pdf_url'].startswith('/api/articles/')
    retry=call('CompileArticle',identifier,key='once')
    assert retry.replayed and retry.result==payload
    assert (tmp/'calls').read_text().splitlines()==['run']
    assert call('CompileArticle',identifier,key='once',from_scratch=True).error['code']=='instruction.idempotency_conflict'


def test_compile_failure_422_replay_keeps_previous_pdf_and_http(controlled_build):
    identifier,root,permission,tmp,out=controlled_build
    pdf=out/(identifier+'.pdf'); pdf.write_bytes(b'%PDF previous')
    (tmp/'fail').touch()
    result=call('CompileArticle',identifier,key='failure')
    assert result.error['code']=='instruction.unprocessable'
    assert ERROR_STATUS[result.error['code']]==422
    assert 'log' in result.error['details']
    again=call('CompileArticle',identifier,key='failure')
    assert again.replayed
    assert again.error['code']==result.error['code']
    assert again.error['message']==result.error['message']
    assert again.error['details']=={'requires_resolution': True}  # Normal receipt minimization does not duplicate build logs.
    assert (tmp/'calls').read_text().splitlines()==['run']
    assert pdf.read_bytes()==b'%PDF previous'
    reader=http_reader(); reader.read_json=lambda _:{}
    old=reader.action(SimpleNamespace(),None,None,{'article_id':identifier,'action':'compile'})
    assert old[0]==422
    assert old[1]['error']==result.error['message']
    assert old[1]['details']==result.error['details']['log']


def test_stop_real_running_build_and_resident_caller(controlled_build):
    identifier,root,permission,tmp,out=controlled_build
    resident='resident_123456789abc'; permission.place(Fact(resident,'resident',{}));permission.grant(resident,identifier,'@use'); permission.grant(resident,identifier,'@write')
    (tmp/'hold').touch()
    with ThreadPoolExecutor(max_workers=1) as pool:
        running=pool.submit(call,'CompileArticle',identifier,key='stopped')
        try:
            wait_for_compiler(tmp, running)
            result=call('StopArticleBuild',identifier,actor=resident,key='stop')
            assert success(result)['build']=={'id':identifier,'running':True,'stop_requested':True}
            retry=call('StopArticleBuild',identifier,actor=resident,key='stop')
            assert retry.replayed and retry.result==result.result
            assert running.result(20).error['code']=='instruction.unprocessable'
        finally:(tmp/'hold').unlink(missing_ok=True)
    assert success(call('GetArticleBuild',identifier))['build']['status']=='stopped'
    assert identifier not in build._RUNNING_ARTICLE_BUILDS


def test_dependency_real_owner_install_once_and_reject_arbitrary_input(controlled_build,monkeypatch):
    identifier,root,permission,tmp,out=controlled_build
    manager=tmp/'tlmgr';manager.write_text('''#!/usr/bin/python3
import sys
from pathlib import Path
r=Path(__file__).parent
if sys.argv[1]=='search': print('fixture:\\n texmf-dist/tex/fixture.sty')
else:
 with (r/'installs').open('a') as f: f.write('install\\n')
 (r/'installed').touch()
''');manager.chmod(0o700)
    monkeypatch.setattr(toolchain,'_tex_which',lambda name:str(manager))
    monkeypatch.setattr(build_profile,'article_build_preflight',lambda _: {'status':'ready','dependencies':[] if (tmp/'installed').exists() else [{'file':'fixture.sty','resolved':''}],'issues':[]})
    result=call('InstallArticleDependencies',identifier,key='install')
    assert success(result)['installation']['installed_packages']==['fixture']
    retry=call('InstallArticleDependencies',identifier,key='install')
    assert retry.replayed and retry.result==result.result
    assert (tmp/'installs').read_text().splitlines()==['install']
    for args in ({'packages':['arbitrary']},{'command':'anything'}):
        assert call('InstallArticleDependencies',identifier,**args).error['code']=='instruction.invalid_arguments'


def test_discovery_schemas_cover_every_added_action():
    from management_portal.features.article.instructions import DECLARATIONS
    names={d.name for d in DECLARATIONS}-{'ListArticles','ListArticleFiles','SearchArticleFiles'}
    ctx=InstructionContext(caller='alice',entry='web')
    result=routing.execute({'instruction':'ListInstructions','arguments':{'group':'application'}},ctx)
    assert names <= {row['instruction'] for row in success(result)['instructions']}
    for name in names:
        result=routing.execute({'instruction':'GetInstructionSchema','arguments':{'instruction':name}},ctx)
        assert success(result)


def test_actual_asgi_422_response_and_failed_receipt_replay(article,monkeypatch):
    import asyncio
    from starlette.requests import Request
    from management_portal.web import asgi
    identifier,root,permission=grant(article)
    calls=[]
    def failed(*args,**kwargs):
        calls.append(args)
        raise RuntimeError('Build failed\n'+'x'*13000)
    monkeypatch.setattr(build,'compile_article_pdf',failed)
    monkeypatch.setattr(asgi,'_instruction_principal',lambda request:('alice','web'))
    monkeypatch.setattr(asgi,'_same_origin',lambda request:True)
    def execute():
        raw=json.dumps({'instruction':'CompileArticle','arguments':{'article_id':identifier},'idempotency_key':'asgi-fail'}).encode()
        async def receive():return {'type':'http.request','body':raw,'more_body':False}
        scope={'type':'http','method':'POST','path':'/api/instructions/execute','query_string':b'',
               'headers':[], 'app':SimpleNamespace(state=SimpleNamespace())}
        return asyncio.run(asgi.instruction_execute(Request(scope,receive)))
    first=execute();retry=execute()
    assert first.status_code==retry.status_code==422
    a,b=json.loads(first.body),json.loads(retry.body)
    assert a['error']['code']==b['error']['code'] and b['replayed']
    assert a['error']['message']==b['error']['message']
    assert b['error']['details']=={'requires_resolution': True}
    assert a['error']['details']['log']=='x'*12000
    assert len(calls)==1
