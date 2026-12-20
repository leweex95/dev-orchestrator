# D6 authorized development execution

The production TextGenHub adapter can optionally propose a unified patch. The
orchestrator applies it in a private local checkout, runs configured checks,
and creates a GitHub PR. It only merges a PR it recorded creating, after the
engine verifies CI and the project's merge policy permits it. GitHub required
checks and branch protection still apply.

Execution is disabled unless `development_config` is set in the adapter
configuration. Use a private absolute path for both the configuration and its
directory. Never commit credentials, private source, or transport ledgers.

The development configuration has this shape. Replace every placeholder with
an explicitly authorized outstanding task and its actual verification commands.
The example grants no real repository access.

```json
{
  "directory": "C:/private/d6/development",
  "grants": [{
    "execution_id": "PROJECT",
    "task_id": "TASK",
    "authorization": {
      "repository": "OWNER/REPO",
      "base": "main",
      "paths": ["src/module.py", "tests/test_module.py"],
      "context_files": ["src/module.py", "tests/test_module.py"],
      "checks": [["python", "-m", "pytest", "tests/test_module.py"]]
    }
  }]
}
```

Declare the repository in the project registration, set its required check
names in `github.required_pr_checks`, and enable the engine's merge policy
only where merges are authorized. Supply only source files permitted for
transmission to the configured ChatGPT session. Context files must be existing
UTF-8 files within the authorized paths. The executor runs the configured
commands locally without a shell. Use trusted commands and an appropriately
isolated host.

Keep grants aligned with the target's controlling roadmap and existing PRs.
Remove a grant when its task is complete. A retry reuses the stored outgoing
prompt and deterministic branch. Interrupted checkouts remain in the private
directory for inspection. Recovery checks the remote tree before reusing a
pushed branch. Merge requires the exact verified head and passing named checks.

The synthetic transport preflight and deterministic tests do not establish live
qualification. Eight-hour qualification remains pending until actual authorized
development, independent GitHub verification, and all qualification thresholds
pass.
