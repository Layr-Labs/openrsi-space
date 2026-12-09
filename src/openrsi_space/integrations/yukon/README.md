# Yukon integration

`authentication.py` establishes workflow identity and problem setup; `receipts.py`
retrieves and checks retained results; `submission.py` invokes Yukon and registers
the execution binding; `publication_transport.py` performs bounded receipt-only
Yukon uploads without storing credentials. Receipt retrieval never starts a new
paid evaluation.
