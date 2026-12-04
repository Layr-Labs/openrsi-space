---- MODULE ExportedEvidenceMatchesValidatedRun ----
(***************************************************************************)
(* `remote submit` with local evidence: attach calls bundle, which checks  *)
(* one ended local run for readiness and exports its private transcript.   *)
(*                                                                         *)
(* Promise: the exported transcript is the exact generation of the run's   *)
(* files whose request count and run bindings passed readiness validation. *)
(*                                                                         *)
(* Each action is one indivisible step in the code and cites it. Paths are *)
(* under src/openrsi_space/; line numbers are for the file contents pinned *)
(* in check.py.                                                            *)
(***************************************************************************)
EXTENDS Naturals

CONSTANTS
    Generations,                     \* whole versions of each run file a writer can produce in turn
    \* Code facts. check.py reads each one from the code; see SKILL.md.
    CheckComparesCount,              \* client/local_check.py:83-84 readiness rejects exchanges that differ from usage.model_requests
    BinaryFallbackRereadsTranscript, \* client/local_evidence.py:104 the binary fallback opens usage/events.jsonl again after validation
    SeparateExportRereadsRecord,     \* client/local_evidence.py:121 the separate export opens record.json again after validation
    SeparateExportRereadsTranscript, \* client/local_evidence.py:122 the separate export opens usage/events.jsonl again after validation
    \* Environment assumptions, not code facts.
    Paths,                           \* which of bundle's three paths the run folder may take
    WriterMayReplace,                \* FALSE: nothing writes record.json or usage/events.jsonl while bundle runs
    ExportLeavesFolder               \* TRUE: on the separate path, record.json is a link to, or names, a record in another folder

\* bundle takes one path per call, chosen by the run folder, not by the caller.
\*   default:  the transcript is UTF-8 text beside the record (client/local_evidence.py:124, 54-110).
\*   binary:   the locale's text encoding is not UTF-8, or the text has a bare
\*             carriage return or a 192 MiB line (:59-67, 102-106).
\*   separate: record.json is a link into another folder, or itself names
\*             another record (:117-122).
AllPaths == {"default", "binary", "separate"}

ASSUME Generations \in Nat \ {0}
ASSUME {CheckComparesCount, BinaryFallbackRereadsTranscript, SeparateExportRereadsRecord,
        SeparateExportRereadsTranscript, WriterMayReplace, ExportLeavesFolder} \subseteq BOOLEAN
ASSUME Paths \subseteq AllPaths /\ Paths # {}

(* Generation g of record.json has data.usage.model_requests = g and       *)
(* repository commit g. Generation g of usage/events.jsonl holds g         *)
(* complete exchanges for the same run_id. Each generation alone passes    *)
(* every readiness check; a folder that mixes two has a request count its  *)
(* transcript does not match.                                              *)
Gens         == 1..Generations
Requests(g)  == g   \* record.json data.usage.model_requests
Exchanges(g) == g   \* complete model exchanges for the run_id in usage/events.jsonl

VARIABLES
    path,              \* the path this bundle call takes
    record,            \* generation record.json holds on disk
    transcript,        \* generation usage/events.jsonl holds on disk
    pc,                \* where bundle is
    checkedRecord,     \* generation validation read from record.json, 0 before it reads
    checkedTranscript, \* generation validation read from usage/events.jsonl, 0 before it reads
    passed,            \* the request count check passed
    exportRecord,      \* generation whose record.json gave the document its runtime_revision, 0 before
    exportTranscript   \* generation whose events bundle put in the document, 0 before

vars == <<path, record, transcript, pc, checkedRecord, checkedTranscript, passed, exportRecord, exportTranscript>>

Steps == {"start", "recordChecked", "validated", "recordTaken", "transcriptTaken", "uploaded", "rejected"}

TypeOK ==
    /\ path \in Paths
    /\ record \in Gens /\ transcript \in Gens /\ pc \in Steps
    /\ checkedRecord \in 0..Generations /\ checkedTranscript \in 0..Generations
    /\ passed \in BOOLEAN
    /\ exportRecord \in 0..Generations /\ exportTranscript \in 0..Generations

\* Any folder, including one an interrupted writer left mixed, on any path.
Init ==
    /\ path \in Paths
    /\ record \in Gens /\ transcript \in Gens
    /\ pc = "start"
    /\ checkedRecord = 0 /\ checkedTranscript = 0 /\ passed = FALSE
    /\ exportRecord = 0 /\ exportTranscript = 0

(***************************************************************************)
(* Readiness validation, the same on every path                            *)
(***************************************************************************)

\* bundle -> _check_record_metadata -> _record(path, with_metadata=True):
\* client/local_evidence.py:114, client/local_check.py:95, 31-47. It reads
\* run.json if present, then record.json. The checks at :96-135 and
\* _check_usage (:73-78) look only at what it read, and every generation
\* passes them.
CheckReadRecord ==
    /\ pc = "start"
    /\ checkedRecord' = record
    /\ pc' = "recordChecked"
    /\ UNCHANGED <<path, record, transcript, checkedTranscript, passed, exportRecord, exportTranscript>>

\* Validation reads usage/events.jsonl beside the record it read and keeps
\* this run's events. The default path reads it as text, once
\* (client/local_evidence.py:58-95). The binary fallback and the separate
\* export call check_recorded_calls (:103, :120), which reads it as bytes
\* (recorded_events, client/local_check.py:54-67). Every path then calls
\* _check_calls (client/local_evidence.py:107, client/local_check.py:90):
\* validate_exchanges accepts every generation, and the count check
\* (client/local_check.py:83-84) raises ValueError when the exchanges differ
\* from usage.model_requests. bundle stops with it: nothing is uploaded.
CheckReadTranscript ==
    /\ pc = "recordChecked"
    /\ checkedTranscript' = transcript
    /\ IF CheckComparesCount /\ Exchanges(transcript) # Requests(checkedRecord)
          THEN /\ pc' = "rejected" /\ UNCHANGED passed
          ELSE /\ pc' = "validated" /\ passed' = TRUE
    /\ UNCHANGED <<path, record, transcript, checkedRecord, exportRecord, exportTranscript>>

(***************************************************************************)
(* Export: the rest of bundle and attach (client/local_evidence.py)        *)
(***************************************************************************)

\* The document takes runtime_revision from `record` (:127). On the default
\* path and the binary fallback that is the record validation read. The
\* separate export first runs export_path, record = _record(record_path)
\* (:121), which opens record.json again by path. When that record names
\* another record, _record follows the name (client/local_check.py:37-44)
\* and returns a file validation never read, which can hold any generation.
RecordSource ==
    IF path = "separate" /\ SeparateExportRereadsRecord
    THEN IF ExportLeavesFolder THEN Gens ELSE {record}
    ELSE {checkedRecord}

BundleTakeRecord ==
    /\ pc = "validated"
    /\ exportRecord' \in RecordSource
    /\ pc' = "recordTaken"
    /\ UNCHANGED <<path, record, transcript, checkedRecord, checkedTranscript, passed, exportTranscript>>

\* The default path exports the events validation read (:95, :110). The
\* binary fallback and the separate export call _read_export_events (:104,
\* :122), which opens usage/events.jsonl again (:39) and keeps this run's
\* events (:44). The separate export looks beside the record it reread: when
\* record.json is a link into another folder, that is another folder's
\* transcript, which can hold any generation.
TranscriptSource ==
    IF path = "separate" /\ SeparateExportRereadsTranscript
    THEN IF ExportLeavesFolder THEN Gens ELSE {transcript}
    ELSE IF path = "binary" /\ BinaryFallbackRereadsTranscript THEN {transcript}
    ELSE {checkedTranscript}

BundleTakeTranscript ==
    /\ pc = "recordTaken"
    /\ exportTranscript' \in TranscriptSource
    /\ pc' = "transcriptTaken"
    /\ UNCHANGED <<path, record, transcript, checkedRecord, checkedTranscript, passed, exportRecord>>

\* After a reread, validate_exchanges (:105, :129-130) and the size limit
\* (:132-133) check only the shape of the events: 1-1000 complete exchanges
\* with declared models, which every generation has. Nothing compares their
\* count with usage.model_requests again. attach uploads the returned
\* document under its SHA-256 (:155-170).
Upload ==
    /\ pc = "transcriptTaken"
    /\ Exchanges(exportTranscript) \in 1..1000
    /\ pc' = "uploaded"
    /\ UNCHANGED <<path, record, transcript, checkedRecord, checkedTranscript, passed, exportRecord, exportTranscript>>

(***************************************************************************)
(* Another process writing the run folder while bundle runs                *)
(***************************************************************************)

\* A writer puts the next generation of one file in place: Dungeness
\* settling late events, a sync tool, or the person copying a newer run
\* over the folder. A reader sees the file before or after a write, never a
\* mix: writers replace a file whole (write_json writes a temp file and
\* renames it, common.py:59-63), and a torn line makes json.loads raise.
ReplaceRecord ==
    /\ WriterMayReplace /\ pc \notin {"uploaded", "rejected"} /\ record < Generations
    /\ record' = record + 1
    /\ UNCHANGED <<path, transcript, pc, checkedRecord, checkedTranscript, passed, exportRecord, exportTranscript>>

ReplaceTranscript ==
    /\ WriterMayReplace /\ pc \notin {"uploaded", "rejected"} /\ transcript < Generations
    /\ transcript' = transcript + 1
    /\ UNCHANGED <<path, record, pc, checkedRecord, checkedTranscript, passed, exportRecord, exportTranscript>>

Next ==
    \/ CheckReadRecord \/ CheckReadTranscript
    \/ BundleTakeRecord \/ BundleTakeTranscript \/ Upload
    \/ ReplaceRecord \/ ReplaceTranscript

Spec == Init /\ [][Next]_vars

(***************************************************************************)
(* Rule                                                                    *)
(***************************************************************************)

\* The promise: attach uploads the record and transcript generation that
\* passed readiness validation, so its exchange count is the request count
\* validation accepted and its runtime revision comes from that record.
ExportMatchesCheckedFiles ==
    pc = "uploaded" =>
        /\ passed
        /\ exportRecord = checkedRecord
        /\ exportTranscript = checkedTranscript
        /\ Exchanges(exportTranscript) = Requests(checkedRecord)

\* Reachability guards. Each one must FAIL, or the model cannot reach the
\* states the rule is about and a pass would mean nothing.
\* Evidence is uploaded on each path.
ReachNoDefaultUpload  == ~(pc = "uploaded" /\ path = "default")
ReachNoBinaryUpload   == ~(pc = "uploaded" /\ path = "binary")
ReachNoSeparateUpload == ~(pc = "uploaded" /\ path = "separate")
\* Readiness rejects a folder whose transcript does not match its request count.
ReachNoMismatchRejected == pc # "rejected"
\* Evidence is uploaded after a writer replaced a run file that validation had read.
ReachNoUploadAfterReplace ==
    ~(pc = "uploaded" /\ <<record, transcript>> # <<checkedRecord, checkedTranscript>>)
=============================================================================
