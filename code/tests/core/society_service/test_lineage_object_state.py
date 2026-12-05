"""
:module: resident.fork-handoff
:importance: P1
"""
from __future__ import annotations
from tests.support.lineage_object_state_test_support import LINEAGE_ID, _definition, _store
from tests.support.directory_fixture_support import install_directory_owners
from tests.support.database_test_support import IntegrityError, connect
from concurrent.futures import ThreadPoolExecutor

import pytest

from management_portal.society_service.lineage import state_domains as lineage_state_domains
from management_portal.society_service.lineage.data_runtime import RuntimeCASConflict
from management_portal.society_service.state_store import LineageDataStore










def _position(store: LineageDataStore, object_id: str) -> tuple[float, float]:
    node = next(
        item
        for item in store.lineage_definition(LINEAGE_ID)["nodes"]
        if item["id"] == object_id
    )
    return float(node["x"]), float(node["y"])


def test_layout_updates_for_different_objects_do_not_overwrite_each_other_contracts(tmp_path, subtests, isolated_portal_case):
    """不同对象的布局更新互不覆盖且批量失败整体回滚"""
    with subtests.test(contract='test_layout_updates_for_different_objects_do_not_overwrite_each_other'), isolated_portal_case() as case_path:
        tmp_path = case_path
        store = _store(tmp_path)

        with ThreadPoolExecutor(max_workers=2) as executor:
            futures = [
                executor.submit(
                    store.upsert_layout_positions,
                    LINEAGE_ID,
                    [{"object_id": object_id, "x": x, "y": y}],
                    updated_at=f"2026-09-01T00:00:0{index}Z",
                )
                for index, (object_id, x, y) in enumerate(
                    (("resident_111111111111", 10, 20), ("resident_222222222222", 30, 40)),
                    start=1,
                )
            ]
            [future.result() for future in futures]

        assert _position(store, "resident_111111111111") == (10, 20)
        assert _position(store, "resident_222222222222") == (30, 40)
    with subtests.test(contract='test_layout_update_is_last_write_wins_per_object'), isolated_portal_case() as case_path:
        tmp_path = case_path
        store = _store(tmp_path)

        store.upsert_layout_positions(
            LINEAGE_ID,
            [{"object_id": "resident_111111111111", "x": 10, "y": 20}],
            updated_at="2026-09-01T00:00:01Z",
        )
        store.upsert_layout_positions(
            LINEAGE_ID,
            [{"object_id": "resident_111111111111", "x": 50, "y": 60}],
            updated_at="2026-09-01T00:00:02Z",
        )

        assert _position(store, "resident_111111111111") == (50, 60)
        with connect(store.database) as connection:
            revision = connection.execute(
                "SELECT layout_revision FROM lineages WHERE lineage_id=%s",
                (LINEAGE_ID,),
            ).fetchone()[0]
        assert revision == 2
    with subtests.test(contract='test_layout_batch_rolls_back_as_one_transaction'), isolated_portal_case() as case_path:
        tmp_path = case_path
        store = _store(tmp_path)
        with connect(store.database) as connection:
            connection.execute(
                """
                CREATE FUNCTION reject_node_b_layout_update() RETURNS trigger AS $$
                BEGIN
                    IF NEW.object_id = 'resident_222222222222' THEN
                        RAISE EXCEPTION 'reject resident_222222222222' USING ERRCODE = '23514';
                    END IF;
                    RETURN NEW;
                END;
                $$ LANGUAGE plpgsql
                """
            )
            connection.execute(
                """
                CREATE TRIGGER reject_node_b_layout
                BEFORE UPDATE ON lineage_layout_positions
                FOR EACH ROW EXECUTE FUNCTION reject_node_b_layout_update()
                """
            )

        with pytest.raises(IntegrityError, match="reject resident_222222222222"):
            store.upsert_layout_positions(
                LINEAGE_ID,
                [
                    {"object_id": "resident_111111111111", "x": 10, "y": 20},
                    {"object_id": "resident_222222222222", "x": 30, "y": 40},
                ],
                updated_at="2026-09-01T00:00:01Z",
            )

        assert _position(store, "resident_111111111111") == (1, 2)
        assert _position(store, "resident_222222222222") == (3, 4)
        with connect(store.database) as connection:
            connection.execute(
                "DROP TRIGGER reject_node_b_layout ON lineage_layout_positions"
            )
            connection.execute("DROP FUNCTION reject_node_b_layout_update()")
    with subtests.test(contract='test_deleted_identity_rejects_layout_and_reuse'), isolated_portal_case() as case_path:
        install_directory_owners()
        store = _store(case_path)
        store.remove_residents([{'resident_id': 'resident_111111111111', 'deleted_at': '2026-10-11T00:00:00Z', 'deleted_by': 'sample_admin'}])
        result = store.upsert_layout_positions(LINEAGE_ID, [{'object_id': 'resident_111111111111', 'x': 10, 'y': 20}], updated_at='')
        assert result['applied'] == []
        assert result['missing_object_ids'] == ['resident_111111111111']
        with pytest.raises(ValueError, match='Cannot reuse a deleted graph identity'):
            store.put_lineage_definition(LINEAGE_ID, _definition(nodes=[{'id': 'resident_111111111111'}]), store.lineage_snapshot(LINEAGE_ID)[1])






def test_lineage_timer_lease_has_one_holder_until_it_expires_contracts(monkeypatch):
    from types import SimpleNamespace
    import threading
    import time
    from management_portal.resources import business_tasks_runtime as runtime
    scanner = SimpleNamespace(leader=True, stopping=threading.Event(), lease_expires_at=time.monotonic()+60)
    monkeypatch.setitem(runtime._SCANNERS, "SocietyService", scanner)
    assert runtime.holds_scanner_lease("SocietyService")
    scanner.lease_expires_at = time.monotonic()
    assert not runtime.holds_scanner_lease("SocietyService")


def test_a_timer_lease_taken_in_one_case_is_gone_in_the_next():
    from management_portal.resources.business_tasks_runtime import holds_scanner_lease
    assert not holds_scanner_lease("SocietyService")
