// Always compare the Reader session's principal with the current authenticated caller.
export function readerOperations(principal, toolClient) {
  const execute = (operation, args, signal, idempotencyKey) => toolClient.execute(
    'builtin:paper', operation, {expected_principal: principal, ...args}, {signal, timeoutMs: 0, idempotencyKey});
  return {
    open: paper_id => execute('OpenPaperReader', {paper_id}),
    read: document => execute('ReadPaperAnnotations', {document}),
    commit: batch => execute('CommitPaperAnnotations', {batch}, undefined, batch.operation_id),
    translate: (request, signal) => execute('RequestPaperReaderTranslation', {request}, signal, request.operation_id),
    translation: (task_id, signal) => execute('GetPaperReaderTranslation', {task_id}, signal),
  };
}
