'use strict';
const {test}=require('node:test');
const assert=require('node:assert/strict');
const {staticPath}=require('../../support/frontend_fixture_paths.cjs');
const {nativeScript}=require('../../support/native_fixture_modules.cjs');
const {JSDOM}=require('jsdom');
const tick=async()=>{for(let i=0;i<5;i++)await new Promise(resolve=>setImmediate(resolve));};
function fixture(t){
  const dom=new JSDOM('<main></main>',{url:'https://avatar.fixture.invalid/',runScripts:'outside-only'});
  const w=dom.window,timers=new Map(),reads=[];let sequence=0;
  t.after(()=>w.close());
  const tag=(parts,...values)=>parts.reduce((out,part,index)=>out+part+(values[index]??''),'');
  w.PortalI18n={t:text=>text,html:tag};
  w.PortalUIPrimitives={escapeHtml:value=>String(value??'')};
  // This regression concerns read/cache/event ordering, not the avatar renderer.
  w.PortalResidentAvatar={markup:avatar=>`<i data-avatar="${avatar.token}"></i>`};
  w.setTimeout=(fn,delay)=>{timers.set(++sequence,{fn,delay});return sequence;};
  w.clearTimeout=id=>timers.delete(id);
  w.PortalInstructionClient = {execute(name, {kind, id, ids}) {
    assert.equal(name, 'GetDisplayAvatar');
    assert.equal(kind, 'principal');
    return new Promise((resolve, reject) => reads.push({id, ids: ids && Array.from(ids), resolve, reject}));
  }};
  w.eval(nativeScript(staticPath('portal_user_avatar.mjs')));
  const add=(id="fixture")=>{const host=w.document.querySelector('main');host.insertAdjacentHTML('beforeend',w.PortalUserAvatar.messageAvatarHtml(id,'Fixture'));return host.lastElementChild;};
  const change=token=>w.dispatchEvent(new w.CustomEvent('portal:user-avatar-changed',{detail:{username:'fixture',avatar:{kind:'color',token}}}));
  return {w,reads,timers,add,change,bind:()=>w.PortalUserAvatar.bind(w.document)};
}
test('new avatar event supersedes a pending older read',async t=>{
  const f=fixture(t),node=f.add();f.bind();f.bind();
  assert.equal(f.reads.length,1,'pending requests are shared');
  assert.equal(f.reads[0].id, 'fixture');
  f.change('new');await tick();
  f.reads[0].resolve({avatar:{kind:'color',token:'old'}});await tick();
  assert.equal(node.querySelector('i')?.dataset.avatar,'new','late read cannot revert an accepted update');
  f.bind();await tick();
  assert.equal(node.querySelector('i')?.dataset.avatar,'new');
  assert.equal(f.reads.length,1,'update event already provides authoritative avatar');
  assert.match(f.w.PortalUserAvatar.messageAvatarHtml('fixture','Fixture'),/data-avatar="new"/);
});
test('stale failure after avatar update does not schedule retry',async t=>{
  const f=fixture(t),node=f.add();f.bind();
  f.change('new');await tick();
  f.reads[0].reject(new Error('old request failed'));await tick();
  assert.equal(node.querySelector('i')?.dataset.avatar,'new');
  assert.equal(f.timers.size,0,'obsolete request failure cannot create retry work');
});
test('live reads still deduplicate and current failure retains recovery',async t=>{
  const f=fixture(t),a=f.add(),b=f.add();f.bind();f.bind();
  assert.equal(f.reads.length,1);
  f.reads[0].reject(new Error('temporary'));await tick();
  assert.equal(f.timers.size,1);
  const timer=[...f.timers.values()][0];f.timers.clear();timer.fn();await tick();
  assert.equal(f.reads.length,2);
  f.reads[1].resolve({avatar:{kind:'color',token:'recovered'}});await tick();
  for(const node of [a,b])assert.equal(node.querySelector('i')?.dataset.avatar,'recovered');
  assert.equal(f.timers.size,0);
});
test('cache eviction alone does not obsolete a connected node pending read',async t=>{
  const f=fixture(t),node=f.add();f.bind();
  const host=f.w.document.querySelector('main');
  for(let i=0;i<201;i++)host.insertAdjacentHTML('beforeend',f.w.PortalUserAvatar.messageAvatarHtml('other_'+i,'Other'));
  f.bind();
  assert.deepEqual(f.reads.map(read => read.ids?.length || 1), [1, 100, 100, 1]);
  f.reads[0].resolve({avatar:{kind:'color',token:'valid'}});await tick();
  assert.equal(node.querySelector('i')?.dataset.avatar,'valid','bounded cache eviction is not a newer update');
});

