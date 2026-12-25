#!/usr/bin/env python3
"""One page with the failing CI, dead demos, old dependencies and archive candidates of a GitHub account."""
import argparse
import functools
import json
import re
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from html import escape
from html.parser import HTMLParser
from pathlib import Path

BATCH = 10
INACTIVE_DAYS = 180
TIMEOUT = 15
BAD_CHECK = {"FAILURE", "ERROR", "TIMED_OUT", "CANCELLED", "STARTUP_FAILURE", "ACTION_REQUIRED"}
AREAS = {"ci": "Failing CI", "demo": "Dead demos", "deps": "Old dependencies", "archive": "Repos to archive"}

LIST = """query($owner:String!,$endCursor:String){repositoryOwner(login:$owner){
repositories(first:100,after:$endCursor,ownerAffiliations:OWNER%s){pageInfo{hasNextPage endCursor}nodes{name}}}}"""

FIELDS = """name url isFork isArchived isPrivate isEmpty homepageUrl
dependabot:object(expression:"HEAD:.github/dependabot.yml"){id}
pullRequests(states:OPEN,first:100){nodes{title url author{login}}}
defaultBranchRef{target{...on Commit{
 history(first:50){nodes{committedDate author{name user{login}}}}
 statusCheckRollup{state contexts(first:100){nodes{
  ...on CheckRun{name conclusion detailsUrl} ...on StatusContext{context state targetUrl}}}}}}}"""
ALERTS = "vulnerabilityAlerts(states:OPEN,first:100){totalCount nodes{securityVulnerability{severity}}}"


# --- GitHub ---------------------------------------------------------------

def gh(*args):
    """Run gh. It exits non-zero on partial GraphQL errors too, so callers look at the output."""
    try:
        return subprocess.run(["gh", *args], capture_output=True, text=True, timeout=60)
    except FileNotFoundError:
        sys.exit("repo-doctor needs the GitHub CLI: https://cli.github.com")
    except subprocess.TimeoutExpired:
        return subprocess.CompletedProcess(args, 1, "", "gh did not answer within 60 seconds")


def list_repos(owner, public):
    query = LIST % (",privacy:PUBLIC" if public else "")
    p = gh("api", "graphql", "--paginate", "--slurp", "-f", f"query={query}", "-f", f"owner={owner}")
    if p.returncode:
        sys.exit(f"Could not list the repos of {owner}: {p.stderr.strip()}")
    owners = [page["data"]["repositoryOwner"] for page in json.loads(p.stdout)]
    if not owners[0]:
        sys.exit(f"GitHub has no account called {owner}")
    return [n["name"] for o in owners for n in o["repositories"]["nodes"]]


def batch_query(owner, names, public):
    fields = FIELDS if public else FIELDS + "\n" + ALERTS
    repos = " ".join(f"r{i}:repository(owner:{json.dumps(owner)},name:{json.dumps(n)}){{...f}}"
                     for i, n in enumerate(names))
    return f"query{{{repos}}} fragment f on Repository{{{fields}}}"


def read_batch(names, body):
    """Split a GraphQL answer into (repos, unread names). A repo with any error counts as unread."""
    try:
        body = json.loads(body)
    except ValueError:
        return [], names
    data, errors = body.get("data") or {}, body.get("errors") or []
    if any(not e.get("path") for e in errors):
        return [], names
    broken = {e["path"][0] for e in errors}
    ok = {n: data.get(f"r{i}") for i, n in enumerate(names) if f"r{i}" not in broken}
    return [r for r in ok.values() if r], [n for n in names if not ok.get(n)]


def fetch(owner, names, public):
    def one(batch):
        repos, unread = read_batch(batch, gh("api", "graphql", "-f", f"query={batch_query(owner, batch, public)}").stdout)
        if unread:
            time.sleep(2)
            more, unread = read_batch(unread, gh("api", "graphql", "-f", f"query={batch_query(owner, unread, public)}").stdout)
            repos += more
        return repos, unread
    with ThreadPoolExecutor(6) as pool:
        results = list(pool.map(one, [names[i:i + BATCH] for i in range(0, len(names), BATCH)]))
    repos = [r for part, _ in results for r in part if not (public and r["isPrivate"])]
    return sorted(repos, key=lambda r: r["name"].lower()), [n for _, part in results for n in part]


