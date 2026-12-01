# Attested runs: submit before unlocking

Choosing **Run and send to OpenRSI** registers the attempt and authorizes automatic
submission of encrypted results, execution attestation and the exact harness
source. The report, intermediate evaluation history and exported workspace stay
encrypted locally until the verifier accepts the submission.

If submission fails or its response is lost, the **Mac verification** page keeps the
run locked and offers a retry using the same retained bytes. This does not start
another VM. Archiving a local card does not remove its registered remote attempt.
Local experiments keep their existing private, readable result workflow.

The manager requires `sealed-results-v1` from the Enchantment host. The host also
requires a newly approved VM whose recipient matches the verifier challenge.
Old hosts or runtimes fail before execution rather than silently exposing
plaintext results. The existing Mac app and Docker extractor remain usable.

Deploy this together with the matching Enchantment and verifier changes. Runtime
build, image approval and an end-to-end Echo 42 qualification are required before
users can use this workflow; updating the HTML alone is insufficient.