test('ordered batches share authors and retry only missing slots', async t => {
  const f = fixture(t);
  const [a, b, c, again] = ['a', 'b', 'c', 'a'].map(f.add);
  f.bind();
  f.bind();
  assert.deepEqual(f.reads.map(r => r.ids), [['a', 'b', 'c']]);
  f.reads[0].resolve({items: [{avatar: {token: 'A'}}, null, {avatar: null}]});
  await tick();
  for (const node of [a, again]) assert.equal(node.querySelector('i').dataset.avatar, 'A');
  assert.equal(b.textContent, 'F');
  assert.equal(c.textContent, 'F');
  assert.equal(f.timers.size, 1);
  [...f.timers.values()][0].fn();
  assert.deepEqual(f.reads.slice(1).map(r => r.id), ['b']);
  f.reads[1].resolve({avatar: {token: 'B'}});
  await tick();
  assert.equal(b.querySelector('i').dataset.avatar, 'B');
});

test('identity switch clears displayed and pending portraits including a switch back', async t => {
  const f = fixture(t);
  const switchTo = username => f.w.dispatchEvent(new f.w.CustomEvent('portal:identity-changed', {detail: {identity: {username}}}));
  switchTo('first');
  const a = f.add('a'), b = f.add('b');
  f.bind();
  f.reads[0].resolve({items: [{avatar: {token: 'first A'}}, {avatar: {token: 'first B'}}]});
  await tick();
  assert.equal(a.querySelector('i').dataset.avatar, 'first A');
  switchTo('first');
  assert.equal(f.reads.length, 1);
  switchTo('second');
  assert.equal(a.querySelector('i'), null);
  assert.doesNotMatch(f.w.PortalUserAvatar.messageAvatarHtml('b', 'B'), /first B/);
  switchTo('first');
  f.reads[2].resolve({items: [{avatar: {token: 'current'}}, {avatar: null}]});
  f.reads[1].resolve({items: [{avatar: {token: 'obsolete'}}, {avatar: {token: 'obsolete'}}]});
  await tick();
  assert.equal(a.querySelector('i').dataset.avatar, 'current');
  assert.equal(b.querySelector('i'), null);
});

test('malformed batch cannot shift author portraits and single 404 settles independently', async t => {
  const f = fixture(t);
  const a = f.add('a'), b = f.add('b');
  f.bind();
  f.reads[0].resolve({items: [{avatar: {token: 'wrong'}}]});
  await tick();
  assert.equal(a.querySelector('i'), null);
  assert.equal(b.querySelector('i'), null);
  [...f.timers.values()][0].fn();
  assert.deepEqual(f.reads.slice(1).map(r => r.id), ['a', 'b']);
  f.reads[1].reject(Object.assign(new Error('missing'), {status: 404}));
  f.reads[2].resolve({avatar: {token: 'B'}});
  await tick();
  f.bind();
  assert.equal(f.reads.length, 3);
  assert.equal(b.querySelector('i').dataset.avatar, 'B');
});

test('other chunks render while a failed batch awaits single-principal authorization', async t => {
  const f = fixture(t);
  const nodes = Array.from({length: 102}, (_, i) => f.add('author_' + i));
  f.bind();
  assert.deepEqual(f.reads.map(r => r.ids.length), [100, 2]);
  f.reads[1].resolve({items: [{avatar: {token: '100'}}, {avatar: {token: '101'}}]});
  await tick();
  assert.equal(nodes[101].querySelector('i').dataset.avatar, '101');
  f.reads[0].reject(Object.assign(new Error('batch denied'), {status: 403}));
  await tick();
  for (const node of nodes.slice(1, 100)) node.remove();
  [...f.timers.values()][0].fn();
  assert.equal(f.reads.length, 3);
  assert.equal(f.reads[2].id, 'author_0');
  f.reads[2].reject(Object.assign(new Error('denied'), {status: 403}));
  await tick();
  assert.equal(nodes[0].querySelector('i'), null);
});