# --- Demos ----------------------------------------------------------------

class Assets(HTMLParser):
    def __init__(self):
        super().__init__()
        self.base, self.found = "", []

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "base" and a.get("href"):
            self.base = self.base or a["href"]
        elif tag == "script" and a.get("src"):
            self.found.append(a["src"])
        elif tag == "link" and a.get("href") and {"stylesheet", "modulepreload"} & set((a.get("rel") or "").lower().split()):
            self.found.append(a["href"])


def get(url, limit=0):
    """(status, final url, body). Status 0 means no connection."""
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (compatible; repo-doctor)"})
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
            is_html = "html" in r.headers.get("Content-Type", "")
            return r.status, r.url, r.read(limit).decode("utf-8", "replace") if limit and is_html else ""
    except urllib.error.HTTPError as e:
        e.close()
        return e.code, url, ""
    except (OSError, ValueError, urllib.error.URLError) as e:
        return 0, url, str(getattr(e, "reason", e))
    except Exception as e:  # http.client raises its own errors on malformed answers
        return 0, url, type(e).__name__


@functools.lru_cache(maxsize=None)
def asset_status(url):
    return get(url)[0]


def check_demo(url):
    """(state, reason) where state is ok, dead or unknown."""
    if "://" not in url:
        url = "https://" + url
    if not url.lower().startswith(("http://", "https://")):
        return "unknown", "not a web link"
    status, final, body = get(url, 2_000_000)
    if status == 0 or status >= 500:
        time.sleep(2)
        status, final, body = get(url, 2_000_000)
    if status == 0:
        return "dead", f"no answer: {body}"
    if status in (404, 410) or status >= 500:
        return "dead", f"answers {status}"
    if status >= 400:
        return "unknown", f"answers {status}"
    page = Assets()
    page.feed(body)
    base = urllib.parse.urljoin(final, page.base)
    try:
        links = {urllib.parse.urldefrag(urllib.parse.urljoin(base, a.strip()))[0] for a in page.found}
        own = sorted(u for u in links if urllib.parse.urlsplit(u)[:2] == urllib.parse.urlsplit(final)[:2])
    except ValueError:
        return "unknown", "the page has a malformed script link"
    # shortcut: looks at 20 files per page, raise it if a site with more turns out broken
    missing = [u for u in own[:20] if asset_status(u) in (404, 410)]
    if missing:
        name = urllib.parse.urlsplit(missing[0]).path
        return "dead", f"loads, but {len(missing)} of its files {'is' if len(missing) == 1 else 'are'} missing: {name}"
    return "ok", ""


# --- Rules ----------------------------------------------------------------

def failing_checks(repo):
    target = (repo["defaultBranchRef"] or {}).get("target") or {}
    rollup = target.get("statusCheckRollup")
    if not rollup or rollup["state"] not in ("FAILURE", "ERROR"):
        return []
    bad = {}
    for c in rollup["contexts"]["nodes"]:
        if (c.get("conclusion") or c.get("state")) in BAD_CHECK:
            bad[c.get("name") or c.get("context")] = c.get("detailsUrl") or c.get("targetUrl")
    return list(bad.items()) or [("a check GitHub does not name", repo["url"] + "/actions")]


def has_ci(repo):
    return bool(((repo["defaultBranchRef"] or {}).get("target") or {}).get("statusCheckRollup"))


def is_bot(author):
    names = (author.get("name") or "", (author.get("user") or {}).get("login") or "")
    return any(n.endswith("[bot]") or n in ("dependabot", "github-actions") for n in names)


def last_activity(repo):
    """Date of the last commit by a person. With only bot commits in view: the oldest of those."""
    commits = ((repo["defaultBranchRef"] or {}).get("target") or {}).get("history", {}).get("nodes", [])
    people = [c["committedDate"] for c in commits if not is_bot(c["author"])]
    date = max(people) if people else min((c["committedDate"] for c in commits), default=None)
    return date and datetime.fromisoformat(date.replace("Z", "+00:00"))


