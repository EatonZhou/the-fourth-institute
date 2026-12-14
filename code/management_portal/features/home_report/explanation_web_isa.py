"""Execute page instructions as the authenticated caller at the existing business owners."""
from .home_explanation_media import Media
from .home_explanation_review import ReviewService


def package(inv):
    return {"address": inv.argument("address"), "sha256": inv.argument("sha256"), "actor": inv.caller}


def tier(inv):
    return {**package(inv), "quality": inv.argument("quality", "medium")}


def get_media(inv):
    return {"media": Media().status(**tier(inv))}


def start_media(inv):
    return {"media": Media().start(**tier(inv))}


def cancel_media(inv):
    return {"media": Media().cancel(**tier(inv))}


def submit_media_review(inv):
    return {"media": Media().retry_review(**tier(inv))}


def get_page_review(inv):
    return {"review": Media().page_review(**package(inv))}


def submit_page_review(inv):
    return {"review": Media().submit_page_review(**package(inv))}


def resume_review(inv):
    return {"review": ReviewService().resume(inv.argument("review_id"), inv.caller)}


def cancel_review(inv):
    return {"review": ReviewService().cancel(inv.argument("review_id"), inv.caller)}


HANDLERS = {
    "GetExplanationMedia": get_media,
    "StartExplanationMedia": start_media,
    "CancelExplanationMedia": cancel_media,
    "SubmitExplanationMediaReview": submit_media_review,
    "GetExplanationPageReview": get_page_review,
    "SubmitExplanationPageReview": submit_page_review,
    "ResumeExplanationReview": resume_review,
    "CancelExplanationReview": cancel_review,
}

# Receipts hold identifiers. A new read checks access to the fixed inputs and
# handoffs again, even when a dependency's ACL changed after the first call.
def replay_media(inv, _references):
    return get_media(inv)


def replay_review(inv, references):
    record = ReviewService().read(references["review"]["id"], inv.caller)
    if inv.name == "SubmitExplanationPageReview" and record:
        # Replaying an address-only submission never binds to newer bytes.
        Media().page_review_subject(inv.argument("address"), record["subject"]["digest"], inv.caller)
    return {"review": record}


REPLAY_VIEWS = {
    "StartExplanationMedia": replay_media,
    "CancelExplanationMedia": replay_media,
    "SubmitExplanationMediaReview": replay_media,
    "SubmitExplanationPageReview": replay_review,
    "ResumeExplanationReview": replay_review,
    "CancelExplanationReview": replay_review,
}
