// Always compare the Reader session's principal with the current authenticated caller.
export function readerOperations(principal, toolClient) {
  const execute = (operation, args, signal) => toolClient.execute(
    'builtin:paper', operation, {expected_principal: principal, ...args}, {signal, timeoutMs: 0});
  return {
    open: paper_id => execute('OpenPaperReader', {paper_id}),
    read: document => execute('ReadPaperAnnotations', {document}),
    commit: batch => execute('CommitPaperAnnotations', {batch}),
    translate: (request, signal) => execute('RequestPaperReaderTranslation', {request}, signal),
    translation: (task_id, signal) => execute('GetPaperReaderTranslation', {task_id}, signal),
  };
}