def version(name):
    """'ultimate-ocr-v2' -> ('ultimate-ocr', (2,)). The separator keeps names like paint97 out."""
    m = re.fullmatch(r"(.+?)(?:[-_.]v?|(?<=[a-z])v)(\d+(?:\.\d+)*)", name.lower())
    return m and (m[1], tuple(map(int, m[2].split("."))))


def archive_reason(repo, repos, owner, now):
    name = repo["name"]
    if repo["isFork"] or name.lower() in (owner.lower(), f"{owner.lower()}.github.io", ".github"):
        return ""
    if repo["isEmpty"]:
        return "empty, it has no commits"
    if re.search(r"(?:[-_.]old\d*|old\d+|[-_.]og)$", name.lower()):
        return "the name says it is an old copy"
    mine = version(name)
    if mine:
        newer = [(v[1], r["name"]) for r in repos if not r["isArchived"] and (v := version(r["name"]))
                 and v[0] == mine[0] and v[1] > mine[1]]
        if newer:
            return f"there is a newer version: {max(newer)[1]}"
    last = last_activity(repo)
    if last and now - last > timedelta(days=INACTIVE_DAYS):
        return f"no commit by a person since {last:%Y-%m-%d}"
    return ""


def diagnose(repos, demos, owner, now):
    """One row per repo that is not archived; empty values mean nothing is wrong."""
    rows = []
    for r in repos:
        if r["isArchived"]:
            continue
        state, reason = demos.get(r["name"], ("none", ""))
        alerts = r.get("vulnerabilityAlerts") or {"totalCount": 0, "nodes": []}
        severity = [n["securityVulnerability"]["severity"].lower() for n in alerts["nodes"]]
        rows.append({
            "name": r["name"], "url": r["url"], "fork": r["isFork"], "private": r["isPrivate"],
            "homepage": r["homepageUrl"] or "",
            "ci": failing_checks(r),
            "demo": reason if state == "dead" else "",
            "demo_unknown": reason if state == "unknown" else "",
            "prs": [(p["title"], p["url"]) for p in r["pullRequests"]["nodes"]
                    if (p["author"] or {}).get("login") == "dependabot"],
            "alerts": alerts["totalCount"],
            "severity": [(s, severity.count(s)) for s in ("critical", "high", "moderate", "low") if s in severity],
            "archive": archive_reason(r, repos, owner, now),
            "no_ci": not r["isEmpty"] and not has_ci(r),
            "no_dependabot": not r["isEmpty"] and not r["isFork"] and not r["dependabot"],
        })
    return rows


def problems(row):
    """Areas in which this repo needs attention. Old packages in a fork are upstream's to fix."""
    found = {"ci": row["ci"], "demo": row["demo"], "archive": row["archive"],
             "deps": (row["prs"] or row["alerts"]) and not row["fork"]}
    return [a for a in AREAS if found[a]]


# --- Page -----------------------------------------------------------------

def link(url, text):
    if not (url or "").lower().startswith(("http://", "https://")):
        return escape(text)
    return f'<a href="{escape(url)}">{escape(text)}</a>'


def plural(n, word):
    return f"{n} {word}" + ("" if n == 1 else "s")


def worst_first(row):
    count = dict(row["severity"])
    return [-count.get(s, 0) for s in ("critical", "high", "moderate", "low")]


def deps_text(row):
    out = []
    if row["alerts"]:
        out.append(f'<p>{link(row["url"] + "/security/dependabot", plural(row["alerts"], "security alert"))}'
                   + (": " + ", ".join(f"{n} {s}" for s, n in row["severity"]) if row["severity"] else "") + "</p>")
    if row["prs"]:
        out.append("<ul>" + "".join(f"<li>{link(u, t)}</li>" for t, u in row["prs"]) + "</ul>")
    return "".join(out)


def cell(area, row, owner):
    if area == "ci":
        return "<ul>" + "".join(f"<li>{link(u, n)}</li>" for n, u in row["ci"]) + "</ul>"
    if area == "demo":
        url = row["homepage"] if "://" in row["homepage"] else "https://" + row["homepage"]
        return f'<p>{link(url, row["homepage"])}</p><p>{escape(row["demo"])}</p>'
    if area == "deps":
        return deps_text(row)
    command = escape(f"gh repo archive {owner}/{row['name']}")
    return (f'<p>{escape(row["archive"])}</p><p class="cmd"><code>{command}</code> '
            f'<button type="button" data-copy="{command}">Copy</button></p>')


