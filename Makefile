.PHONY: check check-dashboard check-workbench check-workbench-docker verify

check: check-dashboard
	uv run --locked --extra mac python script/check.py

check-dashboard:
	node --test tools/local-dashboard/test-*.cjs

check-workbench: check
	node --test tools/local-dashboard/verify-workbench.cjs

check-workbench-docker:
	node tools/local-dashboard/verify-echo42.cjs

ifneq ($(filter verify,$(MAKECMDGOALS)),)
# Make removes its active file target even when an interrupt reaches only Make.
verify_stamp := .verify/make-$(shell echo $$PPID)
.PHONY: verify-start
verify: $(verify_stamp)
$(verify_stamp): verify-start
	@mkdir -p .verify && : > "$@" && exec python3 -B script/verify-workspace.py --prove-mode="$$PROVE" --stamp "$@"
endif

.PHONY: golden
golden:
	@python3 -B script/golden/golden.py
