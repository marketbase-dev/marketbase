"""A chat the provider no longer has is skipped; it does not stop the instance.

From 2026-11-26 one exported WhatsApp chat answered 404 on its attendees, the members stage
raised, and the whole instance stopped before its messages stage, every day. Now a 404 on one
chat's attendees or messages skips that chat (left unstamped, so the next run asks again),
the stage goes on, and the skips are returned for the end-of-run report. Any other provider
error still fails as before. No database and no network needed.

Run: python3 tools/test_chat_sync_skips_missing_chat.py
"""
import io
import sys
import urllib.error
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import sync_operator_chats as soc


class _Cur:
    def __init__(self, conn): self.conn, self.rowcount, self._rows = conn, 1, []
    def execute(self, sql, args=None):
        self.conn.statements.append((" ".join(sql.split()), args))
        if sql.lstrip().startswith("SELECT"):
            self._rows = list(self.conn.todo)
    def fetchall(self): return self._rows


class _Conn:
    def __init__(self, todo):
        self.todo, self.statements, self.commits, self.rollbacks = todo, [], 0, 0
    def cursor(self): return _Cur(self)
    def commit(self): self.commits += 1
    def rollback(self): self.rollbacks += 1

    def stamped(self, column):
        return [a[-1] for s, a in self.statements if s.startswith(f"UPDATE operator_chats SET {column}")]


class _Unipile:
    """Pages per chat id; a chat mapped to an exception raises it instead."""
    def __init__(self, by_chat): self.by_chat, self.calls = by_chat, 0
    def pages(self, path, **qs):
        pcid = path.split("/")[4]
        got = self.by_chat[pcid]
        if isinstance(got, Exception):
            raise got
        yield from got


OP = {"id": 7, "store_direct": True, "store_groups": "none", "backfill": "all_history"}
ATTENDEE = {"provider_id": "p1", "name": "A", "specifics": {}}
MESSAGE = {"id": "m1", "timestamp": "2026-12-01T10:00:00Z", "text": "hi"}


def test_members_404_skips_that_chat_and_goes_on():
    conn = _Conn([(1, "gone"), (2, "live")])
    u = _Unipile({"gone": soc.NotFound("/api/v1/chats/gone/attendees: HTTP 404"), "live": [[ATTENDEE]]})
    skips = []
    n = soc.sync_members(conn, u, OP, None, skips)
    assert n["chats"] == 1 and n["skipped (not found)"] == 1, n
    assert skips == [("members", "gone", "/api/v1/chats/gone/attendees: HTTP 404")], skips
    assert conn.stamped("members_synced_at") == [2], "the missing chat must stay unstamped"
    assert not any("left_at = now()" in s and a[0] == 1 for s, a in conn.statements), \
        "nothing was read for the missing chat, so nobody in it may be marked left"


def test_members_other_error_still_fails():
    conn = _Conn([(1, "broken"), (2, "live")])
    u = _Unipile({"broken": RuntimeError("/api/v1/chats/broken/attendees: HTTP 401"), "live": [[ATTENDEE]]})
    try:
        soc.sync_members(conn, u, OP, None, [])
    except soc.NotFound:
        raise AssertionError("a 401 is not a missing chat")
    except RuntimeError:
        return
    raise AssertionError("a non-404 provider error was swallowed")


def test_messages_404_skips_that_chat_and_goes_on():
    conn = _Conn([(1, "gone", False, None), (2, "live", False, None)])
    u = _Unipile({"gone": soc.NotFound("/api/v1/chats/gone/messages: HTTP 404"), "live": [[MESSAGE]]})
    skips = []
    n = soc.sync_messages(conn, u, OP, None, skips)
    assert n["chats"] == 1 and n["skipped (not found)"] == 1 and not n.get("failed"), n
    assert [s[:2] for s in skips] == [("messages", "gone")], skips
    assert conn.stamped("messages_synced_at") == [2]


def _http_error(code):
    return urllib.error.HTTPError("u", code, "x", {}, io.BytesIO(b'{"detail":"Chat not found"}'))


def test_get_raises_not_found_only_on_404():
    u = soc.Unipile({"UNIPILE_API_KEY": "k", "UNIPILE_BASE_URL": "https://example.invalid"})
    with mock.patch.object(soc.urllib.request, "urlopen", side_effect=_http_error(404)), \
         mock.patch.object(soc.time, "sleep"):
        try:
            u.get("/api/v1/chats/x/attendees")
            raise AssertionError("no error raised")
        except soc.NotFound as e:
            assert "HTTP 404" in str(e)
    with mock.patch.object(soc.urllib.request, "urlopen", side_effect=_http_error(403)), \
         mock.patch.object(soc.time, "sleep"):
        try:
            u.get("/api/v1/chats/x/attendees")
            raise AssertionError("no error raised")
        except soc.NotFound:
            raise AssertionError("a 403 must not read as a missing chat")
        except RuntimeError as e:
            assert "HTTP 403" in str(e)


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_"):
            fn(); print("ok", name)
