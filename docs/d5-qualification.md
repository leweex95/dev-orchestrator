# D5 Windows qualification

TextGenHub is pinned to [v3.3.1](https://github.com/leweex95/textgenhub/releases/tag/v3.3.1)
at commit `4841e86bde0b18065ec99622b9d2919e34672770`. The lockfile pins its
Python dependencies. The installer uses the release's bundled Node lockfile.
The adapter checks the Python, TextGenHub and Node versions before opening
conversations.

On Windows, install Python 3.13, Node.js 22.12 or newer, uv and authenticated
GitHub CLI. Configure a dedicated authenticated TextGenHub ChatGPT session.
Use a private absolute path for `TEXTGENHUB_CONVERSATIONS` and keep the
qualification directory private. These contain conversation identifiers and
potentially response content.

From a clean checkout of the intended commit, run

```powershell
uv sync --locked --python 3.13 --extra dev --extra textgenhub
uv run --no-sync python scripts/install_textgenhub.py
uv run --no-sync python scripts/qualify_d5.py --commit FULL_SHA --directory PRIVATE_DIR --repository OWNER/dev-orchestrator-d5-qualification-N --workflow-id WORKFLOW_ID --session INDEX
```

The fixture must be a fresh disposable repository with a passing baseline,
default branch `master`, a `ci` check, and push and pull-request workflows.
Its tests must fail for `value = 0` and pass for values 1 and 2. The bridge
creates and merges only fixture PRs after independent verification. The
qualification runner provisions a dedicated conversation, attaches by URL,
restarts the process after three engine steps and injects one temporary
provider outage. The outage is simulated at the provider boundary. The
development conversation and GitHub runs are live.

The runner records `qualification.log`, `qualification.json` and SQLite
state in the private directory. It rejects dirty checkouts and manual
recovery flags. A failed or uncertain run must be retained for investigation.
Do not replay its requests or reuse its fixture for a new qualification.
Record GitHub PR heads, merge commits and workflow links alongside the result.
The bridge applies literal fixture values selected by validated responses.
It is restricted to this acceptance fixture.
