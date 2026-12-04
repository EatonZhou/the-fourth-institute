"""Plan 183, section I.4. Run --apply only with both Web writers stopped."""
import argparse
import json
import os

import psycopg
from psycopg.rows import dict_row

# Fingerprint the reviewed owner, paper, creation instant, workflow locator,
# receipt and all result fields. Worker heartbeats are intentionally volatile.
FINGERPRINT = """
encode(sha256(convert_to(((to_jsonb(j) - ARRAY['updated_at','status','step','progress','error',
   'resident_handoff']) || jsonb_build_object('receipt', j.resident_handoff - '_execution_lease'))::text,
   'UTF8')), 'hex')
"""
REVIEWED = {
    "deep-read-0b4d531b26e6": "96c6e4a06dcdf96c4cc6110da58d5afe1486c5d4b4facf2be46c5002f90b170d",
    "deep-read-25255c4c14ef": "f60d754f62e3904a60fdf276b098e53564cf8d5effc1f5fa413ee5720b280ff3",
    "deep-read-3bd623d848f4": "fa0a13a27cb394de05e4b22b769163bbc8ceba979726ee7f37f3dc5c2fc0c426",
    "deep-read-3c3c40a6edb5": "760034c26dbe71e50534f4bdeba675ab815822305997aacd2c260042fab2d6bb",
    "deep-read-3e9f1a53c2c6": "5af4ade4012214bb7a81dddd4f1f553965d918336f89459ef9a0fb214f75b0cb",
    "deep-read-400e2eb00061": "57d2fcf42c3b2ffc122d23e05ee32554c5685f63d539e3ab9177a08aedb91dda",
    "deep-read-6dbf180c9d8f": "632fd85a3610328040a5c69d91183c1819ca503c21523310281c3ed93992085f",
    "deep-read-7b96f532b568": "2f4b03a1c6bfa6022f800244db72a08a50bc9845b3ab21f149cbd0d5010e724c",
    "deep-read-8446fc6850e7": "03be00dae1fe53aaae0c39cfc735c3512df4544df5a30b3f1df809a260c3df29",
    "deep-read-c23975008033": "ceff6d24cdd77242b9b77051a74f91e0929ea345efa4fe48186f0050832f83f6",
    "deep-read-cde8a36bce81": "527e190a79e1db5d55d2e6f4326b60c5c7bdd017dc5f5503565170c5a05c686b",
    "deep-read-f7140057bd1e": "4bc4349bfe7dd2c40783f65e3c00e91e586f8c0b45a103044846771e820d80c3",
}
REASON = "历史任务提交确认已超期；未找到原提交、触发路径或输入记录，原拒绝原因未留存。可重试。"

EVIDENCE = """
SELECT EXISTS(SELECT FROM society.instruction_executions
              WHERE instruction_id=%(instruction_id)s OR request_key=%(idempotency_key)s)
    OR EXISTS(SELECT FROM society.trigger_paths
              WHERE cause_kind='instruction' AND cause_id=%(instruction_id)s)
    OR EXISTS(SELECT FROM society.conversation_input_states WHERE message_id=%(request_id)s)
    OR EXISTS(SELECT FROM agent.chat_message_positions WHERE business_ref=%(business_ref)s)
    AS found
"""


def migrate(db, apply=False):
    """Caller owns the transaction. An unexpected change blocks the whole batch."""
    db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ" + ("" if apply else " READ ONLY"))
    db.execute("SET LOCAL TIME ZONE 'UTC'")
    rows = db.execute(f"""
        SELECT job_id, status, step, error, progress, resident_handoff, {FINGERPRINT} AS fingerprint,
               COALESCE((resident_handoff #>> '{{_execution_lease,expires_at}}')::numeric,0)
                   > extract(epoch FROM now()) AS leased
        FROM paper.deep_read_jobs j WHERE job_id=ANY(%s) ORDER BY job_id
        """ + (" FOR UPDATE" if apply else ""), (list(REVIEWED),)).fetchall()
    report = {"mode": "apply" if apply else "dry-run", "eligible": [], "already_applied": [],
              "blocked": {}, "active_leases": [], "updated": 0}
    report["other_active"] = [r["job_id"] for r in db.execute("""
        SELECT job_id FROM paper.deep_read_jobs WHERE status IN ('running','queued')
          AND NOT (job_id=ANY(%s)) ORDER BY job_id""", (list(REVIEWED),))]
    for missing in sorted(REVIEWED.keys() - {row["job_id"] for row in rows}):
        report["blocked"][missing] = "missing"
    for row in rows:
        job = row["job_id"]
        if row["leased"]:
            report["active_leases"].append(job)
        if row["fingerprint"] != REVIEWED[job]:
            report["blocked"][job] = "owner, receipt or result changed"
        elif (row["status"], row["step"], row["error"], row["progress"]) == ("error", "error", REASON, 100):
            report["already_applied"].append(job)
        elif (row["status"], row["step"], row["error"], row["progress"]) != ("running", "confirming submission", "", 18):
            report["blocked"][job] = "job advanced"
        elif row["leased"] and apply:
            report["blocked"][job] = "active lease; wait for expiry after stopping writers"
        elif db.execute(EVIDENCE, {**row["resident_handoff"],
                                  "business_ref": "paper-deep-read:" + job}).fetchone()["found"]:
            report["blocked"][job] = "submission evidence exists"
        else:
            report["eligible"].append(job)
    if apply and not report["blocked"] and report["eligible"]:
        report["updated"] = db.execute("""
            UPDATE paper.deep_read_jobs SET status='error', step='error', progress=100,
                updated_at=clock_timestamp(), error=%s WHERE job_id=ANY(%s)""",
            (REASON, report["eligible"])).rowcount
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--apply", action="store_true")
    mode.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    with psycopg.connect(os.environ["PORTAL_DATABASE_URL"], row_factory=dict_row) as db:
        report = migrate(db, args.apply)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 2 if report["blocked"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