def table(area, rows, owner, prefix=""):
    body = "".join(
        f'<li id="{prefix or area}-{escape(r["name"])}"><h3>{link(r["url"], r["name"])}'
        + ("<small>private</small>" if r["private"] else "") + ("<small>fork</small>" if r["fork"] else "")
        + f'</h3><div>{cell(area, r, owner)}</div></li>' for r in rows)
    return f'<ul class="rows">{body}</ul>'


def names(rows, extra=lambda r: ""):
    return "<ul class=names>" + "".join(f'<li>{link(r["url"], r["name"])}{escape(extra(r))}</li>' for r in rows) + "</ul>"


def fold(title, body):
    return f"<details><summary>{escape(title)}</summary>{body}</details>"


INTRO = {
    "ci": "The latest commit on the default branch has a check that failed.",
    "demo": "The website link of the repo gives an error, or the page loads without its own scripts or styles.",
    "deps": "Updates that Dependabot has ready to merge{alerts}.",
    "archive": "Suggestions only. Archiving makes a repo read-only, and you can undo it.",
}
NOTHING = {
    "ci": "No failing checks.", "demo": "Every demo that could be checked works.",
    "deps": "Nothing waiting.", "archive": "No candidates.",
}


def render(rows, unread, owner, public, now):
    by_area = {a: [r for r in rows if a in problems(r)] for a in AREAS}
    by_area["deps"].sort(key=worst_first)
    healthy = [r for r in rows if not problems(r)]
    sick = len(rows) - len(healthy)

    chart = ""
    for r in rows:
        found = problems(r)
        label = f'{r["name"]}: ' + (", ".join(AREAS[a].lower() for a in found) or "nothing found")
        bands = "".join(f'<i class="{a}{" on" if a in found else ""}"></i>' for a in AREAS)
        chart += (f'<a href="#{found[0]}-{escape(r["name"])}" title="{escape(label)}" aria-label="{escape(label)}">{bands}</a>'
                  if found else f'<span title="{escape(label)}" aria-hidden="true">{bands}</span>')

    legend = "".join(f'<li class="{a}"><a href="#{a}"><b>{len(by_area[a])}</b> {t}</a></li>' for a, t in AREAS.items())
    warn = (f'<p class="warn" role="alert"><strong>This scan is incomplete.</strong> GitHub gave no usable answer for '
            f'{plural(len(unread), "repo")}: {escape(", ".join(unread))}. Run the scan again.</p>') if unread else ""

    sections = ""
    for a, title in AREAS.items():
        intro = INTRO[a].format(alerts="" if public else ", and packages with a known security problem")
        body = table(a, by_area[a], owner) if by_area[a] else f'<p class="none">{NOTHING[a]}</p>'
        forks = [r for r in rows if a == "deps" and r["fork"] and (r["prs"] or r["alerts"])]
        forks.sort(key=worst_first)
        if forks:
            body += fold(f"{plural(len(forks), 'fork')} with old packages, to be fixed upstream",
                         table(a, forks, owner, "fork"))
        sections += f'<section class="{a}" id="{a}"><h2>{title}</h2><p>{intro}</p>{body}</section>'

    notes = [
        ("without a problem", healthy, lambda r: ""),
        ("where the demo could not be checked", [r for r in rows if r["demo_unknown"]], lambda r: f' ({r["demo_unknown"]})'),
        ("without any checks on the latest commit", [r for r in rows if r["no_ci"]], lambda r: ""),
        ("without a dependabot.yml, so no update PRs", [r for r in rows if r["no_dependabot"]], lambda r: ""),
    ]
    rest = "".join(fold(f"{plural(len(rs), 'repo')} {t}", names(rs, x)) for t, rs, x in notes if rs)

    return PAGE.format(
        owner=escape(owner), css=CSS, js=JS, warn=warn, chart=chart, legend=legend, sections=sections, rest=rest,
        summary=f"{sick} of {plural(len(rows), 'repo')} {'needs' if sick == 1 else 'need'} a look",
        scope="public repos, archived ones left out" if public else "public and private repos, archived ones left out",
        iso=now.isoformat(timespec="seconds"), when=f"{now:%Y-%m-%d %H:%M} UTC")


