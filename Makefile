.PHONY: check verify verify-doctor

check:
	uv run --locked --group test python script/check.py

verify-doctor:
	uv run --locked --group test python script/verify.py --doctor

verify:
	uv run --locked --group test python script/verify.py $(if $(filter 1,$(PROVE)),--prove)
