from management_common.state.stream_sources import keyed
from management_common.state.registry import ObjectKind, StateDeclaration, Stream, StreamSource, Table

STATE = StateDeclaration(
    "paper",
    tables=(
        Table("paper.collector_jobs", "runtime", "clear"),
        Table("paper.curated_venues", "business", "keep"),
        Table("paper.deep_read_jobs", "runtime", "clear"),
        Table("paper.exp_jobs", "runtime", "clear"),
        Table("paper.notes", "business", "keep"),
        Table("paper.reviews", "business", "keep"),
        Table("paper.reader_attachment_heads", "business", "keep", ("signature",)),
        Table("paper.reader_annotation_scopes", "business", "keep"),
        Table("paper.reader_annotations", "business", "keep"),
        Table("paper.reader_translation_tasks", "cache", "clear"),
    ),
    objects=(ObjectKind("paper-collection", "paper.collector_jobs"),),
    streams=(Stream("review-projection", "", "review_id"),
             Stream("review-catalog", "", "paper_id")),
    stream_sources=(keyed("review-projection", "paper.reviews", "review_id"),
                    StreamSource("review-catalog", "paper.reviews", "track_catalog_review")),
    tasks=('paper-translation', 'paper-collection', 'paper-ccf', 'paper-summary', 'paper-assets', 'paper-registration-draft', 'paper-figure', 'paper-deep-read', 'paper-exp', 'paper-review'),
)