PAGE = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Repo doctor: {owner}</title>
<meta name="description" content="Failing CI, dead demos, old dependencies and repos to archive for {owner} on GitHub.">
<link rel="icon" href="data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 16 16'%3E%3Cpath fill='%23186b5e' d='M6 1h4v5h5v4h-5v5H6v-5H1V6h5z'/%3E%3C/svg%3E">
<style>{css}</style>
</head>
<body>
<header>
<p class="who">Repo doctor for <a href="https://github.com/{owner}">{owner}</a></p>
<h1>{summary}</h1>
<p>Checked <time datetime="{iso}">{when}</time>: {scope}.</p>
{warn}
</header>
<main>
<nav aria-label="Problem areas">
<div class="chart">{chart}</div>
<p class="key">Each bar is one repo, in alphabetical order. The four bands are the four areas, from top to bottom:</p>
<ol class="legend">{legend}</ol>
</nav>
{sections}
<section class="rest"><h2>Everything else</h2>{rest}</section>
</main>
<script>{js}</script>
</body>
</html>
"""

CSS = """
:root{color-scheme:light dark;--bg:#eaf1ef;--sheet:#fbfdfc;--ink:#12302b;--soft:#4c6660;--line:#c6d6d2;--idle:#cfdeda;--link:#0f5c50;
--ci:#c22f3d;--demo:#2563b8;--deps:#b26a00;--archive:#7a4bb0}
@media(prefers-color-scheme:dark){:root{--bg:#10231f;--sheet:#17302b;--ink:#e4efec;--soft:#a3bab4;--line:#2f4c45;--idle:#2a4740;--link:#8fd8c8;
--ci:#ff7b84;--demo:#7db2ff;--deps:#f0ab45;--archive:#c5a0f2}}
*{box-sizing:border-box}
body{margin:0 auto;padding:2.5rem 1.25rem 4rem;max-width:66rem;background:var(--bg);color:var(--ink);font:1rem/1.5 system-ui,sans-serif}
h1,h2,h3,.who,.legend{font-family:"Gill Sans","Gill Sans Nova","Gill Sans MT",Calibri,"Trebuchet MS",sans-serif}
h1{margin:.1em 0 .2em;font-size:clamp(2rem,6vw,3.25rem);font-weight:600;line-height:1.1;text-wrap:balance}
h2{margin:0;font-size:1.6rem;font-weight:600}
h3{margin:0;font-size:1.1rem;font-weight:600;overflow-wrap:anywhere}
p{margin:0;max-width:70ch}
a{color:var(--link);text-underline-offset:.15em}
a:focus-visible,button:focus-visible,summary:focus-visible{outline:3px solid var(--demo);outline-offset:2px}
.who{font-size:1.2rem}
header>p,.key,section>p{color:var(--soft)}
header .warn{margin-top:1rem;padding:.75rem 1rem;border-left:6px solid var(--ci);background:var(--sheet);color:var(--ink);overflow-wrap:anywhere}
nav{margin:2rem 0 3rem}
.chart{display:flex;flex-wrap:wrap;gap:16px 4px;padding:1.25rem;background:var(--sheet);border-radius:4px}
.chart>*{display:grid;grid-template-rows:repeat(4,1fr);gap:2px;width:15px;height:46px}
.chart i{background:var(--idle)}
.chart a:hover,.chart a:focus-visible{outline:2px solid var(--ink);outline-offset:1px}
.chart .on{background:var(--c)}
.ci{--c:var(--ci)}.demo{--c:var(--demo)}.deps{--c:var(--deps)}.archive{--c:var(--archive)}
.key{margin:.9rem 0 .5rem}
.legend{display:grid;grid-template-columns:repeat(auto-fit,minmax(11rem,1fr));gap:.5rem 1.5rem;margin:0;padding:0;list-style:none;font-size:1.15rem}
.legend li{border-top:6px solid var(--c);padding-top:.3rem}
.legend a{display:block;color:inherit;text-decoration:none}
.legend a:hover{text-decoration:underline}
.legend b{font-size:1.5rem}
section{margin:0 0 3rem;scroll-margin-top:1rem}
section h2::before{content:"";display:inline-block;width:.45em;height:.85em;margin-right:.4em;background:var(--c);vertical-align:-.06em}
.rest h2::before{content:none}
.rows{margin:1rem 0 0;padding:0;list-style:none;background:var(--sheet);border-radius:4px}
.rows>li{display:grid;grid-template-columns:minmax(0,2fr) minmax(0,5fr);gap:.25rem 1.5rem;padding:.8rem 1.25rem;scroll-margin-top:1rem}
.rows>li+li{border-top:1px solid var(--line)}
.rows>li:target{box-shadow:inset 6px 0 var(--c)}
.rows div{overflow-wrap:anywhere}
.rows ul{margin:0;padding-left:1.1rem}
small{margin-left:.5rem;color:var(--soft);font:.85rem system-ui,sans-serif}
.none{margin-top:.75rem}
.cmd{margin-top:.3rem}
code{font-size:.9rem}
button{padding:.15rem .6rem;border:1px solid var(--line);border-radius:3px;background:var(--bg);color:inherit;font:inherit;font-size:.9rem;cursor:pointer}
details{margin-top:.75rem}
summary{cursor:pointer;padding:.3rem 0}
.names{columns:16rem;margin:.3rem 0 1rem;padding-left:1.1rem;overflow-wrap:anywhere}
@media(max-width:40rem){.rows>li{grid-template-columns:1fr}.chart{padding:.9rem}}
"""

JS = """
for(const t of document.querySelectorAll('time'))t.textContent=new Date(t.dateTime).toLocaleString([],{dateStyle:'long',timeStyle:'short'});
document.addEventListener('click',async e=>{const b=e.target.closest('[data-copy]');if(!b)return;
try{await navigator.clipboard.writeText(b.dataset.copy);b.textContent='Copied'}
catch{getSelection().selectAllChildren(b.previousElementSibling);b.textContent='Selected'}
setTimeout(()=>b.textContent='Copy',1500)});
"""


def main():
    ap = argparse.ArgumentParser(prog="repo-doctor", description=__doc__)
    ap.add_argument("--owner", help="GitHub account to check (default: the account gh is logged in to)")
    ap.add_argument("--public", action="store_true", help="public repos only and no security alerts, safe to publish")
    ap.add_argument("--out", type=Path, help="folder for index.html (default: ~/.cache/repo-doctor, opened in the browser)")
    args = ap.parse_args()

    owner = args.owner
    if not owner:
        p = gh("api", "user", "--jq", ".login")
        if p.returncode:
            sys.exit(f"Log in with `gh auth login`, or name an account with --owner. {p.stderr.strip()}")
        owner = p.stdout.strip()

    repos, unread = fetch(owner, list_repos(owner, args.public), args.public)
    with_demo = [r for r in repos if r["homepageUrl"] and not r["isArchived"]]
    with ThreadPoolExecutor(12) as pool:
        demos = dict(zip([r["name"] for r in with_demo], pool.map(lambda r: check_demo(r["homepageUrl"]), with_demo)))

    now = datetime.now(timezone.utc)
    rows = diagnose(repos, demos, owner, now)
    out = args.out or Path.home() / ".cache" / "repo-doctor"
    out.mkdir(parents=True, exist_ok=True)
    page = out / "index.html"
    page.write_text(render(rows, unread, owner, args.public, now), encoding="utf-8")

    for a, title in AREAS.items():
        hit = [r["name"] for r in rows if a in problems(r)]
        print(f"{title}: {len(hit)}" + (f" ({', '.join(hit)})" if hit else ""))
    print(page)
    if not args.out:
        webbrowser.open(page.resolve().as_uri())
    if unread:
        sys.exit(f"Incomplete: no usable answer for {', '.join(unread)}")


if __name__ == "__main__":
    main()
