.PHONY: check

check:
	uv run --locked --group test python script/check.py
