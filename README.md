<div align="center">

# Repo doctor

One page with the failing CI, dead demos, old dependencies and repos to archive of a GitHub account.

[Live page](https://gitguy268.github.io/repo-doctor/) | [Install](#install) | [What it checks](#what-it-checks) | [Your own daily page](#your-own-daily-page) | [Limits](#limits)

[![CI](https://github.com/Gitguy268/repo-doctor/actions/workflows/ci.yml/badge.svg)](https://github.com/Gitguy268/repo-doctor/actions/workflows/ci.yml)
[![Licence: MIT](https://img.shields.io/badge/licence-MIT-blue)](LICENSE)
![Python 3.9 or newer](https://img.shields.io/badge/python-3.9%2B-blue)

<img src="docs/page.png" width="820" alt="The Repo doctor page: a chart with one bar per repo and coloured bands where something is wrong, then a list of failing checks and dead demos">

</div>

I have about 150 repos and kept finding out by accident that one of them was broken. Repo doctor reads them all in under half a minute and shows only the ones that need work. It never changes anything on GitHub: where a fix is one command, you get the command to copy.

## Install

You need Python 3.9 or newer and the [GitHub CLI](https://cli.github.com), logged in with `gh auth login`.

```sh
git clone https://github.com/Gitguy268/repo-doctor
python3 repo-doctor/repo_doctor.py
```

The page opens in your browser and is saved in `~/.cache/repo-doctor`.

| Option | What it does |
|---|---|
| `--owner NAME` | Check another account |
| `--public` | Public repos only and no security alerts, so the page is safe to publish |
| `--out DIR` | Write `index.html` there and don't open it |

## What it checks

Archived repos are skipped.

| Area | Listed when |
|---|---|
| Failing CI | The latest commit on the default branch has a failed check. Vercel and similar services count too. |
| Dead demos | The website link of the repo answers 404, 410 or a server error, or does not answer. Also when the page loads but its own scripts or styles are missing, which a plain link checker does not see. |
| Old dependencies | Dependabot has an open pull request, or GitHub knows a security problem in a package. Forks are listed apart, because those fixes come from upstream. |
| Repos to archive | The repo is empty, its name ends in something like `old2` or `-OG`, a newer version exists (`ocr-v2` next to `ocr-6`), or no person made a commit in 180 days. Commits by bots don't count. |

If GitHub gives no usable answer for a repo, the page names it and the command exits with an error.

## Your own daily page

1. Fork this repo and turn on Actions in the fork.
2. In Settings, Pages, set the source to GitHub Actions.
3. Run the Pages workflow once. After that it runs every morning.

The workflow uses `--public`. Private repos and security alerts are not requested from GitHub at all, so they can't end up on the page. The archive suggestions are visible to everyone.

## Limits

- A demo that loads but crashes afterwards counts as working. Repo doctor does not run the page.
- Links that answer 401, 403 or 429 are listed as "could not be checked".
- Old packages are only found where Dependabot looks. Repos without a `dependabot.yml` are listed at the bottom of the page.
- The archive list goes by names and dates. A repo can be finished and still useful, so decide for yourself.

## Licence

[MIT](LICENSE)
