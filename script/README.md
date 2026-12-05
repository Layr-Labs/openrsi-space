# Repository checks

`check.py` runs tests and validates a freshly built and installed wheel.
`check_installed.py` exercises that installed package without the source checkout.
`verify.py` drives an installed CLI end to end and keeps evidence in `.verify/`; see `.agents/skills/verify-openrsi-space/SKILL.md`.
Use `make check` or `make verify` from the root; temporary build files stay outside the repository.
