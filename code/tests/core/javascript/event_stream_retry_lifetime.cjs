const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
function fixture(fetch, broadcast = {}) {
  const timeouts = new Map(), intervals = new Map(), streams = [], events = [];
  const delays = [];
  let seq = 0, now = 100;
  class Stream extends EventTarget {
    static CLOSED = 2;
    constructor(url) {super(); this.url = url; this.readyState = 0; streams.push(this);}
    close() {this.readyState = 2; this.closed = true;}
    error(state) {this.readyState = state; this.onerror();}
    ready() {this.readyState = 1; this.dispatchEvent(new Event('portal-ready'));}
  }
  class DetailEvent extends Event {constructor(type, init) {super(type); this.detail = init.detail; this.data = '{}';}}
  const document = new EventTarget(); document.hidden = false;
  const window = new EventTarget();
  Object.assign(window, {document, fetch, top: window, location: {href: 'http://polling.test/'},
    PortalCompatibility: {identifier: String},
    setTimeout: (fn, delay) => {delays.push(delay); timeouts.set(++seq, fn); return seq;}, clearTimeout: id => timeouts.delete(id),
    setInterval: fn => {intervals.set(++seq, fn); return seq;}, clearInterval: id => intervals.delete(id)});
  window.addEventListener('portal:events-error', e => events.push(e.detail));
  vm.runInNewContext(fs.readFileSync(path.resolve(__dirname, '../../../management_portal/static/portal_events.js'), 'utf8'), {
    window, document, navigator: {}, URL, URLSearchParams, EventSource: Stream, AbortController, ...broadcast,
    CustomEvent: DetailEvent, Date: class extends Date {static now() {return now;}},
  });
  return {streams, events, window, delays, service: window.PortalEvents,
    timeout() {const due = [...timeouts.values()]; timeouts.clear(); return Promise.all(due.map(fn => fn()));},
    stale() {now += 100_000; [...intervals.values()].forEach(fn => fn());}};
}

test('resident bursts publish one interest set, preserve owners and withdraw immediately on hide', async () => {
  const changes = [];
  class Channel extends EventTarget {
    postMessage(message) { if (message.type === 'interests') changes.push(message); }
    close() {}
  }
  const f = fixture(undefined, {BroadcastChannel: Channel, navigator: {locks: {request: () => new Promise(() => {})}}});
  changes.length = 0;
  const release = Array.from({length: 500}, (_, i) => f.service.watchResident('r' + i));
  await Promise.resolve();
  assert.equal(changes.length, 1);
  assert.equal(changes[0].residentIds.length, 500);
  const other = f.service.watchResident('r0');
  release[0]();
  await Promise.resolve();
  assert.equal(changes.length, 1, 'subscription is still owned');
  release.forEach(stop => stop());
  f.service.watchRepo('repo_a');
  await Promise.resolve();
  assert.equal(changes.length, 2);
  assert.deepEqual([...changes[1].residentIds], ['r0']);
  assert.deepEqual([...changes[1].repoIds], ['repo_a']);
  other();
  f.window.document.hidden = true;
  f.window.document.dispatchEvent(new Event('visibilitychange'));
  assert.equal(changes.length, 3);
  assert.equal(changes.at(-1).repoIds.length + changes.at(-1).residentIds.length, 0);
  await Promise.resolve();
  assert.equal(changes.length, 3, 'queued publish cannot restore hidden interests');
  f.stale();
  assert.equal(changes.length, 3, 'a hidden follower does not renew an empty lease');
  f.window.document.hidden = false;
  f.window.document.dispatchEvent(new Event('visibilitychange'));
  assert.deepEqual([...changes.at(-1).repoIds], ['repo_a']);
  f.service.close();
});

