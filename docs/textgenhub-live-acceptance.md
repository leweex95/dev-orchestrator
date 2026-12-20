# D5 Windows live acceptance

This is the historical experimental run. The current released-build
qualification status and evidence are in [D5 Windows qualification](d5-qualification.md).

## Result

The live cycle completed using an experimental TextGenHub candidate and a
fixture-only GitHub tool bridge. Release qualification remains **open**.
The released TextGenHub version did not reliably verify submitted turns.
The candidate required transport corrections and operator recovery during
the run. Fully unattended operation with the qualified release is unproven.

The bridge applies literal fixture values selected by validated agent responses.
It performs GitHub writes and authorized merges after independent checks.
ChatGPT did not directly execute GitHub tools. The orchestrator selected the
next strategic task, persisted state across a controlled process restart and
continued in a successor conversation (generation 1). The final execution
reported complete with verified acceptance evidence.

## Live evidence

Windows, Python 3.13.9 and Node 22.15.1 were used. The orchestrator started
from D4 merge `9cee4c4a702fca6e6f438464d32cd58fe11b4ca3`, with working-tree
integration changes during testing. The live run did not test a single final
orchestrator commit. The PR CI tests the committed implementation separately.

The public [disposable fixture](https://github.com/leweex95/dev-orchestrator-d5-live-fixture)
started at `f7754a7412285a485dd78f4788dd85bf4aaa088e`.

| Stage | Commit | GitHub evidence |
| --- | --- | --- |
| Controlled failure, [PR #2](https://github.com/leweex95/dev-orchestrator-d5-live-fixture/pull/2) | `6eb97fa0ed4a6f87397b8e377f8180a2cc9f073e` | [Failed PR run](https://github.com/leweex95/dev-orchestrator-d5-live-fixture/actions/runs/50518694193) |
| Remediated PR #2 | `be461365e507f3c5b9994f23b479151334a24707` | [Successful PR run](https://github.com/leweex95/dev-orchestrator-d5-live-fixture/actions/runs/50518874800) |
| PR #2 merge | `9481368b8837aaceedddf0a95e0f3a67b431b58d` | [Post-merge run](https://github.com/leweex95/dev-orchestrator-d5-live-fixture/actions/runs/50519283233) |
| Next task, [PR #3](https://github.com/leweex95/dev-orchestrator-d5-live-fixture/pull/3) | `0e69065d3efe18b4c5b07fc87030b769f29da949` | [Successful PR run](https://github.com/leweex95/dev-orchestrator-d5-live-fixture/actions/runs/50521579566) |
| PR #3 merge | `4f1a728c83fb9e94a481cbd4f4dd8445b8ba5054` | [Post-merge run](https://github.com/leweex95/dev-orchestrator-d5-live-fixture/actions/runs/50521757284) |

GitHub independently confirmed both merges. The original private fixture
[run](https://github.com/leweex95/dev-orchestrator-d5-acceptance-20261219/actions/runs/50498009843)
was blocked by account billing restrictions. A separate
[GitHub probe](https://github.com/leweex95/dev-orchestrator-d5-live-fixture/pull/1)
validated the monitor before the conversational run.

## Recovery and qualification limits

TextGenHub v3.2.0 (`992224e780dfb2da87c2cf946df7a3f857869132`) reported
`turn_not_verified` on live prompts. Uncertain requests were retained and
never replayed. A newer source candidate
`a59a9548a0728db5d99e1d83f153f86339f39e6d` was exported to an isolated
local directory and modified for the successful cycle. These changes have
not been released or qualified upstream.

The candidate normalized UI-added trailing whitespace or a backslash and
Markdown links whose visible label exactly matched the URL. It compared
the resulting text with the original prompt digest. A read-only recovery
operation reconciled a unique new user turn against the saved conversation
and baseline before recording the rendered digest. It did not submit again.
The candidate's request-lifecycle.js SHA256 was
`f1286dc7e3feb93008c6c742110eaf5c9e862f0a6d3197e8ad5e05b3f4d984b8`.
The diagnostic-inclusive conversation_cli.js SHA256 was
`cf5e98dc2a591393352f29a3501bd089fd24a1760ce23650c80787581ad69429`.

During the live cycle the operator repaired the repeated-PR-head handling
and test handover instructions, reopened an exhausted correction budget,
and reconciled an uncertain correction. The engine resumed the saved
requests. This qualifies the observed recovery path only. No routine human
continuation prompts were sent, but the interventions mean unattended
qualification remains outstanding.

Before release, upstream the narrowly scoped rendering reconciliation,
test altered rendering, delayed hydration, unsent composer input and lost
acknowledgement, then qualify a tagged TextGenHub build on Windows. Require
the exact original prompt digest, conversation and baseline, plus a unique
matching new turn. An absent turn is insufficient evidence of non-submission.
Repeat the complete cycle from a clean fixture without recovery interventions
before declaring unattended acceptance.

## Reproduction

Use Python 3.13, Node 22.12 or newer, authenticated `gh`, and the persistent
TextGenHub conversation API. Install the qualified build when available.
The release above reproduces the verification defect. The adapter stores
handles and submission intents in SQLite and exposes raw responses to D1.
Keep the SQLite files, conversation URLs and TextGenHub registry private.
Set `TEXTGENHUB_CONVERSATIONS` to a private absolute path and reuse it across
restarts.

Use a dedicated authenticated profile and a fresh disposable repository with
a passing baseline, a `ci` check, and push and pull-request workflows.
Update the repository and workflow constants in `scripts/live_d5.py`.
The script refuses initialization when PRs already exist. The script can
write to GitHub and merge its fixture PRs.

Attach to an existing conversation with
`python scripts/live_d5.py --directory PRIVATE_DIR --session INDEX --conversation-url URL --steps 3`.
Restart with the same directory and registry, omitting `--conversation-url`.
A paused or uncertain request requires reconciliation before further action.
Do not start a new execution to replay it.

`scripts/live_github_probe.py` independently tests the GitHub monitor and
performs a controlled write and merge on its configured disposable fixture.
It requires explicit execution and authenticated write access. Use a fresh
fixture for the conversational run after the probe.
