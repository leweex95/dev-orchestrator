# D5 Windows qualification

TextGenHub is pinned to [v3.3.4](https://github.com/leweex95/textgenhub/releases/tag/v3.3.4)
at commit `6ff840132e28d6e8e5fe8a396bd1c2ef8d117ea9`. The lockfile pins its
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

To attach to an already verified dedicated conversation, pass
`--conversation-url-file PRIVATE_URL_FILE`. Confirm that all prior requests
in that conversation are resolved before starting. The file stays private.

The runner records `qualification.log`, `qualification.json` and SQLite
state in the private directory. It rejects dirty checkouts and manual
recovery flags. A failed or uncertain run must be retained for investigation.
Do not replay its requests or reuse its fixture for a new qualification.
Record GitHub PR heads, merge commits and workflow links alongside the result.
The bridge applies literal fixture values selected by validated responses.
It is restricted to this acceptance fixture.

## Acceptance status

**D5 incomplete pending a clean unattended pass.** The first clean run at
`21e74f6c0e18f845fcc7ebc45544849b7723a432` stopped before PR creation.
The released v3.3.1 observed a trailing Show more control in the user bubble.
The request was preserved and reconciled read-only. The upstream fix shipped
in v3.3.2 through [TextGenHub PR #122](https://github.com/leweex95/textgenhub/pull/122).
The failed attempt's [fixture baseline](https://github.com/leweex95/dev-orchestrator-d5-qualification-20261220/actions/runs/50621566609)
passed. Private logs and state remain in the host qualification directory.

The second clean run at `974f80ad33ad2da3b40e7d6dd0c0cae167a5acaf`
recovered from the injected outage and process restart, then paused before
PR creation. The rendered response contained a valid JSON footer with its
Markdown fences removed. The adapter now restores a single complete
rendered protocol block before D1 validation. TextGenHub v3.3.3 also handles
the plain Show more suffix observed during correction. The second fixture's
[baseline](https://github.com/leweex95/dev-orchestrator-d5-qualification-20261221/actions/runs/50622917379)
passed. Both failed requests remain preserved without replay.

The third clean run at `86fa4c21e295e6c3af49ca4bf9c3faee2510af25`
paused with one unresolved submission. Read-only inspection found the exact
prompt still in the composer and an enabled Send control. TextGenHub v3.3.4
verifies the composer and clicks Send once, with no automatic resubmission.
The [third fixture baseline](https://github.com/leweex95/dev-orchestrator-d5-qualification-20261222/actions/runs/50624221063)
passed. The unresolved request remains preserved.

The fourth attempt stopped during fresh-conversation provisioning with an
unresolved bootstrap submission. No development PR was created. Its
private registry and journal remain available for investigation. The runner
also supports attaching an existing dedicated conversation after verifying
that its prior requests are resolved.

The final clean attempt at `5d5d2e8e938ca7d06dd78b4c225a52af31012aff`
used TextGenHub v3.3.4 and an existing dedicated conversation. Installation
and local checks passed. The restarted engine exhausted its submission
budget before TextGenHub recorded a request. No fixture PR was created.
The temporary-outage injection and rollover were not reached. D5 remains
incomplete and v3.3.4 is **not qualified** for unattended operation.

See the [machine-readable evidence](evidence/d5-windows-20261225.json) and
[fixture baseline](https://github.com/leweex95/dev-orchestrator-d5-qualification-20261225/actions/runs/50628655071).
The sanitized execution log is recorded in
[d5-windows-20261225.log](evidence/d5-windows-20261225.log). Full logs and
the registry remain private on the Windows host.

### Remaining blocker

The released transport returned `service_unavailable` with
`browser_operation_interrupted` before recording the request. Read-only
reconciliation confirmed the request ID was absent. The adapter retried
within its durable budget and paused after three attempts. The transport's
generic error obscures which browser operation failed.

For the next upstream investigation, record content-free operation stages
and exception classes around browser connection, profile verification,
addressed navigation, DOM snapshot and composer preparation. Preserve the
request journal and never click Send again after an uncertain click.
Reproduce on the authenticated Windows profile with a fresh disposable
fixture, then repeat the complete clean qualification. Do not treat the
earlier experimental live cycle as release qualification.

The fifth clean attempt at `d559a6a452f16125eb050d595bc417f8b54e4832`
attached to a previously completed dedicated conversation. TextGenHub returned
a service error before recording the new request. Read-only reconciliation
reported Request ID not found. The adapter now permits a bounded retry only
when the synchronous submission returned and the addressed TextGenHub journal
confirms the request is absent. A crash without the return marker remains
uncertain. The [fifth baseline](https://github.com/leweex95/dev-orchestrator-d5-qualification-20261224/actions/runs/50627848245)
passed. The failed run created no PRs and was not replayed.

### Transport investigation and v3.3.5

The authenticated Windows reproduction isolated two current ChatGPT UI changes.
The role-based textbox was accepted during preparation but omitted during
verification. The Send control exposed its accessible label without the
previous test ID. TextGenHub also needed browser input to update the editor.
The generic interruption could additionally hide a busy browser lock.

[TextGenHub PR #125](https://github.com/leweex95/textgenhub/pull/125) released
[v3.3.5](https://github.com/leweex95/textgenhub/releases/tag/v3.3.5).
The release shares composer selectors, uses browser input and journals
uncertainty immediately before the single click. Errors expose allowlisted
operation labels without prompt, response, URL or exception text. The adapter
surfaces the operation label and keeps uncertain submissions protected.

A previously interrupted request remained unresolved. Its dead lock was
archived using its registered owner, with replay prohibited. Its journal
remains on the Windows host. A separate fresh diagnostic conversation
submitted and completed successfully. Full qualification remains pending.

### Transcript hydration and v3.3.6

The clean qualification at ceac3bd1076b7f2699ab6562eba08a9c8729cfca
paused before submission. A content-free authenticated diagnostic found two
transcript turns both before and after composer preparation, with the assistant
turn initially empty and subsequently hydrated. The prompt matched the composer.
The pre-submit baseline check correctly refused the changed transcript.

[TextGenHub PR #126](https://github.com/leweex95/textgenhub/pull/126) and
[v3.3.6](https://github.com/leweex95/textgenhub/releases/tag/v3.3.6) add a
bounded wait for a complete, stable transcript before recording the baseline.
The immediate pre-submit check and durable uncertainty journal remain in force.
The interrupted journal is retained for audit and is not replayed.

The clean run at 7f5e97883cb1e2e728c9f4909cf91a4b6cf12b35 submitted
successfully and recovered after a process restart and injected outage.
Retrieval paused because the newly navigated page initially contained
unhydrated historical text. Read-only inspection later matched the exact
saved baseline. [PR #127](https://github.com/leweex95/textgenhub/pull/127)
released [TextGenHub v3.3.7](https://github.com/leweex95/textgenhub/releases/tag/v3.3.7),
which retries read-only snapshots for the saved baseline within a bounded
deadline. Changed history still fails verification.

The clean run at 2a1a6b3ba792a67951f84a5a53c2c9465053bd31
completed the first CI remediation and then paused on a subsequent submission.
The [fixture PR](https://github.com/leweex95/dev-orchestrator-d5-qualification-2026122604/pull/1)
remained open. Read-only inspection verified the displayed user turns against
their saved prompts and the historical assistant turns against saved responses.
The browser had re-rendered the historical transcript. The uncertain request
was retained without replay.

[PR #128](https://github.com/leweex95/textgenhub/pull/128) released
[TextGenHub v3.3.8](https://github.com/leweex95/textgenhub/releases/tag/v3.3.8).
It records ordered historical identities using the completed request journal.
Unrecognized turns retain strict raw hashes and changed content remains
unverified. Full qualification is still required.

The clean run at 053348b190f38897f4842d26c78b07c20b70c2b2
reached successful CI on the remediated
[fixture PR](https://github.com/leweex95/dev-orchestrator-d5-qualification-2026122605/pull/1).
Submission verification paused after the browser virtualized older,
untracked conversation turns. The saved request remained uncertain and
was not replayed. Read-only inspection verified the current user prompts
and completed assistant responses against the journal.

[PR #129](https://github.com/leweex95/textgenhub/pull/129) released
[TextGenHub v3.3.9](https://github.com/leweex95/textgenhub/releases/tag/v3.3.9).
Verification anchors the ordered suffix to the unique latest completed
journal pair. Missing, duplicate or changed anchors fail closed.

The clean run at 8f02876d0640d3d057213dd952d5c70984ff2025 paused
before the correction was clicked. The browser's rendered innerText inserted
a visual space in the correction prompt. A content-free diagnostic confirmed
that reconstructed DOM text matched the saved prompt digest.
[PR #133](https://github.com/leweex95/textgenhub/pull/133) released
[TextGenHub v3.4.1](https://github.com/leweex95/textgenhub/releases/tag/v3.4.1)
on the upstream 3.4 release line. The adapter still verifies the exact digest
before journaling uncertainty and clicking Send.

The clean run at b75c3099703a032e5b469af4d04726bb21298901
completed the controlled outage, restart and CI remediation on the
[fixture PR](https://github.com/leweex95/dev-orchestrator-d5-qualification-2026122607/pull/1).
The engine then attempted to discover a new PR head using the old pinned
head. The GitHub monitor correctly rejected the stale pin. Remediation now
discovers the current head through the unpinned PR selector, verifies its
identity and requires a different SHA before pinning the next dependency.

The clean Windows run at 77bd96822919d168d3c3c821b7149f85c6f42aad
used the released TextGenHub v3.4.1. It recovered from the injected outage
and process restart, remediated a failing
[CI run](https://github.com/leweex95/dev-orchestrator-d5-qualification-2026122609/actions/runs/50651701709),
verified the [successful CI run](https://github.com/leweex95/dev-orchestrator-d5-qualification-2026122609/actions/runs/50652103936),
and merged [PR 1](https://github.com/leweex95/dev-orchestrator-d5-qualification-2026122609/pull/1).
The [post-merge workflow](https://github.com/leweex95/dev-orchestrator-d5-qualification-2026122609/actions/runs/50652649495)
succeeded. A temporary browser interruption exhausted the qualification's
short retry budget while retrieving the post-merge response. Read-only
reconciliation later observed generation in progress. No request was replayed.
The qualification now allows a longer bounded outage recovery window and
preserves content-free diagnostic labels. A clean unattended run remains required.

The clean run at ec3a40c1fb485e2515322a3b7aeb12c2f1b0bc8e
recovered from restart and outage, and remediated the failing
[workflow](https://github.com/leweex95/dev-orchestrator-d5-qualification-2026122610/actions/runs/50654768138)
to a [successful workflow](https://github.com/leweex95/dev-orchestrator-d5-qualification-2026122610/actions/runs/50654954036).
It paused before merge on invalid GitHub evidence during head refresh.
A later read-only inspection verified the current head successfully.
Incomplete GitHub responses now permit bounded read-only retries. Invalid
evidence never produces a successful verification.

The clean run at 2095f2b7e61dddd8f65dbebc8eb946a929c63c06
merged [PR 1](https://github.com/leweex95/dev-orchestrator-d5-qualification-2026122611/pull/1)
and verified its [post-merge workflow](https://github.com/leweex95/dev-orchestrator-d5-qualification-2026122611/actions/runs/50656223652).
The agent also cited the merge SHA in a PR reference. The engine incorrectly
registered that SHA as a new PR head. It now recognizes the redundant reference
only when it matches the independently verified merged PR or merge commit.
Unrelated SHAs remain unverified. The qualification prompt also distinguishes
the evidence SHA from a PR head. Full qualification remains pending.

The clean run at 6b8b2c67fa29b41f96370969a6ef912e96fd30d1
completed [PR 1](https://github.com/leweex95/dev-orchestrator-d5-qualification-2026122612/pull/1)
and [PR 2](https://github.com/leweex95/dev-orchestrator-d5-qualification-2026122612/pull/2),
including [successor post-merge CI](https://github.com/leweex95/dev-orchestrator-d5-qualification-2026122612/actions/runs/50659575791).
The successor selected T2 and retained unique request identities. Final
acceptance paused because an obsolete task proposal referenced a criterion
just verified. The engine now discards fully satisfied proposals within the
verified milestone scope. A clean run on the correction is still required.

### Passed Windows qualification

The clean unattended run at
97ac6cc389ea5fcc3c6226b9cb321c03049ee394 passed using the released
TextGenHub v3.4.1. The machine-readable result is in
[d5-windows-acceptance.json](evidence/d5-windows-acceptance.json).
The run recovered from a controlled restart and injected temporary outage,
remediated a real failing CI run, verified both merges and post-merge
workflows, and continued T2 in a distinct successor conversation.
The transport recorded ten distinct request IDs, each submitted once.
The bootstrap request was also submitted once.

The qualification bridge applied the validated agent's literal fixture
instructions and merged only independently verified heads. The run required
no manual continuation prompts or source patches. Conversation rollover
was agent-requested. Private conversation identities and content remain on
the Windows host.
