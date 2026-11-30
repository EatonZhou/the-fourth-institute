"""Shared test fixtures for projection application store."""



def definition():
    return {
        "title": "Application", "html": "", "panels": {},
        "manifest": {"schema": "tfi.projection.v2", "sidebar": [
            {"id": "example", "title": "Example", "source": "package:example"},
        ]},
        "application": {"repo_id": "repo_111111111111", "directory": "app", "commit": "a" * 40,
                        "entries": {"example": "example.html"}},
    }
