'use strict';
// The lineage page starts as a browser loads it: every script lineage.html
// names runs in order, the workbench creates each of its module parts, and
// the first render shows the Resident list without a page error.
const { test } = require('node:test');
const assert = require('node:assert/strict');
const { startWorkbenchPage } = require('./lineage_workbench_modules.cjs');


const RECOMMENDER = 'resident_cccccccccccc', MEMBER = 'resident_aaaaaaaaaaaa', LINEAGE = 'lineage_bbbbbbbbbbbb';

test('the lineage page starts with every workbench module part', async t => {
  const page = await startWorkbenchPage({ answers: {
    '/api/me': { username: 'fixture', display_name: 'Fixture' },
  }, instructions: {
    GetResidentSidebar: () => ({
      ready: true,
      residents: [{ resident_id: MEMBER, title: 'Fixture Member', lineage_id: LINEAGE, owner: 'fixture' }],
      lineages: [{ lineage_id: LINEAGE, title: 'Fixture Lineage', owner: 'fixture' }],
      principal_hierarchy: { projects: [], user_residents: [] },
    }),
    // The personal shortcuts read carries the Which Resident recommender.
    GetResidentShortcuts: () => ({
      residents: [],
      recommendation_resident: { resident_id: RECOMMENDER, title: 'Recommender', lineage_id: 'lineage_dddddddddddd' },
      recommendation_status: 'available',
    }),
  } });
  t.after(page.close);
  const which = () => page.document.querySelector(`#agentList .whichResidentWrap [data-resident-card="${RECOMMENDER}"]`);
  await page.until(which);
  assert.match(which().textContent, /Which Resident/, 'the Which Resident part renders the recommender card');
  assert.ok(page.requests.some(request => request.body?.instruction === 'GetResidentSidebar'));
  assert.deepEqual(page.errors, [], 'no script, page or console error');
});
