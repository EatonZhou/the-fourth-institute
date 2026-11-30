"""Shared test fixtures for canonical message trace."""



def message(identity, body):
    return {"message_id": identity, "role": "user", "author_id": "sample_admin",
            "created_at": "2026-10-08T01:00:00Z", "content_parts": [{"type": "text", "text": body}]}
