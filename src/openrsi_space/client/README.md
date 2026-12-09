# Client

`transport.py` owns bounded HTTP and Yukon login sessions; `evaluations.py` owns
submission, polling and cancellation; `state.py` preserves retry IDs;
`catalog.py` handles public discovery and downloads. `configuration.py`,
`local_check.py` and `local_evidence.py` resolve local evaluation inputs and
export private readiness transcripts. `funding.py`, `model_preflight.py`,
`build_policy.py` and `source_limits.py` run pre-submission allowance, builder
and archive checks; `yukon_publication.py` tracks optional receipt publication
intent and recovery. Pure schema and accounting validation belongs in
`contracts/`.
