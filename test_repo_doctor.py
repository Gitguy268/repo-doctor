import json
import threading
import time
import unittest
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

import repo_doctor as rd

NOW = datetime(2026, 12, 25, tzinfo=timezone.utc)
PERSON = {"name": "Ann", "user": {"login": "ann"}}
BOT = {"name": "dependabot[bot]", "user": None}


def repo(name, commits=((PERSON, "2026-12-20T10:00:00Z"),), rollup=None, prs=(), **over):
    return {
        "name": name, "url": f"https://github.com/ann/{name}", "isFork": False, "isArchived": False,
        "isPrivate": False, "isEmpty": False, "homepageUrl": "", "dependabot": {"id": "x"},
        "pullRequests": {"nodes": list(prs)},
        "defaultBranchRef": {"target": {"statusCheckRollup": rollup, "history": {
            "nodes": [{"committedDate": d, "author": a} for a, d in commits]}}},
    } | over


def rows(*repos, demos=None):
    return {r["name"]: r for r in rd.diagnose(repos, demos or {}, "ann", NOW)}


class Rules(unittest.TestCase):
    def test_ci_reads_check_runs_and_statuses(self):
        rollup = {"state": "FAILURE", "contexts": {"nodes": [
            {"name": "build", "conclusion": "FAILURE", "detailsUrl": "https://x/1"},
            {"name": "lint", "conclusion": "SUCCESS", "detailsUrl": "https://x/2"},
            {"context": "Vercel", "state": "FAILURE", "targetUrl": "https://x/3"}]}}
        got = rows(repo("a", rollup=rollup), repo("b"), repo("c", rollup=rollup | {"state": "SUCCESS"}))
        self.assertEqual(got["a"]["ci"], [("build", "https://x/1"), ("Vercel", "https://x/3")])
        self.assertEqual((got["b"]["ci"], got["b"]["no_ci"]), ([], True))
        self.assertEqual((got["c"]["ci"], got["c"]["no_ci"]), ([], False))

    def test_red_without_a_visible_check_still_counts(self):
        self.assertTrue(rows(repo("a", rollup={"state": "ERROR", "contexts": {"nodes": []}}))["a"]["ci"])

    def test_archive_candidates(self):
        old = "2026-01-01T10:00:00Z"
        got = rows(
            repo("ocr-v2"), repo("OCR-6"), repo("ocr-7", isArchived=True), repo("shop-OG"), repo("playerold2"),
            repo("empty", isEmpty=True, defaultBranchRef=None), repo("quiet", [(PERSON, old)]),
            repo("bots", [(BOT, "2026-12-24T10:00:00Z"), (PERSON, old)]),
            repo("only-bots", [(BOT, "2026-12-24T10:00:00Z")]),
            repo("forked", [(PERSON, old)], isFork=True), repo("ann", [(PERSON, old)]),
            repo("scaffold"), repo("threshold"), repo("paint97"), repo("paint98"))
        found = {n: r["archive"] for n, r in got.items() if r["archive"]}
        self.assertEqual(set(found), {"ocr-v2", "shop-OG", "playerold2", "empty", "quiet", "bots"})
        self.assertIn("OCR-6", found["ocr-v2"])
        self.assertNotIn("ocr-7", got)

    def test_dependencies(self):
        pr = {"title": "Bump x", "url": "https://x/1", "author": {"login": "dependabot"}}
        alerts = {"totalCount": 3, "nodes": [{"securityVulnerability": {"severity": s}} for s in ("LOW", "HIGH", "LOW")]}
        got = rows(repo("a", prs=[pr, pr | {"author": {"login": "ann"}}, pr | {"author": None}]),
                   repo("b", vulnerabilityAlerts=alerts), repo("c", vulnerabilityAlerts=alerts, isFork=True))
        self.assertEqual(len(got["a"]["prs"]), 1)
        self.assertEqual(got["b"]["severity"], [("high", 1), ("low", 2)])
        self.assertEqual([rd.problems(got[n]) for n in "abc"], [["deps"], ["deps"], []])
        html = rd.render(list(got.values()), [], "ann", False, NOW)
        self.assertLess(html.index('id="deps-b"'), html.index('id="deps-a"'))


