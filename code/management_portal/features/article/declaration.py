from management_common.state.registry import StateDeclaration, Table

STATE = StateDeclaration("article", (
    Table("article.build_settings", "business", "keep", ("status","log","report_json")),
    Table("article.comment_threads", "business", "keep"),
))
