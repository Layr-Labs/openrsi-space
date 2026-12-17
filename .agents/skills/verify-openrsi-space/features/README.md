# openrsi-space verification map

The maintained index of what a solver can do with `openrsi-space` and how `make verify` proves it. Read [the skill](../SKILL.md) first; every recipe starts from its scratch install and empty `--state` directory.

## Features

| Feature | User entry points | Driven by | Proof | Not driven |
|---|---|---|---|---|
| Install and version | `pip install` of the wheel, `openrsi-space --version`, `--help` | `repository_checks`, `install`, `local_cli` | Version equals `pyproject.toml`; the package imports from site-packages | Installs from an sdist on other platforms |
| Problems and papers | `problem list`, offline paper preparation | `local_cli`, `installed_wheel` | `ecdsa.fail` listed; eight papers prepared with downloads forbidden | `problem show`, `sync`, `pull`, `current`, `clone`, `setup`, `check` |
| Journey | `journey status [--json]`, `journey list [--json]` | `local_cli` | `no_records` and an empty station; no state directory created | Cards for saved local or remote runs |
| Harness authoring | `harness create ID --executable --output DIR`, `harness build DIR` | `local_cli`, `harness_build` | Starter files exist; the printed build record equals the saved one | Real Docker builds, `harness smoke`, `create --from`, `search`, `inspect`, `download` |
| Public remote policy | `remote funding-policy`, `remote build-policy`, `remote limits [DIR]` | `remote_policies` | Printed policy equals the served one; three requests without credentials | A real evaluator over HTTPS |
| Local evidence export | `remote submit --local-run PATH` builds the evidence it uploads from a local run folder | `evidence_export` | Two export tests pass on the installed package: each run file is opened once and the export equals the log validation read | The `remote submit` command itself; linked and renamed records, which only `repository_checks` tests from `src/` |
| Local runs | `local run DIR` | Not driven | None | Needs Docker and a model account |
| Local OpenAI OAuth login | `local login-openai --account LABEL`, `local run DIR --problem-dir PATH --openai-oauth LABEL` | `openai_oauth` | Loopback callback and signed synthetic identity, private account selection and rotation, credential-free prepare, and access-only staging for a stand-in Dungeness process | Real browser, OpenAI account or model, Docker, and gateway container isolation |
| Remote evaluation | `remote submit`, `status`, `wait`, `cancel`, `logs`, `diagnostics`, `artifacts`, `download`, `sharing`, `publish`, `publication`, `funding` | Not driven | None | Needs a Yukon login and a real evaluator |
| Yukon bridge | `yukon-setup`, `yukon-run`, `yukon-submit`, `yukon-bind` | Not driven | None | Needs a Yukon checkout and login |

## Conventions

- Treat every command as literal; run it through `make verify`, not from the source tree.
- A feature marked "Not driven" is unverified by this loop. Do not report it as verified through another path.
- A change to a driven command updates its row here and its step in `script/verify.py` in the same pull request.
