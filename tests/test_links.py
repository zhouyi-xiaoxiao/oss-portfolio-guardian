import http.server
import socket
import ssl
import threading
import unittest
from unittest import mock

import tests  # noqa: F401
from oss_portfolio_guardian import links
from oss_portfolio_guardian.links import CONTROL_URL, Hop, LinkChecker, extract_links, fetch_once, is_public_url, split_links


class ExtractTests(unittest.TestCase):
    def test_markdown_html_and_bare_links(self):
        text = "\n".join([
            "[a](https://a.dev/x_(y)) ![b](img/b.png 'title') [c][ref] <https://c.dev>",
            "[ref]: https://ref.dev/page", "[^1]: note", '<a href="docs/d.md"><img src="https://img.dev/e.svg?a=1&amp;b=2"></a>',
            "See https://bare.dev/p, or (https://paren.dev/q). [`code`](code.md)", "[a](https://a.dev/x_(y))"])
        self.assertEqual(extract_links(text), [
            "https://a.dev/x_(y)", "img/b.png", "https://c.dev", "https://ref.dev/page", "docs/d.md",
            "https://img.dev/e.svg?a=1&b=2", "https://bare.dev/p", "https://paren.dev/q", "code.md"])

    def test_code_and_comments_are_ignored(self):
        text = "```bash\ncurl https://no.dev\n```\n`https://no2.dev` <!-- https://no3.dev -->\n~~~\n[x](y.md)\n~~~\nhttps://yes.dev"
        self.assertEqual(extract_links(text), ["https://yes.dev"])

    def test_split(self):
        web, paths, skipped = split_links(
            ["#top", "mailto:a", "guide.md#x", "/LICENSE", "../../issues", "a%20b.md", "http://localhost:80/", "https://x.dev/", "https://x.dev/{id}"],
            "example-user/demo-tool", "main", "README.md")
        self.assertEqual(web, [("../../issues", "https://github.com/example-user/demo-tool/issues"), ("https://x.dev/", "https://x.dev/")])
        self.assertEqual(paths, [("guide.md#x", "guide.md"), ("/LICENSE", "LICENSE"), ("a%20b.md", "a b.md")])
        self.assertEqual(skipped, ["http://localhost:80/", "https://x.dev/{id}"])

    def test_private_and_reserved_addresses(self):
        for url in ("http://localhost/", "http://127.0.0.1/", "http://2130706433/", "http://0x7f.1/", "http://10.1.2.3/", "http://192.168.1.1/",
                    "http://169.254.169.254/latest", "http://[::1]/", "http://[::ffff:10.0.0.1]/", "http://[64:ff9b::a00:1]/", "http://[2002:a00:1::]/", "http://[::a00:1]/", "http://[64:ff9b:1::a00:1]/", "http://224.0.0.1/", "http://box.local/", "http://intranet/",
                    "https://example.com/x", "https://www.example.org", "http:///x"):
            self.assertFalse(is_public_url(url), url)
        for url in ("https://github.com/a", "http://[2606:4700::1111]/", "http://[64:ff9b::808:808]/", "http://8.8.8.8/", "https://notexample.com"):
            self.assertTrue(is_public_url(url), url)


class CheckerTests(unittest.TestCase):
    def check(self, answers, *urls, **options):
        calls = []

        def fetch(url, timeout):
            calls.append(url)
            return answers.get(url, Hop("http", 200))

        result = LinkChecker(fetch=fetch, **options).check(urls)
        self.assertEqual(len(calls), len(set(calls)), "a URL was requested twice")
        return result, calls

    def test_states(self):
        answers = {"https://a.dev/404": Hop("http", 404), "https://a.dev/403": Hop("http", 403), "https://a.dev/500": Hop("http", 500),
                   "https://dns.dev/": Hop("dns", detail="x"), "https://slow.dev/": Hop("error", detail="timed out"),
                   "https://tls.dev/": Hop("certificate", detail="expired")}
        result, _ = self.check(answers, "https://ok.dev/", *answers)
        self.assertEqual({url: item.state for url, item in result.items()}, {
            "https://ok.dev/": "ok", "https://a.dev/404": "broken", "https://a.dev/403": "unverified", "https://a.dev/500": "unverified",
            "https://dns.dev/": "broken", "https://slow.dev/": "unverified", "https://tls.dev/": "broken"})

    def test_redirect_target_shared_with_another_link(self):
        answers = {"http://a.dev/": Hop("http", 301, "https://a.dev/"), "https://b.dev/": Hop("http", 302, "https://a.dev/"),
                   "https://c.dev/old": Hop("http", 302, "/gone"), "https://c.dev/gone": Hop("http", 404)}
        result, calls = self.check(answers, "http://a.dev/", "https://a.dev/#part", "https://a.dev", "https://b.dev/", "https://c.dev/old")
        self.assertEqual(calls.count("https://a.dev/"), 1)
        self.assertEqual(result["https://b.dev/"].state, "ok")
        self.assertEqual(result["https://c.dev/old"].state, "broken")

    def test_redirect_loop_is_not_ok(self):
        answers = {"https://a.dev/": Hop("http", 302, "https://b.dev/"), "https://b.dev/": Hop("http", 302, "https://a.dev/")}
        result, _ = self.check(answers, "https://a.dev/", "https://b.dev/")
        self.assertEqual({item.state for item in result.values()}, {"unverified"})

    def test_offline_does_not_blame_the_links(self):
        dead = {url: Hop("dns", detail="x") for url in ("https://a.dev/", "https://b.dev/", CONTROL_URL)}
        result, calls = self.check(dead, "https://a.dev/", "https://b.dev/")
        self.assertEqual({item.state for item in result.values()}, {"unverified"})
        self.assertEqual(calls.count(CONTROL_URL), 1)

    def test_single_dead_link_is_confirmed_with_a_control_request(self):
        result, _ = self.check({"https://a.dev/": Hop("dns", detail="host name not found")}, "https://a.dev/")
        self.assertEqual(result["https://a.dev/"].state, "broken")

    def test_request_limit(self):
        result, calls = self.check({}, *["https://a.dev/%d" % n for n in range(5)], max_requests=3)
        self.assertEqual(len(calls), 3)
        self.assertEqual(sum(item.state == "unverified" for item in result.values()), 2)

    def test_unexpected_error_does_not_stop_the_run(self):
        def fetch(url, timeout):
            raise RuntimeError("boom")
        self.assertEqual(LinkChecker(fetch=fetch).check(["https://a.dev/"])["https://a.dev/"].state, "unverified")


