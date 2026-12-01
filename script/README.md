# Repository checks

`check.py` runs tests and validates a freshly built and installed wheel.
`check_installed.py` exercises that installed package without the source checkout.
Use `make check` from the root; temporary build files stay outside the repository.

Dev operators: [signed problem package publishing](https://github.com/Layr-Labs/openrsi-problems/blob/main/docs/publishing.md)
uses a separate key and static catalog; it does not change the funded remote-run workflow.
