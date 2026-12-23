import contextlib
import io
import json
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import link_rot as lr


def urls(text):
    return [x.url for x in lr.links(Path("x.md"), text)[0]]


class Reading(unittest.TestCase):
    def test_kinds_of_links(self):
        self.assertEqual(urls('[a](one.md "title") and [b](<two words.md>)'), ["one.md", "two words.md"])
        self.assertEqual(urls("[wiki](https://en.wikipedia.org/wiki/A_(b))"), ["https://en.wikipedia.org/wiki/A_(b)"])
        self.assertEqual(urls("[![badge](b.svg)](ci.md)"), ["ci.md", "b.svg"])
        self.assertEqual(urls('<img src="a.png"> <a class="x" href=\'b.md\'>b</a> <https://x.org>'), ["a.png", "b.md", "https://x.org"])
        self.assertEqual(urls("[ref]: target.md\n[^1]: a footnote"), ["target.md"])

    def test_code_and_comments_are_skipped(self):
        self.assertEqual(urls("```md\n[a](no.md)\n```\n`[b](no.md)` <!-- [c](no.md)\n[d](no.md) -->\n~~~~\n~~~\n[e](no.md)\n~~~~\n[f](yes.md)"), ["yes.md"])

    def test_undefined_references(self):
        _, bad = lr.links(Path("x.md"), "[text][good] [text][Bad] a[1][2] m[i][j]\n\n[good]: x.md")
        self.assertEqual([b.link.url for b in bad], ["[text][Bad]"])

    def test_anchors(self):
        text = "# Hello, World!\n## `npm` run\n## Setup\n## Setup\nTitle here\n===\n## İki çok-güzel_şey\n## A [link](x.md) **bold**\n<a name=\"old\"></a>\n```\n# not me\n```\n## Q & A"
        self.assertEqual(lr.anchors(text) - {"i̇ki-çok-güzel_şey"}, {"hello-world", "npm-run", "setup", "setup-1", "title-here", "a-link-bold", "old", "q--a"})


class Checking(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        (self.root / "docs").mkdir()
        (self.root / "docs/Guide.md").write_text("# Start here\n[up](../README.md#usage) [root](/README.md) [bad](nope.md)", "utf-8")
        (self.root / "a b.png").write_bytes(b"")

    def why(self, text, **kw):
        (self.root / "README.md").write_text("## Usage\n" + text, "utf-8")
        return {b.link.url: b.why for b in lr.check([self.root], self.root, **kw)[1]}

    def test_local(self):
        bad = self.why("[ok](docs/Guide.md#start-here) [dir](docs/) [img](a%20b.png) [self](#usage) [mail](mailto:a@b.c) [no](docs/Guide.md#end) [me](#gone) [e]()")
        self.assertEqual(bad, {"nope.md": "file not found", "docs/Guide.md#end": 'no heading "#end"', "#gone": 'no heading "#gone"'})

    def test_wrong_case(self):
        self.assertIn("docs/guide.md", self.why("[x](docs/guide.md)"))

    def test_suggests_close_headings_from_the_link_target(self):
        (self.root / "docs/Guide.md").write_text("## Installation\n## Installation\n", "utf-8")
        bad = self.why(
            "## Configuration\n"
            "[local](#configuraton) [guide](docs/Guide.md#instalation) "
            "[second](docs/Guide.md#installation-1) [far](docs/Guide.md#zebra) "
            "[wrong file](docs/Guide.md#configuraton) [missing](nope.md#instalation) "
            "[line](docs/Guide.md#L42)"
        )
        self.assertEqual(bad, {
            "#configuraton": 'no heading "#configuraton"; did you mean "#configuration"?',
            "docs/Guide.md#instalation": 'no heading "#instalation"; did you mean "#installation"?',
            "docs/Guide.md#zebra": 'no heading "#zebra"',
            "docs/Guide.md#configuraton": 'no heading "#configuraton"',
            "nope.md#instalation": "file not found",
        })

    def test_web(self):
        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response({"/ok": 200, "/robots": 403}.get(self.path, 404))
                self.end_headers()

            def log_message(self, *args):
                pass

        server = HTTPServer(("127.0.0.1", 0), Handler)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{server.server_port}"
        text = f"[a]({base}/ok#part) [b]({base}/robots) [c]({base}/gone) [d]({base}/skip/1)"
        self.assertEqual(self.why(text, web=True, ignore=("*/skip/*",)), {"nope.md": "file not found", f"{base}/gone": "HTTP 404"})
        self.assertEqual(self.why(text), {"nope.md": "file not found"})

    def test_cli(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = lr.main([str(self.root), "--github"])
        self.assertEqual(code, 1)
        self.assertIn("nope.md  (file not found)", out.getvalue())
        self.assertIn("::error file=", out.getvalue())

    def test_json_clean(self):
        page = self.root / "README.md"
        page.write_text("[guide](docs/Guide.md#start-here)", "utf-8")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = lr.main([str(page), "--json"])
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out.getvalue()), {"checked": 1, "web": False, "broken": []})

    def test_json_with_github_annotations(self):
        page = self.root / "README.md"
        page.write_text("# Start\n[ok](#start) [bad](#café)\n[missing](a%20file.md)", "utf-8")
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = lr.main([str(page), "--json", "--github"])
        self.assertEqual(code, 1)
        self.assertEqual(json.loads(out.getvalue()), {
            "checked": 3,
            "web": False,
            "broken": [
                {"file": page.as_posix(), "line": 2, "url": "#café", "reason": 'no heading "#café"'},
                {"file": page.as_posix(), "line": 3, "url": "a%20file.md", "reason": "file not found"},
            ],
        })
        self.assertIn("::error file=", err.getvalue())
        self.assertIn("Broken link a%2520file.md", err.getvalue())


if __name__ == "__main__":
    unittest.main()
