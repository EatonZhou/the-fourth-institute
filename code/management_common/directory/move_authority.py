"""Live writer and registration transaction checks, without owning a move."""
from contextvars import ContextVar

from ..operation.errors import OperationError
from .paths import cleanup_location, DirectoryComparison
from . import dependency_index


_LOCKED = ContextVar('directory_move_locks', default={})
_COMMITTING = ContextVar('directory_move_registration', default=None)


class MoveWriterUnavailable(OperationError):
    """The previous writer has not ended, or this execution lost authority."""

    code = 'directory.move_writer_unavailable'
    http_status = 409


class MoveAuthority:
    def __init__(self, cleanup):
        self.cleanup = cleanup
        self.database = self.cleanup.database
        self.table = f'"{self.database.schema}".moves'

    def _execution_key(self, operation_id):
        return self.database.dsn, self.database.schema, operation_id

    def _writer(self, operation_id):
        writer = _LOCKED.get().get(self._execution_key(operation_id))
        if writer is None:
            raise MoveWriterUnavailable('Directory move has no owning execution')
        writer.check_session()
        return writer

    def _assert_writer(self, operation_id, connection):
        writer = self._writer(operation_id)
        if writer.location is not None:
            row = connection.execute(f'SELECT purpose FROM {self.cleanup.reservations} '
                'WHERE operation_id=%s AND location=%s', (operation_id, writer.location)).fetchone()
            if row is None or row['purpose'] != writer.purpose():
                raise MoveWriterUnavailable('Directory move writer receipt changed')
        return writer

    def _require_registration_transaction(self, operation, connection):
        writer = self._assert_writer(operation, connection)
        row = connection.execute(f'SELECT phase,xmin::text AS tx,pg_current_xact_id()::text AS current_tx '
                                 f'FROM {self.table} WHERE operation_id=%s', (operation,)).fetchone()
        # Single moves run their owner callback before the phase update.
        # Batch moves publish membership just after it, still in that TX.
        if row and ((row['phase'] == 'files_ready' and _COMMITTING.get() == (writer, row['current_tx']))
                    or (row['phase'] == 'committed' and writer.registration_tx == row['current_tx']
                        and row['tx'] == str(int(row['current_tx']) & 0xffffffff))):
            return
        raise MoveWriterUnavailable('Identity home change requires its directory move transaction')

    def require_identity_transfer(self, connection, identity, source, target):
        """A home change enlists in this exact file move and DB transaction."""
        operations = [op for dsn, schema, op in _LOCKED.get()
                      if (dsn, schema) == (self.database.dsn, self.database.schema)]
        if operations:
            row = connection.execute(f'SELECT operation_id FROM {self.table} WHERE operation_id=ANY(%s) '
                                     'AND owner_id=%s AND source=%s AND target=%s',
                                     (operations, identity, cleanup_location(source), cleanup_location(target))).fetchone()
            if row:
                return self._require_registration_transaction(row['operation_id'], connection)
        raise MoveWriterUnavailable('Identity home change requires its directory move transaction')

    def require_identity_move_writer(self, connection, paths):
        """Only the journal's live writer may re-register an overlapping identity.

        Called under the path lock, in the same transaction as the authority
        change. A committed reservation survives the physical move and restart.
        """
        reservations = {entry['object_id'] for path in paths for entry in dependency_index.overlaps(
            connection, path, comparison=DirectoryComparison(), kinds=['reservation'])}
        if reservations:
            for row in connection.execute(f'SELECT operation_id FROM {self.table} '
                    'WHERE operation_id=ANY(%s)', (sorted(reservations),)).fetchall():
                self._require_registration_transaction(row['operation_id'], connection)
