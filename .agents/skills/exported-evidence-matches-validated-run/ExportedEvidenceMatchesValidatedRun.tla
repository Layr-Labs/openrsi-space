---- MODULE ExportedEvidenceMatchesValidatedRun ----
(***************************************************************************)
(* `remote submit` with local evidence: attach calls bundle, which checks  *)
(* one ended local run for readiness and exports its private transcript.   *)
(*                                                                         *)
(* Promise: the exported transcript is the exact generation of the run's   *)
(* files whose request count and run bindings passed readiness validation. *)
(*                                                                         *)
(* Each action is one indivisible step in the code and cites it. Paths are *)
(* under src/openrsi_space/; line numbers are at the sync commit in        *)
(* SKILL.md.                                                               *)
(***************************************************************************)
EXTENDS Naturals

CONSTANTS
    Generations,             \* whole versions of each run file a writer can produce in turn
    \* Code facts. check.py reads each one from the code; see SKILL.md.
    BundleValidatesFirst,    \* client/local_evidence.py:19 bundle calls validate_record before it reads a run file
    CheckComparesCount,      \* client/local_check.py:80-82 readiness rejects exchanges that differ from usage.model_requests
    BundleRereadsRecord,     \* client/local_evidence.py:20 bundle reopens record.json by path after validation
    BundleRereadsTranscript, \* client/local_evidence.py:23 bundle reopens usage/events.jsonl by path after validation
    \* Environment assumption, not a code fact.
    WriterMayReplace         \* FALSE: nothing writes record.json or usage/events.jsonl while bundle runs

ASSUME Generations \in Nat \ {0}
ASSUME {BundleValidatesFirst, CheckComparesCount, BundleRereadsRecord,
        BundleRereadsTranscript, WriterMayReplace} \subseteq BOOLEAN
\* A bundle that exports what validate_record read has to call it first.
\* Without the call there is no validated generation to export, Upload can
\* never happen, and the rule would hold only because nothing is uploaded.
ASSUME (~BundleRereadsRecord \/ ~BundleRereadsTranscript) => BundleValidatesFirst

(* Generation g of record.json has data.usage.model_requests = g and       *)
(* repository commit g. Generation g of usage/events.jsonl holds g         *)
(* complete exchanges for the same run_id. Each generation alone passes    *)
(* every readiness check; a folder that mixes two has a request count its  *)
(* transcript does not match.                                              *)
Gens         == 1..Generations
Requests(g)  == g   \* record.json data.usage.model_requests
Exchanges(g) == g   \* complete model exchanges for the run_id in usage/events.jsonl

VARIABLES
    record,            \* generation record.json holds on disk
    transcript,        \* generation usage/events.jsonl holds on disk
    pc,                \* where bundle is
    checkedRecord,     \* generation validate_record read from record.json, 0 before it reads
    checkedTranscript, \* generation check_recorded_calls read from usage/events.jsonl, 0 before it reads
    passed,            \* validate_record returned {'status': 'passed', ...}
    exportRecord,      \* generation whose record.json gave the document its runtime_revision, 0 before
    exportTranscript   \* generation whose events bundle put in the document, 0 before

vars == <<record, transcript, pc, checkedRecord, checkedTranscript, passed, exportRecord, exportTranscript>>

Steps == {"start", "recordChecked", "validated", "recordReread", "transcriptReread", "uploaded", "rejected"}

TypeOK ==
    /\ record \in Gens /\ transcript \in Gens /\ pc \in Steps
    /\ checkedRecord \in 0..Generations /\ checkedTranscript \in 0..Generations
    /\ passed \in BOOLEAN
    /\ exportRecord \in 0..Generations /\ exportTranscript \in 0..Generations

\* Any folder, including one an interrupted writer left mixed.
Init ==
    /\ record \in Gens /\ transcript \in Gens
    /\ pc = "start"
    /\ checkedRecord = 0 /\ checkedTranscript = 0 /\ passed = FALSE
    /\ exportRecord = 0 /\ exportTranscript = 0

(***************************************************************************)
(* Readiness validation: bundle -> validate_record (client/local_check.py) *)
(***************************************************************************)

\* validate_record -> _record(path, with_metadata=True): client/local_check.py:87, 31-48.
\* It reads run.json if present, then record.json. The checks at :88-127
\* look only at what it read, and every generation passes them.
CheckReadRecord ==
    /\ pc = "start" /\ BundleValidatesFirst
    /\ checkedRecord' = record
    /\ pc' = "recordChecked"
    /\ UNCHANGED <<record, transcript, checkedTranscript, passed, exportRecord, exportTranscript>>

\* check_recorded_calls (client/local_check.py:128, 74-83) -> recorded_events
\* opens usage/events.jsonl beside the record it read (:55) and keeps this
\* run's events. validate_exchanges accepts every generation. The count
\* check (:81-82) raises ValueError when the exchanges differ from
\* usage.model_requests, and bundle stops with it: nothing is uploaded.
CheckReadTranscript ==
    /\ pc = "recordChecked"
    /\ checkedTranscript' = transcript
    /\ IF CheckComparesCount /\ Exchanges(transcript) # Requests(checkedRecord)
          THEN /\ pc' = "rejected" /\ UNCHANGED passed
          ELSE /\ pc' = "validated" /\ passed' = TRUE
    /\ UNCHANGED <<record, transcript, checkedRecord, exportRecord, exportTranscript>>

(***************************************************************************)
(* Export: the rest of bundle and attach (client/local_evidence.py)        *)
(***************************************************************************)

\* record_path, record = _record(Path(check['record_path'])): client/local_evidence.py:20,
\* the same record.json validate_record read (client/local_check.py:132).
\* The document takes runtime_revision from it (:47). With the fix, bundle
\* keeps the record validate_record read.
BundleReadRecord ==
    /\ \/ pc = "validated"
       \/ pc = "start" /\ ~BundleValidatesFirst
    /\ exportRecord' = IF BundleRereadsRecord THEN record ELSE checkedRecord
    /\ pc' = "recordReread"
    /\ UNCHANGED <<record, transcript, checkedRecord, checkedTranscript, passed, exportTranscript>>

\* bundle opens record_path.parent / 'usage/events.jsonl' (client/local_evidence.py:23-44)
\* and keeps events whose run_id is check['run_id'] (:28). Every generation
\* here has that run_id. With the fix, bundle keeps the events
\* validate_record read.
BundleReadTranscript ==
    /\ pc = "recordReread"
    /\ exportTranscript' = IF BundleRereadsTranscript THEN transcript ELSE checkedTranscript
    /\ pc' = "transcriptReread"
    /\ UNCHANGED <<record, transcript, checkedRecord, checkedTranscript, passed, exportRecord>>

\* validate_exchanges(events, check['models']) and the size limit
\* (client/local_evidence.py:49-53) check only the shape of the events:
\* 1-1000 complete exchanges with declared models, which every generation
\* has. Nothing compares their count with usage.model_requests. attach
\* uploads the returned document under digest(document) (:73-100).
Upload ==
    /\ pc = "transcriptReread"
    /\ Exchanges(exportTranscript) \in 1..1000
    /\ pc' = "uploaded"
    /\ UNCHANGED <<record, transcript, checkedRecord, checkedTranscript, passed, exportRecord, exportTranscript>>

(***************************************************************************)
(* Another process writing the run folder while bundle runs                *)
(***************************************************************************)

\* A writer puts the next generation of one file in place: Dungeness
\* settling late events, a sync tool, or the person copying a newer run
\* over the folder. A reader sees the file before or after a write, never a
\* mix: writers replace a file whole (write_json writes a temp file and
\* renames it, common.py:57-61), and a torn line makes json.loads raise.
ReplaceRecord ==
    /\ WriterMayReplace /\ pc \notin {"uploaded", "rejected"} /\ record < Generations
    /\ record' = record + 1
    /\ UNCHANGED <<transcript, pc, checkedRecord, checkedTranscript, passed, exportRecord, exportTranscript>>

ReplaceTranscript ==
    /\ WriterMayReplace /\ pc \notin {"uploaded", "rejected"} /\ transcript < Generations
    /\ transcript' = transcript + 1
    /\ UNCHANGED <<record, pc, checkedRecord, checkedTranscript, passed, exportRecord, exportTranscript>>

Next ==
    \/ CheckReadRecord \/ CheckReadTranscript
    \/ BundleReadRecord \/ BundleReadTranscript \/ Upload
    \/ ReplaceRecord \/ ReplaceTranscript

Spec == Init /\ [][Next]_vars

(***************************************************************************)
(* Rule                                                                    *)
(***************************************************************************)

\* The promise: attach uploads the record and transcript generation that
\* passed readiness validation, so its exchange count is the request count
\* validate_record accepted and its runtime revision comes from that record.
ExportMatchesCheckedFiles ==
    pc = "uploaded" =>
        /\ passed
        /\ exportRecord = checkedRecord
        /\ exportTranscript = checkedTranscript
        /\ Exchanges(exportTranscript) = Requests(checkedRecord)

\* Reachability guards. Each one must FAIL, or the model cannot reach the
\* states the rule is about and a pass would mean nothing.
\* Evidence is uploaded.
ReachNoUpload == pc # "uploaded"
\* Readiness rejects a folder whose transcript does not match its request count.
ReachNoMismatchRejected == pc # "rejected"
\* Evidence is uploaded after a writer replaced a run file that validation had read.
ReachNoUploadAfterReplace ==
    ~(pc = "uploaded" /\ <<record, transcript>> # <<checkedRecord, checkedTranscript>>)
=============================================================================
