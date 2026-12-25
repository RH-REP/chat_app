"""長い発言のテスト。64 KiB までは 1 件、超えたらテキストファイル、古いバージョンの相手には分けて送る。

  python3 -m unittest discover -s tests
"""

from __future__ import annotations

import http.client
import json
import re
import socket
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

import chat  # noqa: E402
import chat_term  # noqa: E402
import chat_web  # noqa: E402
from test_session import RecordingView, collect, legacy, start_host  # noqa: E402
from test_web import Guest, LocalBase, quote, request, start_page_host  # noqa: E402

LIMIT = 65536
NAME = re.compile(r"長い発言_\d{6}\.txt")


def text_of(size: int) -> str:
    """UTF-8 でちょうど size バイトの、日本語と絵文字の混ざった字。"""
    unit = "議事録です。😀 "  # 1 バイト・3 バイト・4 バイトの字が混ざる
    n = len(unit.encode("utf-8"))
    return unit * (size // n) + "x" * (size % n)


AT_LIMIT, OVER = text_of(LIMIT), text_of(LIMIT + 1)


class KeepingView(RecordingView):
    """発言を、表示用に直す前の字のままためる。"""

    def __init__(self):
        super().__init__()
        self.messages: list = []

    def message(self, mine, name, text, when=None) -> None:
        with self.cond:
            self.messages.append((mine, text))
            self.cond.notify_all()

    def wait_message(self, mine: bool, text: str) -> None:
        if not self.wait_until(lambda: (mine, text) in self.messages):
            raise AssertionError(f"発言が届かない（{len(text)} 文字）: {[len(t) for _, t in self.messages]}\n{self.text()}")


def temps() -> set:
    return set(Path(tempfile.gettempdir()).glob("chat_app_long_*"))


def status_for_size(port: int, path: str, size: int, headers: dict) -> int:
    """本文が size バイトだと名乗ったときの答え（読む前に断るので、本文は送らない）。"""
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    try:
        conn.putrequest("POST", path)
        for k, v in {**headers, "Content-Type": "application/json", "Content-Length": str(size)}.items():
            conn.putheader(k, v)
        conn.endheaders()
        return conn.getresponse().status
    finally:
        conn.close()


class LongBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        # ほかの試験と同時に流しても一時ファイルの残りを数えられるよう、この試験だけの一時フォルダを使う
        (self.base / "t").mkdir()
        p = mock.patch.object(tempfile, "tempdir", str(self.base / "t"))
        p.start()
        self.addCleanup(p.stop)

    def assert_no_temps(self) -> None:
        deadline = time.monotonic() + 3
        while temps() and time.monotonic() < deadline:
            time.sleep(0.02)
        self.assertEqual(temps(), set())

    def received(self, folder: Path) -> str:
        files = list(folder.iterdir())
        self.assertEqual(len(files), 1)
        self.assertRegex(files[0].name, NAME)
        return files[0].read_bytes().decode("utf-8")


class SplitTest(unittest.TestCase):
    def test_boundaries(self):
        self.assertEqual(len(AT_LIMIT.encode("utf-8")), LIMIT)
        self.assertEqual([len(p) for p in chat.split_text("あ" * 4096)], [4096])
        self.assertEqual([len(p) for p in chat.split_text("あ" * 4097)], [4096, 1])
        self.assertEqual([len(p) for p in chat.split_text("😀" * 4097)], [4096, 1])
        self.assertEqual(chat.split_text(""), [""])

    def test_cuts_after_sentence_near_the_end(self):
        for mark in "。！？ \u3000":
            text = "あ" * 4000 + mark + "い" * 500
            self.assertEqual(chat.split_text(text), ["あ" * 4000 + mark, "い" * 500])
        far = "あ" * 100 + "。" + "い" * 5000  # 切れ目が終わりから遠ければ、長さで切る
        self.assertEqual(len(chat.split_text(far)[0]), 4096)

    def test_joined_parts_are_the_original(self):
        for text in (AT_LIMIT, "あ" * 9000, " " * 9000, "。" * 9000, "a b" * 5000, "😀。" * 7000):
            parts = chat.split_text(text)
            self.assertEqual("".join(parts), text)
            self.assertTrue(all(0 < len(p) <= 4096 for p in parts))


class TerminalTest(LongBase):
    def setUp(self):
        super().setUp()
        a, b = socket.socketpair()
        self.pa, self.pb = chat.FramedPeer(a, "B"), chat.FramedPeer(b, "A")
        self.va, self.vb = KeepingView(), KeepingView()
        self.sa = chat.ChatSession(self.pa, self.va)
        self.sb = chat.ChatSession(self.pb, self.vb, save_dir=self.base / "in", auto_accept=True)
        self.sa.start(); self.sb.start()

    def tearDown(self):
        self.sa.quit(); self.sb.quit()
        self.pa.close(); self.pb.close()
        self.sa.wait_sender(5)

    def test_up_to_64kib_is_one_message(self):
        for text in ("あ" * 4096, "あ" * 4097, AT_LIMIT):
            self.assertEqual(self.sa.enter(text), chat.Entered.DONE)
            self.vb.wait_message(False, text)
            self.va.wait_message(True, text)
        self.assertEqual(len(self.vb.messages), 3)
        self.assertFalse((self.base / "in").exists())

    def test_over_64kib_becomes_text_file(self):
        self.assertTrue(self.sa.handle_input(OVER))
        self.assertRegex(self.va.wait_for("長いのでテキストファイルにして送ります: "), NAME)
        self.va.wait_for("送りました")
        self.assertEqual(self.received(self.base / "in"), OVER)
        self.assertEqual(self.vb.messages, [])
        self.assert_no_temps()
        self.assertTrue(self.sa.sent_ok)
        self.sa.handle_input("つづき")
        self.vb.wait_message(False, "つづき")

    def test_declined_leaves_no_temp_file(self):
        self.sb.auto_accept = False
        self.sa.handle_input(OVER)
        self.vb.wait_for("A からファイルが届きました")
        self.assertEqual(len(temps()), 1)
        self.assertEqual(self.sa.enter(OVER), chat.Entered.UNSENT)  # 答え待ちの間は次を送れない
        self.va.wait_for("前のファイルを送っています")
        self.sb.handle_input("n")
        self.va.wait_for("送れません: 断られました")
        self.assert_no_temps()
        self.assertFalse(self.sa.sent_ok)

    def test_disconnect_leaves_no_temp_file(self):
        self.sb.auto_accept = False
        self.sa.handle_input(OVER)
        self.vb.wait_for("A からファイルが届きました")
        self.sb.quit()
        self.pb.close()
        self.assert_no_temps()

    def test_lost_connection_ends_the_terminal(self):
        with mock.patch.object(self.pa, "send", side_effect=BrokenPipeError()):
            self.assertEqual(self.sa.enter("届かない"), chat.Entered.LOST)
            self.assertFalse(self.sa.handle_input("届かない"))
        self.assertEqual(self.va.messages, [])

    def test_line_editor_shows_long_text_at_once(self):
        """2 万文字を貼っても、入力の行の描き直しが止まって見えない（前は字数の 2 乗の手間がかかった）。"""
        editor = chat_term.LineEditor("あ" * 19_000 + "abc")
        t0 = time.monotonic()
        for _ in range(20):
            visible, col = editor.view(20)
        self.assertLess(time.monotonic() - t0, 1)
        self.assertEqual((visible, col), ("あ" * 8 + "abc", 19))


class OldPeerTest(LongBase):
    def setUp(self):
        super().setUp()
        port, box, _ = start_host(legacy)
        self.peer = chat.join(f"127.0.0.1:{port}", "1234", "新しい側")
        box["thread"].join(3)
        self.old = box["peer"]
        self.got: list = []
        self.reader = collect(self.old, self.got)
        self.view = KeepingView()
        self.session = chat.ChatSession(self.peer, self.view)
        self.session.start()

    def tearDown(self):
        self.session.quit()
        self.peer.close()
        self.old.close()

    def finish(self) -> list:
        self.session.quit()
        self.reader.join(5)
        return self.got

    def test_long_text_arrives_in_order_and_line_stays_open(self):
        long = "これは長い発言です。😀 " * 7500  # 9 万文字ちょうど
        self.assertEqual(len(long), 90_000)
        sent = ["あ" * 4096, "い" * 4097, long, "おわり"]
        for text in sent:
            self.assertEqual(self.session.enter(text), chat.Entered.DONE)
        self.assertEqual(self.view.messages, [(True, t) for t in sent])  # 自分の画面には 1 件ずつ
        got = self.finish()
        self.assertEqual("".join(got), "".join(sent))
        self.assertEqual([len(g) for g in got[:3]], [4096, 4096, 1])
        self.assertEqual(got[-1], "おわり")  # 長い発言の後も切れていない
        self.assertTrue(all(len(g) <= 4096 for g in got))

    def test_limit_is_100000_characters(self):
        self.assertEqual(self.session.enter("x" * 100_001), chat.Entered.UNSENT)
        self.view.wait_for("送れません: 長すぎます（100001 文字。上限 100000）")
        self.assertEqual(self.session.enter("x" * 100_000), chat.Entered.DONE)
        self.assertEqual("".join(self.finish()), "x" * 100_000)


class LocalPageTest(LongBase, LocalBase):
    """ブラウザの版。"""

    def setUp(self):
        LongBase.setUp(self)
        LocalBase.setUp(self)

    def tearDown(self):
        LocalBase.tearDown(self)

    def join(self, module=chat):
        port, box, _ = start_host(module)
        status, _, body = self.post("/api/join", {"ip": f"127.0.0.1:{port}", "code": "1234", "name": "ページの人"})
        self.assertEqual(status, 200, body)
        box["thread"].join(3)
        self.addCleanup(box["peer"].close)
        return box["peer"]

    def test_up_to_64kib_is_one_message(self):
        es = self.events()
        got: list = []
        host = self.join()
        t = collect(host, got)
        emoji = "😀" * (LIMIT // 4)  # Python の json は 1 字を 12 バイトに逃がす
        for text in ("あ" * 4097, AT_LIMIT, emoji):
            self.assertEqual(self.post("/api/send", {"text": text})[0], 200)
            es.wait_for(lambda e: e["type"] == "message" and e["mine"] and e["text"] == text)
        self.post("/api/leave")
        t.join(3)
        self.assertEqual(got, ["あ" * 4097, AT_LIMIT, emoji])

    def test_over_64kib_becomes_text_file(self):
        es = self.events()
        view = KeepingView()
        session = chat.ChatSession(self.join(), view, save_dir=self.base / "in", auto_accept=True)
        session.start()
        self.assertEqual(self.post("/api/send", {"text": OVER})[0], 200)
        es.wait_for(lambda e: e["type"] == "notice" and "長いのでテキストファイルにして送ります" in e["text"])
        es.wait_for(lambda e: e["type"] == "notice" and "送りました" in e["text"])
        self.assertEqual(self.received(self.base / "in"), OVER)
        self.assertTrue(self.app._state()["sent_ok"])
        self.assert_no_temps()
        session.quit()

    def test_old_peer_gets_the_longest_text(self):
        got: list = []
        old = self.join(legacy)
        t = collect(old, got)
        text = "😀" * 100_000
        self.assertEqual(self.post("/api/send", {"text": text})[0], 200)
        self.post("/api/leave")
        t.join(5)
        self.assertEqual("".join(got), text)

    def test_unsent_is_told_once(self):
        es = self.events()
        old = self.join(legacy)
        collect(old, [])
        status, _, body = self.post("/api/send", {"text": "x" * 100_001})
        self.assertEqual(status, 400)
        self.assertTrue(json.loads(body)["noticed"])  # ページは知らせを重ねず、字を戻すだけにする
        es.wait_for(lambda e: e["type"] == "notice" and "長すぎます" in e["text"])
        self.assertEqual(self.post("/api/send", {"text": "/nope"})[0], 400)
        self.assertEqual(self.post("/api/send", {"text": "/help"})[0], 200)
        self.assertEqual(sum("送れません" in e.get("text", "") for e in es.events), 1)

    def test_lost_connection_is_not_ok(self):
        es = self.events()
        self.join()
        with mock.patch.object(self.app.peer, "send", side_effect=BrokenPipeError()):
            status, _, body = self.post("/api/send", {"text": "届かない"})
        self.assertEqual((status, json.loads(body)["noticed"]), (409, True))
        es.wait_for(lambda e: e["type"] == "phase" and e["phase"] == "idle")
        self.assertEqual(sum("接続が切れました" in e.get("text", "") for e in es.events), 1)
        status, _, body = self.post("/api/send", {"text": "届かない"})  # もうつながっていない（知らせはページが出す）
        self.assertEqual(status, 409)
        self.assertNotIn("noticed", json.loads(body))

    def test_other_requests_keep_the_small_limit(self):
        headers = self.key_headers(Origin=self.origin)
        self.assertEqual(status_for_size(self.app.port, "/api/join", LIMIT + 1, headers), 415)
        self.assertEqual(status_for_size(self.app.port, "/api/send", chat_web.MAX_SEND_JSON + 1, headers), 415)


class GuestLongTest(LongBase):
    """相手のページ。"""

    def setUp(self):
        super().setUp()
        _, page_port, box, _ = start_page_host()
        self.guest = Guest(page_port)
        self.assertEqual(self.guest.login("1234")[0], 200)
        box["thread"].join(3)
        self.peer = box["peer"]
        self.view = KeepingView()
        self.session = chat.ChatSession(self.peer, self.view, save_dir=self.base / "in", auto_accept=True)
        self.session.start()
        self.es = self.guest.events()

    def tearDown(self):
        self.session.quit()
        self.peer.close()
        self.es.close()

    def test_both_ways_up_to_64kib(self):
        for text in ("あ" * 4097, AT_LIMIT):
            self.assertEqual(self.guest.post("/api/send", {"text": text})[0], 200)
            self.view.wait_message(False, text)
            self.assertEqual(self.session.enter(text), chat.Entered.DONE)
            self.es.wait_for(lambda e: e["type"] == "message" and not e["mine"] and e["text"] == text)

    def test_host_sends_over_64kib_as_file(self):
        self.session.handle_input(OVER)
        ev = self.es.wait_for(lambda e: e["type"] == "file")
        self.assertRegex(ev["name"], NAME)
        body = request(self.guest.port, "GET", f"/api/file/{ev['id']}", headers={"Cookie": self.guest.cookie})[2]
        self.assertEqual(body.decode("utf-8"), OVER)

    def test_state_tells_whether_the_file_was_saved(self):
        """ページは、断られた長い発言を入力の行に戻すために sent_ok を見る。"""
        def state() -> dict:
            return json.loads(request(self.guest.port, "GET", "/api/state", headers={"Cookie": self.guest.cookie})[2])

        def upload() -> None:
            path = "/api/upload?name=" + quote("長い発言_141005.txt")
            self.assertEqual(self.guest.post(path, OVER.encode("utf-8"), ctype="application/octet-stream")[0], 202)
            deadline = time.monotonic() + 5
            while state()["sending"] and time.monotonic() < deadline:
                time.sleep(0.02)

        upload()
        self.assertTrue(state()["sent_ok"])
        self.assertEqual(self.received(self.base / "in"), OVER)
        self.session._offer = None
        self.session.auto_accept = False
        self.view.set_prompt = lambda prompt: prompt and self.session.answer_offer(False)  # 届いたら断る
        upload()
        self.assertFalse(state()["sent_ok"])

    def test_unsent_is_an_error(self):
        self.assertEqual(self.guest.post("/api/send", {"text": OVER})[0], 400)  # ページは先にファイルにする
        self.peer.stopped.set()
        status, _, body = self.guest.post("/api/send", {"text": "届かない"})
        self.assertEqual((status, json.loads(body)["error"]), (400, "チャットは終わりました"))
        self.assertFalse(any(e.get("text") == "届かない" for e in self.es.events))

    def test_login_keeps_the_small_limit(self):
        for path, size in (("/api/login", LIMIT + 1), ("/api/send", chat_web.MAX_SEND_JSON + 1)):
            self.assertEqual(status_for_size(self.guest.port, path, size, self.guest.headers()), 415)


class PageScriptTest(unittest.TestCase):
    def test_numbers_match_chat_py(self):
        """ページの側に書いた境目が、chat.py と同じこと。"""
        local = (ROOT / "web" / "local.js").read_text(encoding="utf-8")
        guest = (ROOT / "web" / "guest.js").read_text(encoding="utf-8")
        for js in (local, guest):
            self.assertIn(f"const MAX_BYTES = {chat.MAX_MESSAGE_BYTES};", js)
        self.assertIn(f"const MAX_SPLIT = {chat.MAX_SPLIT_LENGTH};", local)
        self.assertIn(chat.COMMAND_SHAPE.pattern.replace("/", "\\/", 1).replace("(?:", "("), local)


if __name__ == "__main__":
    unittest.main()
