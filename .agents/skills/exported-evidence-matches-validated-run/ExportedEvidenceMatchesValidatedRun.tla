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
    CheckComparesCount,              \* client/local_check.py:85-86 readiness rejects exchanges that differ from usage.model_requests
    \* The three rereads the code once had. bundle now reads each file once
    \* (client/local_evidence.py:98, 55), so check.py reads all three as FALSE.
    \* TRUE says what a reread would do, and check.py --prove sets each to
    \* TRUE to confirm that TLC still breaks the rule on it.
    BinaryFallbackRereadsTranscript, \* a binary run folder has usage/events.jsonl opened again after validation
    SeparateExportRereadsRecord,     \* a separate run folder has record.json opened again after validation
    SeparateExportRereadsTranscript, \* a separate run folder has usage/events.jsonl opened again after validation
    \* Environment assumptions, not code facts.
    Paths,                           \* which of the three kinds of run folder bundle may be given
    WriterMayReplace,                \* FALSE: nothing writes record.json or usage/events.jsonl while bundle runs
    ExportLeavesFolder               \* TRUE: in a separate run folder, record.json is a link to, or names, a record in another folder

\* The run folder, not the caller, is of one kind per call. The names are
\* those of the three paths bundle once took; it now reads every kind in
\* one pass (client/local_evidence.py:97-110, 51-94).
\*   default:  the transcript is UTF-8 text beside the record.
\*   binary:   the locale's text encoding is not UTF-8, or the transcript has
\*             a bare carriage return or a 192 MiB line. The pass reads bytes (:55).
\*   separate: record.json is a link into another folder, or itself names
\*             another record. _record resolves the link before it reads
\*             (client/local_check.py:36, 45), and bundle follows no name in
\*             the record it returns.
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
    path,              \* the kind of run folder this bundle call is given
    record,            \* generation record.json holds on disk
    transcript,        \* generation usage/events.jsonl holds on disk
    step,              \* where bundle is
    checkedRecord,     \* generation validation read from record.json, 0 before it reads
    checkedTranscript, \* generation validation read from usage/events.jsonl, 0 before it reads
    exportRecord,      \* generation whose record.json gave the document its runtime_revision, 0 before
    exportTranscript   \* generation whose events bundle put in the document, 0 before

vars == <<path, record, transcript, step, checkedRecord, checkedTranscript, exportRecord, exportTranscript>>

Steps == {"start", "recordChecked", "validated", "recordTaken", "transcriptTaken", "uploaded", "rejected"}

TypeOK ==
    /\ path \in Paths
    /\ record \in Gens /\ transcript \in Gens /\ step \in Steps
    /\ checkedRecord \in 0..Generations /\ checkedTranscript \in 0..Generations
    /\ exportRecord \in 0..Generations /\ exportTranscript \in 0..Generations

\* Any folder, including one an interrupted writer left mixed, of any kind.
Init ==
    /\ path \in Paths
    /\ record \in Gens /\ transcript \in Gens
    /\ step = "start"
    /\ checkedRecord = 0 /\ checkedTranscript = 0
    /\ exportRecord = 0 /\ exportTranscript = 0

(***************************************************************************)
(* Readiness validation, the same for every kind of run folder             *)
(***************************************************************************)

\* bundle -> _check_record_metadata -> _record(path, with_metadata=True):
\* client/local_evidence.py:98, client/local_check.py:97, 31-49. It reads
\* run.json if present, then record.json, each behind any link (:36, 45).
\* The checks at :98-137 and _check_usage (:75-80) look only at what it
\* read, and every generation passes them.
CheckReadRecord ==
    /\ step = "start"
    /\ checkedRecord' = record
    /\ step' = "recordChecked"
    /\ UNCHANGED <<path, record, transcript, checkedTranscript, exportRecord, exportTranscript>>

\* Validation reads usage/events.jsonl beside the record it read, once, as
\* bytes, and keeps this run's events (client/local_evidence.py:55-90, 70).
\* It then calls _check_calls on them (:91): validate_exchanges accepts
\* every generation, and the count check (client/local_check.py:85-86)
\* raises ValueError when the exchanges differ from usage.model_requests.
\* bundle stops with it: nothing is uploaded.
CheckReadTranscript ==
    /\ step = "recordChecked"
    /\ checkedTranscript' = transcript
    /\ IF CheckComparesCount /\ Exchanges(transcript) # Requests(checkedRecord)
          THEN step' = "rejected"
          ELSE step' = "validated"
    /\ UNCHANGED <<path, record, transcript, checkedRecord, exportRecord, exportTranscript>>