test('leader retry keeps its lock, rapid hide/show reacquires it, explicit close persists', async () => {
  let requests = 0;
  class Channel extends EventTarget { postMessage() {} close() {} }
  const f = fixture(undefined, { BroadcastChannel: Channel, navigator: { locks: {
    request(name, options, grant) { requests++; return grant(); },
  } } });
  const visibility = hidden => {
    f.window.document.hidden = hidden;
    f.window.document.dispatchEvent(new Event('visibilitychange'));
  };
  f.streams[0].error(2);
  f.service.retry();
  assert.equal(requests, 1);
  assert.equal(f.streams.length, 2);
  visibility(true);
  assert.equal(f.streams[1].closed, true);
  visibility(false);
  await Promise.resolve();
  assert.equal(requests, 2);
  assert.equal(f.service.isLeader(), true);
  assert.equal(f.streams.length, 3);
  assert.ok(!f.streams[2].closed);
  f.service.close();
  visibility(true); visibility(false);
  assert.equal(requests, 2);
});

test('a late follower opens on the shared state and ignores a stale lock cancellation', async () => {
  let channel;
  const pending = [];
  class Channel extends EventTarget { constructor() { super(); channel = this; } postMessage() {} close() {} }
  const f = fixture(undefined, { BroadcastChannel: Channel, navigator: { locks: {
    request(name, options) { return new Promise((_, reject) => pending.push({reject, signal: options.signal})); },
  } } });
  let opened = 0;
  f.window.addEventListener('portal:events-open', () => opened++);
  for (const hidden of [true, false]) {
    f.window.document.hidden = hidden;
    f.window.document.dispatchEvent(new Event('visibilitychange'));
  }
  pending[0].reject(new DOMException('hidden', 'AbortError'));
  await Promise.resolve();
  f.service.connect();
  assert.equal(pending.length, 2);
  for (const data of [{type: 'state', connected: true}, {type: 'event', name: 'portal:events-open'}]) {
    channel.dispatchEvent(new MessageEvent('message', {data}));
  }
  assert.equal(opened, 1);
  f.service.close();
  assert.equal(pending[1].signal.aborted, true);
});

test('a permanently closed event transport is not reopened by the watchdog or subscription changes', () => {
  const f = fixture(); const stop = f.service.watchResident('resident_one'); f.timeout();
  const first = f.streams.at(-1), initialCount = f.streams.length;
  first.error(2); f.stale();
  const stop2 = f.service.watchResident('resident_one'); f.timeout(); f.stale();
  assert.equal(f.streams.length, initialCount);
  assert.equal(first.closed, true); assert.equal(f.events.at(-1).terminal, true);
  f.service.retry(); assert.equal(f.streams.length, initialCount + 1, 'explicit retry is still available');
  f.streams.at(-1).ready(); assert.equal(f.service.isConnected(), true); stop(); stop2(); f.service.close();
});

test('reconnecting and silent streams retain bounded recovery; explicit close never reopens', () => {
  const f = fixture(); f.streams[0].error(0);
  assert.equal(f.events.at(-1).terminal, false);
  assert.equal(f.streams.length, 1, 'browser reconnects the same transient stream');
  f.stale(); assert.equal(f.streams.length, 2, 'silent reconnecting stream can be replaced');
  f.service.close(); f.stale(); assert.equal(f.streams.length, 2);
});

test('a rejected replacement keeps the previous stream; changed targets can subscribe without retrying the rejected URL', () => {
  const f = fixture(); const first = f.streams[0]; first.ready();
  const stop = f.service.watchResident('resident_one'); f.timeout(); assert.equal(f.streams.length, 2);
  f.streams[1].error(2); f.timeout();
  const same = f.service.watchResident('resident_one'); f.timeout();
  assert.equal(f.streams.length, 2); assert.notEqual(first.closed, true);
  assert.equal(f.streams[1].closed, true); assert.equal(f.events.at(-1).terminal, true);
  const stop2 = f.service.watchResident('resident_two'); f.timeout();
  assert.equal(f.streams.length, 3, 'changed scope gets one fresh subscription attempt');
  assert.notEqual(first.closed, true, 'old stream delivers until the new one is ready');
  f.streams[2].ready(); assert.equal(first.closed, true);
  stop(); same(); stop2(); f.service.close();
});

