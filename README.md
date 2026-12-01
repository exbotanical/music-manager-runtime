# music-manager-runtime

music-manager-runtime is the process runtime that file-managing command-line
programs share: errors, directories, logging, signals, subprocesses, locks,
progress, journaled transactions, configuration, external program checks, and
command-line scaffolding. The library never exits the process and never chooses
an exit code. Its functions raise subclasses of `AppError`, and each application
maps error classes to its own exit codes with `cli.ExitCodes`.

## Depending on it

An application declares the library as a PEP 508 direct reference to a release
tag:

```toml
[project]
dependencies = [
  "music-manager-runtime @ git+https://github.com/exbotanical/music-manager-runtime@v0.1.1",
]
```

The reference is part of the application's built metadata, so
`uv tool install git+https://github.com/exbotanical/<app>` and any other
standards-based installer install the tagged commit. A release tag is never moved.
To upgrade, change the tag and run `uv lock --upgrade-package music-manager-runtime`.

## Modules

| Module         | Purpose                                                                                                                                                 |
| -------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `errors`       | The `AppError` hierarchy, which carries no exit codes.                                                                                                  |
| `dirs`         | The XDG configuration, data, cache, state, and log directories of a program.                                                                            |
| `fs`           | SHA-256 digests, file stamps, atomic writes, and fsync helpers.                                                                                         |
| `scan`         | A folder scanner with ignore and skip patterns.                                                                                                         |
| `lock`         | A flock(2) lock, shared or exclusive, that excludes `filelock` on the same file.                                                                        |
| `logs`         | A rotating log file fed through a queue, with secret redaction and an optional one-line echo of each warning and error.                                 |
| `priority`     | CPU and I/O priority, and the worker count.                                                                                                             |
| `processes`    | Subprocesses in their own process groups, and tool resolution on a search path.                                                                         |
| `signals`      | Two-stage SIGINT and SIGTERM handling: the first signal drains, the second aborts.                                                                      |
| `progress`     | One progress protocol with heartbeat-line and Rich live views, and the console that prints results above a live view.                                   |
| `metrics`      | A recorder of task timings, spans, and resource usage.                                                                                                  |
| `actions`      | An action runner that performs actions or, in a dry run, prints their descriptions.                                                                     |
| `config`       | TOML loading and merging, validation error text, and shared settings models.                                                                            |
| `sqlite`       | A SQLite database in WAL mode with numbered migrations, shared by processes.                                                                            |
| `journal`      | A write-ahead log of fsynced JSON-lines records per unit of work.                                                                                       |
| `transaction`  | Journaled phases that leave each unit whole or absent after a crash, and their recovery.                                                                |
| `dependencies` | Version checks of external programs against declared ranges. An empty range accepts every version, and a version that cannot be read is then a warning. |
| `cli`          | The cyclopts application, the command runner, and the exit-code table.                                                                                  |
| `testing`      | Recorded command runners, fake tools, environment isolation, and lock holders.                                                                          |

## Development

The tools need uv, which installs the Python version that `.python-version`
names.

```bash
uv sync
uv run pre-commit install
scripts/check.bash
```

`scripts/check.bash` checks the lock file, formatting, lint, types, and import
contracts, then runs the tests with a branch coverage gate. GitHub Actions runs it
on each push to `master` and on each pull request against `master`.

`uv run pre-commit install` installs the git hooks of `.pre-commit-config.yaml`
once per clone. Before each commit, the hooks end each text file with one newline,
remove trailing whitespace, and run `uv lock`, `ruff check --fix`, `ruff format`,
`tombi format` and `tombi lint` on TOML files, `yamllint` on YAML files, `mdformat`
on Markdown files, and `lint-imports`; a hook that changes a file stops the commit
so that the change can be staged. The commit-msg hook rejects a message that breaks
the Conventional Commits rules of `@commitlint/config-conventional`, which
`[tool.commitizen]` in `pyproject.toml` encodes. A second GitHub Actions job runs
every hook on every file and, on a pull request that Dependabot did not open,
applies the commit-msg rules to each commit of the pull request.

Each week, Dependabot opens one pull request that updates the actions, the hook
revisions, the uv dependencies, and `uv.lock`. The `ruff-pre-commit` and
`commitizen` hook revisions name the versions of the `ruff==` and `commitizen==`
pins of the dev group, and the pull request moves a revision and its pin together
when both releases are published. The `uv-pre-commit` revision names the uv
version of each setup-uv step, which Dependabot does not update; a pull request
that moves that revision must set the same version in the workflows.

Pushing a tag such as `v0.1.2` starts the Release workflow. The workflow fails when
the tag differs from `v` followed by the version in `pyproject.toml`; otherwise it
builds the sdist and the wheel with `uv build` and creates a GitHub release of the
tag with both files attached. The release notes list the `feat`, `fix`, `refactor`,
and `perf` commits since the previous tag, as `cz changelog` groups them with the
settings of `[tool.commitizen]`. Nothing is published to PyPI.