class Fetch(unittest.TestCase):
    def test_partial_answers_never_look_healthy(self):
        body = {"data": {"r0": repo("a"), "r1": repo("b"), "r2": None}, "errors": [{"path": ["r1", "defaultBranchRef"]}]}
        ok, unread = rd.read_batch(["a", "b", "c"], json.dumps(body))
        self.assertEqual(([r["name"] for r in ok], unread), (["a"], ["b", "c"]))
        self.assertEqual(rd.read_batch(["a"], "<html>502</html>"), ([], ["a"]))
        self.assertEqual(rd.read_batch(["a"], '{"data":{"r0":{}},"errors":[{"message":"timeout"}]}'), ([], ["a"]))

    def test_public_mode_asks_for_no_alerts_and_drops_private_repos(self):
        self.assertNotIn("vulnerabilityAlerts", rd.batch_query("ann", ["a"], True))
        self.assertIn("vulnerabilityAlerts", rd.batch_query("ann", ["a"], False))
        answer = mock.Mock(stdout=json.dumps({"data": {"r0": repo("open"), "r1": repo("secret", isPrivate=True)}}))
        with mock.patch.object(rd, "gh", return_value=answer):
            self.assertEqual([r["name"] for r in rd.fetch("ann", ["open", "secret"], True)[0]], ["open"])
            self.assertEqual(len(rd.fetch("ann", ["open", "secret"], False)[0]), 2)
        listing = mock.Mock(returncode=0, stdout='[{"data":{"repositoryOwner":{"repositories":{"nodes":[]}}}}]')
        with mock.patch.object(rd, "gh", return_value=listing) as gh:
            rd.list_repos("ann", True)
            self.assertIn("privacy:PUBLIC", " ".join(gh.call_args.args))


class Page(unittest.TestCase):
    def test_text_from_github_is_escaped(self):
        evil = '<script>alert(1)</script>"'
        rollup = {"state": "FAILURE", "contexts": {"nodes": [
            {"name": evil, "conclusion": "FAILURE", "detailsUrl": "javascript:alert(1)"}]}}
        pr = {"title": evil, "url": 'https://x/"onclick="', "author": {"login": "dependabot"}}
        r = rows(repo("a", rollup=rollup, prs=[pr], homepageUrl=evil), demos={"a": ("dead", evil)})
        html = rd.render(list(r.values()), [], "ann", True, NOW)
        self.assertNotIn("<script>alert", html)
        self.assertNotIn("javascript:", html)
        self.assertNotIn('"onclick="', html)

    def test_incomplete_scan_is_shown(self):
        self.assertIn("incomplete", rd.render([], ["lost"], "ann", True, NOW))
        self.assertNotIn("incomplete", rd.render([], [], "ann", True, NOW))


class Site(BaseHTTPRequestHandler):
    pages = {"/good": '<script src="/app.js"></script><script src="https://elsewhere.invalid/x.js"></script>',
             "/broken": '<link rel="stylesheet" href="/gone.css"><link rel="icon" href="/gone.ico">',
             "/based": '<base href="/sub/"><script src="app.js"></script>', "/app.js": "", "/plain": "hi"}
    hits = []

    def do_GET(self):
        Site.hits.append(self.path)
        if self.path == "/slow":
            time.sleep(1)
        if self.path == "/moved":
            self.send_response(302)
            self.send_header("Location", "/broken")
            return self.end_headers()
        code = {"/limited": 429, "/private": 401, "/down": 503}.get(self.path, 200 if self.path in self.pages else 404)
        self.send_response(code)
        self.send_header("Content-Type", "text/html")
        self.end_headers()
        self.wfile.write(self.pages.get(self.path, "").encode())

    def log_message(self, *args):
        pass


class Demos(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), Site)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.root = f"http://127.0.0.1:{cls.server.server_port}"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def test_states(self):
        want = {"/good": "ok", "/plain": "ok", "/broken": "dead", "/moved": "dead", "/based": "dead", "/missing": "dead",
                "/down": "dead", "/slow": "dead", "/limited": "unknown", "/private": "unknown"}
        sleep = time.sleep
        with mock.patch.object(rd, "TIMEOUT", 0.4), mock.patch.object(rd.time, "sleep", lambda s: sleep(min(s, 1))):
            self.assertEqual({p: rd.check_demo(self.root + p)[0] for p in want}, want)
        self.assertEqual(Site.hits.count("/down"), 2)
        self.assertEqual(Site.hits.count("/missing"), 1)

    def test_odd_links(self):
        self.assertEqual(rd.check_demo("ftp://example.com")[0], "unknown")
        with mock.patch.object(rd.time, "sleep"):
            self.assertEqual(rd.check_demo("http://127.0.0.1:1")[0], "dead")


if __name__ == "__main__":
    unittest.main()
