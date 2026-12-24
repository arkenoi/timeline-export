"""geller_fetch.main() against a fake server. Needs no network, httpx or cryptography."""
import base64, contextlib, io, os, sqlite3, sys, tempfile, types, unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import geller_fetch as g


def element(db, block, seg_ids, blob=b"\x01"):
    """One backup block: GellerElement -> GellerAny -> ExternalDbSync -> ExternalDbSnapshot."""
    first = block * 1024
    snap = g.fld_str(1, "semantic_segment_table") + g.fld_varint(6, db)
    for col in ("segment_id", "semantic_segment"):
        snap += g.fld_str(4, col)
    for s in seg_ids:
        snap += g.fld_bytes(5, g.fld_bytes(1, g.fld_str(3, s)) + g.fld_bytes(1, g.fld_bytes(4, blob)))
    payload = g.fld_str(1, "type.googleapis.com/ExternalDbSync") + g.fld_bytes(2, g.fld_bytes(3, snap))
    return (g.fld_str(2, f"{db};semantic_segment_table;{first};{first + 1023}")
            + g.fld_bytes(3, payload))


def response(elements, next_page=None):
    result = g.fld_varint(1, g.ODLH)
    if next_page: result += g.fld_bytes(4, next_page)
    for e in elements: result += g.fld_bytes(5, e)
    return g.fld_bytes(1, g.fld_bytes(2, result))


class FakeServer:
    """pages: {page token in the request (None = first): response message}"""
    def __init__(self, pages): self.pages, self.asked = pages, []
    def __call__(self, **_): return self          # httpx.Client(...)
    def __enter__(self): return self
    def __exit__(self, *_): return False

    def post(self, url, content, headers):
        item = g.parse(g.one(g.parse(content[5:]), 1))
        token = g.one(item, 3)
        self.asked.append(token)
        return types.SimpleNamespace(status_code=200, http_version="HTTP/2", url=url, headers={},
                                     content=g.grpc_frame(self.pages[token]))


class Pages(unittest.TestCase):
    def fetch(self, pages):
        server, err = FakeServer(pages), io.StringIO()
        with tempfile.TemporaryDirectory() as d:
            db = os.path.join(d, "odlh-storage.db")
            argv = ["geller_fetch.py", "--token", "t", "--key",
                    base64.b64encode(bytes(32)).decode(), "-o", db]
            with mock.patch.dict(sys.modules, httpx=types.SimpleNamespace(Client=server)), \
                    mock.patch.object(sys, "argv", argv), contextlib.redirect_stderr(err):
                g.main()
            with contextlib.closing(sqlite3.connect(db)) as con:
                rows = dict(con.execute("SELECT segment_id, semantic_segment FROM semantic_segment_table"))
        return rows, server.asked, err.getvalue()

    def test_reads_all_pages(self):
        rows, asked, err = self.fetch({
            None: response([element(7, 0, ["a"]), element(7, 2, ["c"])], b"p2"),
            b"p2": response([element(7, 1, ["b"])], b"p3"),
            b"p3": response([element(9, 0, ["d"])])})
        self.assertEqual(set(rows), {"a", "b", "c", "d"})
        self.assertEqual(asked, [None, b"p2", b"p3"])
        self.assertIn("4 segments from 4 snapshot(s), 3 page(s)", err)
        self.assertNotIn("warn", err)

    def test_warns_about_a_missing_block(self):
        rows, _, err = self.fetch({None: response([element(7, 0, ["a"]), element(7, 3, ["d"])])})
        self.assertEqual(set(rows), {"a", "d"})
        self.assertIn("database 7: blocks [1, 2]", err)

    def test_repeated_row_is_counted_once(self):
        rows, _, err = self.fetch({
            None: response([element(7, 0, ["a"], b"\x01")], b"p2"),
            b"p2": response([element(9, 0, ["a"], b"\x02")])})
        self.assertEqual(rows, {"a": b"\x02"})
        self.assertIn("1 segments", err)

    def test_stops_when_a_page_token_repeats(self):
        with self.assertRaises(SystemExit) as e:
            self.fetch({None: response([], b"p2"), b"p2": response([], b"p2")})
        self.assertIn("incomplete", str(e.exception))


if __name__ == "__main__":
    unittest.main()
