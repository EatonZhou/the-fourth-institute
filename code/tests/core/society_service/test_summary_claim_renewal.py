"""Renewals require the current Resident summary claim."""


import pytest


def test_current_holder_can_extend_unexpired_claim(context):
    from tests.support.resident_context_test_support import prepare_due, WRITER

    context.sync_catalog()
    prepare_due(context, limit=1)
    (claim,) = context.claim_summary_jobs(WRITER, limit=1)["jobs"]
    with pytest.raises(PermissionError):
        context.renew_summary_claims("different-resident", [claim["claim_id"]])
    assert context.store.claimed_job(claim["claim_id"], WRITER)["lease_until"].isoformat() == claim["lease_until"]
    (renewed,) = context.renew_summary_claims(WRITER, [claim["claim_id"]])["renewed"]
    assert renewed["lease_until"] >= claim["lease_until"]
    assert (
        context.store.claimed_job(claim["claim_id"], WRITER)["resident_id"]
        == claim["resident_id"]
    )


from tests.support.resident_context_test_support import context as context