test('a previously ready stream recovers from a failed native reconnect and requests reconciliation', async () => {
  const requests = [], statuses = [503, 200];
  const f = fixture(async (url, options) => {
    requests.push({ url, options });
    return new Response(null, { status: statuses.shift(), headers: { 'Content-Type': 'text/event-stream; charset=UTF-8' } });
  });
  const ready = [];
  f.window.addEventListener('portal:events-ready', event => ready.push(event.detail));
  f.streams[0].ready();
  f.service.watchResident('resident_one');
  await f.timeout();
  const current = f.streams.at(-1);
  current.ready(); // Subscribed by handover.
  current.error(0); current.error(2);
  await f.timeout();
  assert.equal(f.streams.length, 2);
  await f.timeout();
  assert.equal(requests.length, 2);
  for (const {url, options} of requests) {
    assert.equal(new URL(url, 'http://polling.test/').searchParams.get('resident_ids'), 'resident_one');
    assert.equal(options.method, 'HEAD');
    assert.equal(options.credentials, 'same-origin');
    assert.equal(options.signal.aborted, true);
  }
  assert.equal(f.streams.length, 3);
  f.streams.at(-1).dispatchEvent(Object.assign(new Event('portal-ready'), { data: '{"snapshot_required":true}' }));
  assert.equal(ready.at(-1).snapshot_required, true);
  assert.equal(ready.at(-1).reconnected, true);
  f.service.close();
});

test('a previously ready stream stays closed when the endpoint denies the page identity', async () => {
  let requests = 0;
  const f = fixture(async () => { requests++; return new Response(null, {status: 403}); });
  f.streams[0].ready(); f.streams[0].error(2);
  await f.timeout(); f.stale(); await f.timeout();
  assert.equal(requests, 1);
  assert.equal(f.streams.length, 1);
  assert.equal(f.events.at(-1).terminal, true);
  f.service.close();
});

test('sustained unavailability backs off and page closure cancels the scheduled check', async () => {
  let requests = 0;
  const f = fixture(async () => { requests++; return new Response(null, {status: 503}); });
  f.streams[0].ready(); f.streams[0].error(2);
  const delays = [];
  for (let i = 0; i < 8; i++) {
    delays.push(f.delays.at(-1));
    await f.timeout();
  }
  assert.deepEqual(delays, [1500, 3000, 6000, 12000, 24000, 30000, 30000, 30000]);
  f.service.close(); await f.timeout(); f.stale();
  assert.equal(requests, 8);
  assert.equal(f.streams.length, 1);
});

test('changing subscription while the status read is in flight ignores its late success', async () => {
  let finish, signal;
  const f = fixture((_url, options) => { signal = options.signal; return new Promise(resolve => {finish = resolve;}); });
  f.streams[0].ready(); f.streams[0].error(2);
  const oldRead = f.timeout();
  f.service.watchResident('resident_new');
  await f.timeout();
  assert.equal(signal.aborted, true);
  finish(new Response(null, {headers: {'Content-Type':'text/event-stream'}}));
  await oldRead;
  assert.equal(f.streams.length, 2);
  assert.equal(new URL(f.streams.at(-1).url, 'http://polling.test/').searchParams.get('resident_ids'), 'resident_new');
  f.service.close();
});

test('open repo and resident interests share the stream and release independently', async () => {
  const f = fixture();
  const releaseResident = f.service.watchResident('resident_one');
  const releaseRepo = f.service.watchRepo('repo_two');
  await f.timeout();
  const query = () => new URL(f.streams.at(-1).url, 'http://local').searchParams;
  assert.equal(query().get('resident_ids'), 'resident_one');
  assert.equal(query().get('repo_ids'), 'repo_two');
  f.streams.at(-1).ready();
  releaseRepo(); await f.timeout();
  assert.equal(query().get('resident_ids'), 'resident_one');
  assert.equal(query().has('repo_ids'), false);
  releaseResident(); f.service.close();
});
test('two open views share a repository subscription until the last one closes', () => {
  const f = fixture();
  const first = f.service.watchRepo('repo_example');
  const second = f.service.watchRepo('repo_example');
  f.timeout();
  const current = () => new URL(f.streams.at(-1).url, 'https://fixture.invalid').searchParams.get('repo_ids');
  assert.equal(current(), 'repo_example');
  f.streams.at(-1).ready();
  first();
  f.timeout();
  assert.equal(current(), 'repo_example');
  second();
  f.timeout();
  assert.equal(current(), null);
  f.service.close();
});
