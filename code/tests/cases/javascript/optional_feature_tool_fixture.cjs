'use strict';

// Used in both a browser realm and jsdom. Reject obsolete instruction calls so
// a page cannot pass this fixture by using the pre-migration endpoint.
module.exports = function installFeatureToolFixture(realm) {
  const w = realm || window;
  const notice = new Set(['CreatePost', 'CreateReply', 'DeletePost', 'DeleteReply', 'GetPost',
    'ListPosts', 'SetPostUnread', 'UpdatePost', 'UpdatePostMarks', 'UpdatePostReadVersion']);
  const research = new Set(['GetResearchMap', 'ListResearchMapChanges',
    'ApplyResearchMapChanges', 'UpdateResearchMapLayout']);
  const answer = w.PortalInstructionClient.execute;
  w.PortalInstructionClient.execute = (name, ...args) => {
    if (notice.has(name) || research.has(name)) throw Error('Tool sent to instruction entry: ' + name);
    return answer(name, ...args);
  };
  w.PortalToolClient = {execute(tool, name, ...args) {
    const expected = notice.has(name) ? 'builtin:notice_board' :
      research.has(name) ? 'builtin:research_map' : '';
    if (!expected || tool !== expected) throw Error('Wrong tool entry: ' + tool + '/' + name);
    return answer(name, ...args);
  }};
};