(***************************************************************************)
(* Export: the rest of bundle and attach (client/local_evidence.py)        *)
(***************************************************************************)

\* The document takes runtime_revision from `record` (:104), the record
\* validation read (:98). The code once ran _record a second time for a
\* separate run folder. That reread opens record.json again by path; when
\* the record names another record, it follows the name
\* (client/local_check.py:39-46) and returns a file validation never read,
\* which can hold any generation.
RecordSource ==
    IF path = "separate" /\ SeparateExportRereadsRecord
    THEN IF ExportLeavesFolder THEN Gens ELSE {record}
    ELSE {checkedRecord}

BundleTakeRecord ==
    /\ step = "validated"
    /\ exportRecord' \in RecordSource
    /\ step' = "recordTaken"
    /\ UNCHANGED <<path, record, transcript, checkedRecord, checkedTranscript, exportTranscript>>

\* The document exports the events validation read (:90, :94, :101, :109).
\* The code once opened usage/events.jsonl a second time for a binary or a
\* separate run folder and kept this run's events from that reread. For a
\* separate run folder it looked beside the record it had reread: when
\* record.json is a link into another folder, that is another folder's
\* transcript, which can hold any generation.
TranscriptSource ==
    IF path = "separate" /\ SeparateExportRereadsTranscript
    THEN IF ExportLeavesFolder THEN Gens ELSE {transcript}
    ELSE IF path = "binary" /\ BinaryFallbackRereadsTranscript THEN {transcript}
    ELSE {checkedTranscript}

BundleTakeTranscript ==
    /\ step = "recordTaken"
    /\ exportTranscript' \in TranscriptSource
    /\ step' = "transcriptTaken"
    /\ UNCHANGED <<path, record, transcript, checkedRecord, checkedTranscript, exportRecord>>

\* The size limit (:107-108) passes for every generation. A reread checked
\* only the shape of its events: 1-1000 complete exchanges with declared
\* models, which every generation has. Nothing compared their count with
\* usage.model_requests again. attach uploads the returned document under
\* its SHA-256 (:130-145).
Upload ==
    /\ step = "transcriptTaken"
    /\ Exchanges(exportTranscript) \in 1..1000
    /\ step' = "uploaded"
    /\ UNCHANGED <<path, record, transcript, checkedRecord, checkedTranscript, exportRecord, exportTranscript>>

(***************************************************************************)
(* Another process writing the run folder while bundle runs                *)
(***************************************************************************)

\* A writer puts the next generation of one file in place: Dungeness
\* settling late events, a sync tool, or the person copying a newer run
\* over the folder. A reader sees the file before or after a write, never a
\* mix: writers replace a file whole (write_json writes a temp file and
\* renames it, common.py:59-63), and a torn line makes json.loads raise.
ReplaceRecord ==
    /\ WriterMayReplace /\ step \notin {"uploaded", "rejected"} /\ record < Generations
    /\ record' = record + 1
    /\ UNCHANGED <<path, transcript, step, checkedRecord, checkedTranscript, exportRecord, exportTranscript>>

ReplaceTranscript ==
    /\ WriterMayReplace /\ step \notin {"uploaded", "rejected"} /\ transcript < Generations
    /\ transcript' = transcript + 1
    /\ UNCHANGED <<path, record, step, checkedRecord, checkedTranscript, exportRecord, exportTranscript>>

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
    step = "uploaded" =>
        /\ exportRecord = checkedRecord
        /\ exportTranscript = checkedTranscript
        /\ Exchanges(exportTranscript) = Requests(checkedRecord)

\* Reachability checks. Each one says a case never happens, so TLC must
\* find each one broken. One that holds means the model cannot reach the
\* states the rule is about, and a pass would mean nothing (UNREACHABLE).
\* Evidence is uploaded for each kind of run folder.
ReachNoDefaultUpload  == ~(step = "uploaded" /\ path = "default")
ReachNoBinaryUpload   == ~(step = "uploaded" /\ path = "binary")
ReachNoSeparateUpload == ~(step = "uploaded" /\ path = "separate")
\* Readiness rejects a folder whose transcript does not match its request count.
ReachNoMismatchRejected == step # "rejected"
\* Evidence is uploaded after a writer replaced a run file that validation had read.
ReachNoUploadAfterReplace ==
    ~(step = "uploaded" /\ <<record, transcript>> # <<checkedRecord, checkedTranscript>>)
=============================================================================
