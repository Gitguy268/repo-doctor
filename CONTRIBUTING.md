# Contributing

By taking part you agree to the [Code of Conduct](CODE_OF_CONDUCT.md). Report security problems privately: see [SECURITY.md](SECURITY.md).

## Making a change

1. Fork the repository and create a branch from `main`.
2. There is nothing to install besides Python 3.9 or newer and the [GitHub CLI](https://cli.github.com). Everything is in `repo_doctor.py`.
3. Run the tests. They use sample data and a local web server, so they need no GitHub account:

   ```sh
   python3 -m unittest
   ```

4. Run a real scan and look at the page.
5. Open a pull request with the template filled in.

## Rules

- Repo doctor only reads. It suggests commands, but never runs them.
- A page made with `--public` holds nothing about private repos and no security alerts. Leave them out of the request to GitHub instead of filtering them afterwards.
- If something could not be read, the page says so. Missing data must not look healthy.
- No packages to install.
