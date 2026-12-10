"""Writing post_engagements rows. Kept apart from engagers_research (which imports psycopg2 and the vendor
clients) so a check can import it with only the standard library and a cursor."""
from __future__ import annotations

import json


def insert_engagement(cur, post_uuid: str, lead_uuid: str, etype: str,
                      reaction_type: str | None, comment_text: str | None, raw: dict) -> int:
    """Add an engagement only when it is not already there: one reaction per (post, person); one comment
    per (post, person, text). Never replaces or deletes, so a refetch adds what is new and leaves every
    stored row (an archive engagement kept for placing, an earlier harvest's row) as it was. 090 makes a
    second reaction impossible anyway. Returns rows added."""
    cur.execute("""
        INSERT INTO post_engagements (post_id, lead_id, engagement_type, reaction_type, comment_text, raw_data)
        SELECT %s, %s, %s, %s, %s, %s::jsonb
         WHERE NOT EXISTS (SELECT 1 FROM post_engagements
                            WHERE post_id = %s AND lead_id = %s AND engagement_type = %s
                              AND (%s <> 'comment' OR comment_text IS NOT DISTINCT FROM %s))
    """, (post_uuid, lead_uuid, etype, reaction_type, comment_text, json.dumps(raw),
          post_uuid, lead_uuid, etype, etype, comment_text))
    return cur.rowcount