class Handler(http.server.BaseHTTPRequestHandler):
    seen = []

    def do_GET(self):
        self.seen.append((self.command, self.path))
        code = {"/ok": 200, "/moved": 302}.get(self.path, 404)
        self.send_response(code)
        if code == 302:
            self.send_header("Location", "/ok")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def log_message(self, *args):
        pass


class FetchTests(unittest.TestCase):
    def setUp(self):
        Handler.seen = []
        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.base = "http://127.0.0.1:%d" % self.server.server_port
        environment = mock.patch.dict("os.environ", {"no_proxy": "*"})
        environment.start()
        self.addCleanup(environment.stop)

    def test_loopback_is_never_requested(self):
        self.assertEqual(fetch_once(self.base + "/ok", 5).kind, "blocked")
        # A public name that resolves to a private address is stopped before connecting.
        with mock.patch.object(links, "is_public_url", return_value=True), \
                mock.patch.object(links.socket, "socket", side_effect=AssertionError("a connection was opened")):
            self.assertEqual(fetch_once(self.base + "/ok", 5).kind, "blocked")
            self.assertEqual(fetch_once(self.base.replace("http:", "https:") + "/ok", 5).kind, "blocked")
        self.assertEqual(Handler.seen, [])

    def test_proxies_are_never_used(self):
        proxies = {name: self.base for name in ("http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY", "all_proxy")}
        private = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", self.server.server_port))]
        with mock.patch.dict("os.environ", dict(proxies, no_proxy="")), \
                mock.patch.object(links.socket, "getaddrinfo", return_value=private) as lookup:
            self.assertEqual(fetch_once("http://site.dev/ok", 5).kind, "blocked")
            self.assertEqual(lookup.call_args[0][0], "site.dev")
            self.assertEqual(fetch_once("https://site.dev/ok", 5).kind, "blocked")
            self.assertEqual(lookup.call_args[0][0], "site.dev")
        self.assertEqual(Handler.seen, [])

    def test_real_requests(self):
        with mock.patch.object(links, "is_public_url", return_value=True), mock.patch.object(links, "_PRIVATE_NETWORKS", []):
            self.assertEqual(fetch_once(self.base + "/ok", 5), Hop("http", 200))
            self.assertEqual(fetch_once(self.base + "/none", 5).status, 404)
            self.assertEqual(fetch_once(self.base + "/moved", 5), Hop("http", 302, "/ok"))
            with socket.socket() as unused:
                unused.bind(("127.0.0.1", 0))
                port = unused.getsockname()[1]
            self.assertEqual(fetch_once("http://127.0.0.1:%d/" % port, 5).kind, "refused")
        self.assertEqual(Handler.seen, [("GET", "/ok"), ("GET", "/none"), ("GET", "/moved")])

    def test_failure_kinds(self):
        self.assertEqual(links._failure(socket.gaierror(socket.EAI_NONAME, "x")).kind, "dns")
        self.assertEqual(links._failure(socket.gaierror(socket.EAI_AGAIN, "x")).kind, "error")
        self.assertEqual(links._failure(socket.timeout("x")).detail, "timed out")
        for code, kind in ((10, "certificate"), (20, "error")):
            error = ssl.SSLCertVerificationError(1, "x")
            error.verify_code, error.verify_message = code, "x"
            self.assertEqual(links._failure(error).kind, kind)


if __name__ == "__main__":
    unittest.main()
