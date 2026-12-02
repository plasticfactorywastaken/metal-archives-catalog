// Read-only deployed-site verification. Never prints or saves catalog rows.
import {readFile} from 'node:fs/promises';
import assert from 'node:assert/strict';
import {createHash} from 'node:crypto';
import {upcomingKey, compareUpcomingKeys} from '../site/query.mjs';

const base = new URL('https://plasticfactorywastaken.github.io/metal-archives-catalog/');
const sha = bytes => createHash('sha256').update(bytes).digest('hex');
for (const name of ['index.html', 'app.js', 'worker.js', 'query.mjs', 'partition.mjs', 'ordered-page.mjs', 'upcoming.css']) {
  const response = await fetch(new URL(name, base), {cache:'no-store'});
  assert.equal(response.status, 200, `${name} HTTP status`);
  assert.equal(sha(Buffer.from(await response.arrayBuffer())), sha(await readFile(new URL(`../site/${name}`, import.meta.url))), `${name} deployed source differs`);
}
const manifest = await (await fetch(new URL('data/manifest.json', base), {cache:'no-store'})).json();
const summary = await (await fetch(new URL('data/summary.json', base), {cache:'no-store'})).json();
assert.equal(manifest.upcoming_feed?.source_system, 'Metal-Archives', 'Upcoming source preference differs');
assert.equal(manifest.upcoming_feed?.requested_source, 'metal_archives', 'Upcoming source preference missing');
let handler, result;
const errors = [];
globalThis.self = {
  addEventListener: (name, callback) => { assert.equal(name, 'message'); handler = callback; },
  postMessage: message => {
    if (message.kind === 'error' || message.kind === 'partition-error') errors.push(message.kind);
    if (message.kind === 'result') result = message;
  },
};
await import('../site/worker.js');
const request = {requestId:1, action:'search', manifest, filters:{entity_type:'upcoming', upcoming:'yes'},
  baseURL:new URL('data/', base).href, pageSize:50, page:1, excludedEntityTypes:['song']};
await handler({data:request});
assert.ok(result, 'Worker did not complete');
assert.equal(errors.length, 0, 'Worker reported data errors');
assert.equal(result.failures, 0, 'Partition failed');
assert.ok(result.rows.length <= 50, 'Invalid result page');
if (result.total > 0) assert.ok(result.rows.length > 0, 'Result page missing');
else assert.ok(manifest.upcoming_feed?.status, 'Empty results need explicit source status');
assert.ok(result.rows.every(row => row.entity_type === 'upcoming'), 'Non-upcoming entity in results');
assert.ok(result.rows.every(row => {
  const url = new URL(row.source_url);
  return /^\d+$/.test(row.entity_id) && url.protocol === 'https:' && ['www.metal-archives.com', 'metal-archives.com'].includes(url.hostname) && url.pathname.startsWith('/albums/') && url.pathname.endsWith('/' + row.entity_id);
}), 'A non-Metal-Archives release appeared');
for (let i=1; i<result.rows.length; i++) assert.ok(compareUpcomingKeys(upcomingKey(result.rows[i - 1]), upcomingKey(result.rows[i])) <= 0, 'Dates not sorted');
const first = result;
if (result.total > 50) {
  result = null;
  await handler({data:{...request, requestId:2, page:2, afterKey:first.nextKey}});
  assert.equal(result.total, first.total, 'Page totals differ');
  assert.equal(errors.length, 0, 'Second page failed');
  const identities = new Set(first.rows.map(row => row.entity_id));
  assert.ok(result.rows.every(row => !identities.has(row.entity_id)), 'Pages contain duplicate rows');
  assert.ok(result.rows.every(row => compareUpcomingKeys(upcomingKey(row), first.nextKey) > 0), 'Page cursor did not advance');
}
console.log(JSON.stringify({verified:true, entity_counts:summary.entity_counts,
  upcoming_total:first.total, upcoming_records_scanned:first.scanned,
  first_page_rows:first.rows.length, second_page_rows:first.total > 50 ? result.rows.length : 0,
  first_date:first.rows[0]?.expected_release_date || first.rows[0]?.release_date || null,
  upcoming_feed:summary.upcoming_feed || null}));
