# Datum

A single-model agent for [Physical-Engineering’s Last Exam](https://www.kaggle.com/competitions/physical-engineerings-last-exam). It checks the first output it can locate, asks a fresh reader to challenge substantial work and leaves repairs to the original writer. Results are benchmark artifacts. They require engineering review before any real-world use.

## How it runs

1. [The server](serve.py) accepts an isolated [task session](https://github.com/google-research/ple/blob/5cf736f8b6e6f28eea71cae52de0c3bedaa88fa2/docs/protocol.md). [The model client](model.py) uses only the declared endpoint and keeps native model parts, signatures, tool results and token usage together.
2. [The writer](harness.py) gets the project brief, directory and available application servers. [The dispatcher](workspace.py) sends commands, file operations and application requests through the [task bridge](taskbridge.py). Adjacent file reads can overlap. Actions with possible side effects run in order. The writer can save notes and file paths for context compaction.
3. [Document evidence](evidence.py) retrieves source locations such as `loads.xlsx#Roof!6-12`, `basis.pdf#4` or `issue.zip::summary.csv#1-3`. [View](viewport.py) renders a page or crop. On a text PDF, `view(path="basis.pdf", page=4, find="span", occurrence=2)` shows the second distinct crop in PDF search order. Check the full label and marks in the image. A match can be part of a decimal. Scans need manual crops. The viewer renders ordinary PDF form appearances with JavaScript and XFA disabled. A field can be hidden, stale or missing an appearance. Check the saved value separately if it governs a decision. Cached spreadsheet values can be stale. When the reader encounters a separate Excel chart sheet, it reports the tab and continues to later worksheets if it can verify the chart reference. It reads no plotted values. Check the chart separately.
4. [Output detection](delivery.py) uses explicit file directives and checkpoint paths. For files inferred at startup up to 64 MiB it compares digests against the starting contents. At 30%, 60% and 84% of the time or turn budget, the writer can learn that a candidate is missing or unchanged. The digest stays private. A direct write in a different directory can trigger one location reminder when it shares a candidate filename. Staging files and aliases can cause false alarms. The harness never moves a file based on this hint.
5. [Readback](inspect_files.py) samples structure, such as ZIP contents, workbook formulas and caches, CSV dimensions, Python syntax and IFC entities. During work, a candidate name in an action can trigger up to four early probes, with the last reserved for an acknowledged write. A checkpoint alone can trigger one probe per location. A later direct write can trigger a new check even if the starter passed. The trial log records the first early probe and first observed file by model call number, with zero for no event. Numerical compliance, application state and design validity require separate verification.
6. If there is time after substantial work and the agent has candidate locations, [the reviewer](prompts.py) receives a fresh context and the original request. It can read files, inspect structure and view documents. It cannot execute arbitrary code or call applications. Its inspections stay separate from the writer's candidate paths. The writer checks findings, repairs supported defects and returns the final response. The previous draft survives an interrupted review.

Shell, Python and application actions can replace files without naming them.
Direct writes can also replace an earlier draft. When time and calls permit,
a separate [handoff check](harness.py) inspects supported files that changed
since the initial snapshot. It shares one reminder with the path check.
The controller can reuse an early pass only until the next potentially
state-changing action and only when the saved bytes still match. Internal
checks hash the full bytes they read. A sampled PDF or a report with no
room for another digest needs a fresh inspection. An edit after the last
read can still go undetected.

The final message names unresolved format checks even when the last
action left no time for a writer response. An early check or an explicit
`inspect_files` request can flag a file identified in the brief after
an acknowledged write. Reader inspections stay separate. A clear pass
on that file can retire the warning, including after a script repair.
An unresolved check describes earlier evidence. The current bytes may
have changed.

With over 20 seconds left, the handoff can recheck a known failure
even if the starting digest was unavailable. If the last answer leaves
too few calls for a repair but over a minute remains, a changed digest
on an earlier fully checked pass can still trigger a final inspection.
This requires a startup record. A fresh failure qualifies the answer
without another model call. A previous failure alone cannot trigger a
repair request. Disabled automatic checks, late path declarations,
missing digests, inconclusive reads and time limits can still leave a
revision unchecked. Each report covers at most 24 paths with a 16 KiB
response limit. Long entries can leave fewer paths visible. The inspector
declines to follow linked directories even when a path has a digest.

A workbook can pass every format check and still put a decision in
a price column. The [inspector](inspect_files.py) can point to a run of
at least three stored flags under a unit or currency heading when the
adjacent decision field is empty. Confirm the column labels and the
affected records against the governing source before editing. A checklist
may use those flags deliberately. This clue is available in ordinary
inspections and early feedback. It cannot send the writer back for
another turn at handoff, move cells or change the format verdict.
It covers simple, visible tables up to 10,000 rows
with explicit addresses and a single initial heading row. Merges, hidden
fields, gaps, unsupported labels and formulas can hide problems. A
number stored as 0 or 1 differs from a spreadsheet boolean.

For spreadsheet units and dates, try `evidence(paths=["bid.xlsx#Offer!2-5"], formats=true)`.
The label gives the workbook date system and the direct numeric cell
formats. In `numFmt={"B2":[164,"0.00%"],"B3":[10,null],"B4":null}`,
the first cell has an explicit code, the second has only an identifier
and the third has no usable direct style. Keep the original number for
calculations and check which representation the brief requires. Labels
do not resolve inherited formats, locale or formula freshness. A merged
or conditional range that can intersect the request suppresses the
format labels. Narrow the range or inspect the workbook XML and rendered
sheet. Optional labels support style parts up to 2 MiB, eight numeric
cells per row, 128 characters per code and 512 per JSON object.

For XLSX, search one cell at a time. A lookup such as `B2=0.25`
can match the address and stored value together. Search a cache by
its actual value. An address, a generated cache label or an empty
shared formula alone cannot support a review citation. Literal pipes
and backslashes inside a cell appear as `\u007c` and `\u005c`.
Use the original character for searches. For the exact text, cell type
or shared formula definition, inspect the worksheet XML.

If the writer completes a revised answer and its file check is
interrupted, Datum keeps that answer with an explicit warning.
It may still be wrong. Once another potentially state-changing tool
starts, the earlier, pre-repair summary becomes the fallback again
until another complete reply arrives. An interrupted repair involving
those tools identifies the attempted tools and up to twelve recent
acknowledged writes. A missing acknowledgement leaves the outcome
uncertain. Shell commands and application operations can change state
without producing an entry in the file list.

[Review references](review.py) distinguish file contents from format checks.
A finding needs an observation of a candidate and either a separate source
or an explicit requirement in the task. A reviewer can still read a saved
application reply or a file the writer tried to change. It cannot cite
that destination as an independent original. An application may echo a
proposed value. A lost acknowledgment can follow an actual write. This
rule can also exclude a genuine lookup or an unchanged original after a
refused write. Check a separate governing record or report the limitation.

The reviewer can clarify a missing reference or conflicting decision
once within its existing budget. A second verdict on its own line can
trigger that check, including a clearance naming the same output.
Ordinary mentions in prose and fenced examples are allowed. This
check can miss contradictory reasoning within one verdict.
A read lost from context must be repeated. An inconclusive
review leaves the draft alone. A reference identifies a file the reviewer
could see. It cannot establish whether a claim is true, a particular cell
was visible or that revision controlled the work. Path comparisons are
lexical. Copied data, aliases, symbolic links and changes made by a script
can evade these checks.

The [Word writer](word_writer.py) creates a DOCX from paragraphs and up to three levels of headings. It checks the text, stages the bytes in the task, and verifies the upload before [installing the document](zip_writer.py). It can fill an empty regular file or revise a draft whose bytes still match its last successful readback in this session. For templates, drawings and complex layouts, inspect the current document and use a project tool.

For an Excel workbook use a workbook library available in the task.
Protect the original template and reopen the result to verify types,
values and formulas. The [dispatcher](workspace.py) refuses an explicit
`.xlsx` destination for a text write, text edit or application receipt.
For a rejected receipt, the application call never starts. The remaining
commands, edits, writes, ZIP and application actions in that batch are
deferred. Earlier actions stand. Reads and notes can continue.
Check which operations ran before requesting any deferred work again.
This check looks only at the suffix. Shell commands, Python programs
and aliases can still overwrite a workbook. A fresh ZIP request can
package an old value if the writer skips the correction. Other
`write_file` paths besides Word and Excel receive the supplied UTF-8 text.

Word publication needs Python 3 in the task and hard links for new files. It checks the target immediately before replacement. Another process could still change the target between that check and installation. A lost reply can leave a new file on disk. The next Word write rechecks the uncertain draft against its upload. Inspect the document before proceeding. A successful replacement can omit important paragraphs if the supplied text was incomplete.

The tool maps LF, CRLF, CR, next line, line separator and paragraph
separator to paragraph boundaries. A leading `# `, `## ` or `### `
before a word or number requests a heading. For literal identifiers
that look like headings, create the document with project code.
Check the rendered pages whenever alignment or layout determines a value.

For ordinary IFC STEP assignments the inspector reads the complete file
within its 8 MiB per-file and 32 MiB combined budgets. Check an unknown
result with a project reader. Verify that the product links to its
representation and measure it in the project coordinate system. A count
alone cannot establish that the issued building has the intended footprint.

For requests mentioning ZIP or archive, [the packer](zip_writer.py) accepts an explicit staging root, member names and an output path in an existing directory. It reads regular files without following symbolic links, verifies the ordered names and SHA-256 of the stored bytes, then publishes the package. It keeps no source timestamps or permission metadata inside the ZIP. Use project code for custom metadata. The model still has to choose every required file and check its technical contents. After a forced interruption, inspect the target and any `.datum-` temporary files before retrying.

After packaging, a [writer reminder](delivery.py) can flag a later
text append to a staged file. With an external ZIP, an early check
must find a member with a directory, one matching prior write under
the project root and a size equal to the file size before the append.
The warning concerns the current output and appears at most once
while another writer call remains. No automatic rebuild follows.
Aliases and copies can still mislead. The check follows one ZIP,
forgets it on another command, edit or application attempt and can
miss overwrites and changes made before the first check.

The [text editor](edit_text.py) can replace a unique substring in an ordinary UTF-8 file up to 2 MiB. It checks Python syntax before installing a revised `.py` file. Successful parsing leaves program behavior and engineering correctness untested. A repair that might have changed project state marks the earlier summary as unverified until the writer finishes again.

The default ceiling is 320 model turns within the task deadline, including review and repair. The review uses at most 18 turns and 40% of remaining time. A compacted history preserves the task, retained notes and complete recent exchanges. Development controls in the entry's `env` include `DATUM_TURNS`, `DATUM_SECONDS`, `DATUM_CONTEXT`, `DATUM_WATCH=0` to omit baseline and budget checks, `DATUM_AUDIT=0` to omit automatic readback and `DATUM_REVIEW=0` to omit fresh review. A final file presence check applies independently.

The [provider client](model.py) allows at most two retries for a transient
failure in one turn. A stop signal interrupts either retry wait and blocks
new model requests. A response already in flight can still incur a charge.
If it arrives during shutdown, the controller records available usage and
skips its proposed actions. A complete text answer arriving at shutdown
can fill an empty summary or supply a revised answer during a delivery
recheck or repair. It carries an explicit warning that the handoff
remains unverified.

If a change was attempted after a delivery warning and no new answer
arrived, the controller marks the earlier summary as historical.
It drops the earlier path diagnostic, which could now be stale.
It lists up to 12 recent acknowledged writes during the recheck.
A command or application can still have changed a file without a
write receipt. Only a later check can confirm current contents.

For Gemini the writer uses only a complete candidate with a `STOP`
finish reason. An absent, null, empty or unspecified reason discards
all proposed tools. Reported usage counts toward the run and the
controller can request a replacement. With no reported usage, the
transport can retry within its existing limit. A positive blocked
rating on the prompt or candidate ends the phase, as does an unknown
finish reason. Calls from a blocked turn never reach the task.

The service reads the HTTP status before decoding the body. A damaged
overload response can still trigger a retry. A rejected request stays
rejected even if closing the connection fails. After a successful
read, a transport error on close alone cannot erase the response or
its usage. A read failure still discards all proposed actions, even
if the received bytes look like complete JSON. An interrupted 400 or
422 can still prompt a smaller request when a complete JSON error
identifies a context limit. Unreadable responses may cost tokens without
yielding metering. A custom buffered sampler can fail before it exposes
any HTTP status. In that case the client can only classify the transport
error.

At startup Datum infers up to 16 possible handoff paths. A direct
instruction like “Deliver fans.csv and orders.csv” can name both
files. It leaves the second location unresolved in “Deliver
out/fans.csv and orders.csv” because the directory could apply
to either or both. Independently named outputs take priority
when a list exceeds the limit. Conditions, quoted examples and
instructions embedded in documents can defeat these heuristics.
The writer should check the actual brief and record the correct
paths with the checkpoint tool.

Each checkpoint replaces the previous note. It retains up to one third
of the context setting in characters, bounded between 6,000 and 20,000.
The default keeps 20,000. Longer notes lose text from the middle. The
tool reports truncation so the writer can replace the note or reopen
the source. Optional candidate paths replace the previous list. Only
the first 24 distinct paths fit, and the tool reports any omission.
Omitting the paths argument leaves the list intact. Blank notes or
an explicit empty list clear their respective fields. Failed validation
leaves both fields intact. Split file inspections into groups of at most
24 distinct paths.

Shell and Python commands get up to 600 seconds and leave a response window of up to 45 seconds. Model calls can make up to two transport retries inside the deadline. A malformed or truncated generation can be replaced with feedback. A provider refusal ends that phase and any reported usage is counted. Timed-out requests can lack usage information. Report local agent time and token counts separately from measured billing.

After an import, missing-command or package installation failure, the writer gets a reminder about the offline readers. These readers run separately from task Python. Set `DATUM_RECOVERY=0` to withhold that reminder while recording the same trigger. Logs record hints shown or withheld and images returned without the file contents.

The [provider adapter](model.py) reads usage independently of the generated actions. Malformed function arguments invalidate the entire response before dispatch. A syntactically valid request may still fail inside a tool. The batch has no rollback mechanism, so the writer must verify current application state before it retries an operation.

The [shell help](workspace.py) gives an example of reading PDF text without
creating an extra file next to the source. If available, `pdftotext -layout file.pdf -`
uses the final dash to select [standard output](https://manpages.debian.org/trixie/poppler-utils/pdftotext.1.en.html#DESCRIPTION).
The harness also supplies a read-only PDF reader. Always inspect the actual
project directory before delivery. The shell runs the writer's command as
given and leaves any cleanup to the writer.

## Where work runs

The [task container](https://github.com/google-research/ple/blob/5cf736f8b6e6f28eea71cae52de0c3bedaa88fa2/kit/README.md#task)
runs the writer's shell commands, Python calculations and engineering
solvers. It also runs file inspections, exact text edits, packaging
and application calls. The evaluator handles all access to project
files and services.

The harness server prepares model requests and formats the results.
It [extracts passages](evidence.py) and [renders images](viewport.py)
from bytes read through the bridge. It [encodes new Word drafts](word_writer.py)
before uploading and verifying them. It keeps checkpoint notes
and candidate paths in session memory. It can search a cached tool
catalog and return the next page of an earlier application reply.
Neither operation refreshes the underlying application state.
The server has no engineering solver or provider-hosted execution tool.

## Reproduce

Use Docker, uv and the [pinned kit](https://github.com/google-research/ple/tree/5cf736f8b6e6f28eea71cae52de0c3bedaa88fa2)
with [Harbor 0.20.0, websockets and endpoint access](https://github.com/google-research/ple/blob/5cf736f8b6e6f28eea71cae52de0c3bedaa88fa2/eval/README.md).
Run commands from the kit directory. Set `ENTRY` to the absolute path of
a separate disposable checkout. Keep credentials and all runs private.

### Full sponsored development run

Use this sequence only with authorization for the model and judge
charges. The first command validates the manifest offline. The second
uses the live provider. The third requests the full development set
and stores exports in the new run directory. `--trials 1` limits
concurrency. Keep `--no-export` to preserve historical results in the
checkout. [An interrupted task](https://github.com/google-research/ple/blob/5cf736f8b6e6f28eea71cae52de0c3bedaa88fa2/docs/artifacts.md#re-running-single-tasks-and-recovering-interrupted-exports)
can otherwise leave a previous task folder in a fresh comparison.

```bash
uv run python -m kit validate "$ENTRY"
uv run python -m kit check "$ENTRY" --cancel-test
uv run python eval/run.py "$ENTRY" --trials 1 --no-export
```

Review the new run's `results.json`, `export.json` and `artifacts/`
together. To check a proposed submission separately, run
`uv run python -m kit artifacts "$ENTRY"` against the checkout with
the intended exports. Run the [full check](https://github.com/google-research/ple/blob/5cf736f8b6e6f28eea71cae52de0c3bedaa88fa2/kit/README.md#checking-an-entry-locally)
on the committed root. Require the final `ready to submit` message.
An exit code of zero alone does not establish readiness.

### Local comparison limits

The development comparison used revision 5 with 32 calls, 600 seconds
and an 18,000-token context trimming threshold. The following example
applies those limits to the current code. Later changes to the controller
and tools can affect outcomes. Record the exact source revision.

In a fresh copy for each writer, replace `model_api` in
[submission.yaml](submission.yaml) and add the URL and `env` below.
Keep `name`, `install` and `serve`. Host shell variables alone leave the
default controller limits intact. For the second copy change only the
writer to `openai-compatible/gemma4:e4b`.

```yaml
model_api: openai-compatible/qwen3.5:4b
model_base_url: https://llm.example.org/v1
env:
  DATUM_TURNS: '32'
  DATUM_SECONDS: '600'
  DATUM_CONTEXT: '18000'
```

Follow the [local model setup](https://github.com/google-research/ple/blob/5cf736f8b6e6f28eea71cae52de0c3bedaa88fa2/docs/local-models.md).
The example URL in the manifest is a placeholder. Export `MODEL_API_KEY`
for an authenticated local Chat Completions gateway serving both tags.
Set `LOCAL_URL` below to its address. The override sends requests there.
Check the smoke and application results separately. Local checks cannot
establish sponsored readiness.

```bash
: "${ENTRY:?}" "${MODEL_API_KEY:?}"
LOCAL_URL=http://127.0.0.1:11858/v1
uv run python -m kit validate "$ENTRY"
uv run python -m kit check "$ENTRY" --model-base-url "$LOCAL_URL"
```

For a one-task trial, set `PLE_TASKS_DIR` to the absolute directory of
task folders verified against the [0.4.8 development release](https://huggingface.co/datasets/google/physical-engineerings-last-exam/tree/cff3e546812e6528c2671ee3a513136254361d78).
Record the revision separately because the local option records the path.
Use the same shell. Pin Qwen for judged tasks even when Gemma writes.
Routing uses automatic checks.

```bash
(
  unset MODEL_PROXY_URL MODEL_PROXY_KEY
  export JUDGE_MODEL=qwen3.5:4b JUDGE_BASE_URL="$LOCAL_URL" JUDGE_API_KEY="$MODEL_API_KEY"
  uv run python eval/run.py "$ENTRY" --tasks-dir "${PLE_TASKS_DIR:?}" \
    --tasks data-hall-mep-routing --trials 1 --model-base-url "$LOCAL_URL" --no-export
)
```

Inspect `results.json`, `export.json` and `artifacts/` in the new run.
`--no-export` leaves the checkout's existing artifacts untouched.
Disclose development writer, judge and budget differences in the
[competition writeup](https://www.kaggle.com/competitions/physical-engineerings-last-exam/overview/evaluation).
The harness never loads prior artifacts.

## Long sessions

The [conversation history](harness.py) keeps each model response, signed
parts, tool results and follow-up reminder together. A tool round may run
32 actions including three views. Extra actions receive a deferral in their
original position. Older exchanges leave first when history exceeds 12 MB.
If a single group cannot fit, the writer receives a warning to check current
state before repeating actions. Checkpoints, recent file paths and a separate
record of the last 32 application attempts help recover after compaction.
Only calls passed to the application client enter this record. A rejected,
deferred or skipped request still gets a response in its original turn.
An attempted operation can still fail or leave uncertain state. Verify it in
the application before retrying.

When work stops before a summary is ready, the controller reports
checkpoint paths if available. Otherwise it lists distinct paths from up
to 12 recent acknowledged writes, including writes completed before an
interrupted batch. This list is unverified and may include scratch files.
Shell and application changes require separate checks.

If the writer's retained answer predates the last dispatched
application call, the controller asks the recipient to check the
application before trying again. This includes reads. The notice
does not say whether a change occurred. A reply lost after a save
can look the same as one lost before it. A rejected or deferred
call alone cannot cause this warning. An unexpected error with no
summary to deliver can still end the run without one.

Repair gets up to 40 calls within the original task budget. If the draft
leaves the model's context, the writer keeps a bounded copy of the review
and checks whether the concern still applies. The remaining call count
uses the current phase's limit. A retry can use its final call.
The writer retains the call limit or stop instruction that prompted
an accepted reply, even if a later phase reopens the draft. A new
repair instruction supplies its own limit. Prompt retention ends when
that part of the conversation leaves the context. Keeping signed
exchanges together cannot guarantee that the provider retains prior
reasoning after compaction or a change in available tools.

Use `mcp_find` to look up a tool. A long reply gives the next `offset`.
Keep the query and server fixed. Lists count complete rows and an exact
definition counts characters in its JSON, excluding the warning and page
marker. These lookups reuse the catalog for this session. Only `mcp_call`
executes an application operation.

With `mcp_call`, the optional `save_to` copy is a second operation. A failed
copy can leave a partial file. The writer still receives the application
response and a warning. A lost reply leaves the outcome unconfirmed.
Check the record in the application before further changes. Keep important
record IDs in checkpoints because the short history clips long receipts.

The [controller](harness.py) can skip repeated tool batches. It compares
the ordered operations with object keys sorted and call IDs omitted.
Correcting a numeric zero to Boolean false changes the request. Changing
an integer to a float also counts as a change. Equivalent operations
expressed differently can still run twice.

The [retry check](receipts.py) holds an identical operation after a lost
or malformed response, a reported application error or a failed receipt
copy. Changing only `save_to` still counts as a repeat. A hold sends
nothing to the application. Check its current state. If the same operation
is still necessary, a later round can pass the indicated `retry_of`
number to `mcp_call`. The number expires on use. It records intent and
cannot prove that a previous operation failed. A successful reply, a
different tool or changed arguments can still lead to duplicate effects.
This memory is local to one task.

Long text replies include an `mcp_result` ID and a character offset.
This tool reads the original formatted reply without contacting the
application. Start at zero to recover its beginning. The offset indexes
the stored text. A server cursor requests different records. Each task
retains up to 32 long replies and 2,097,152 characters in total, discarding
the oldest first. An additional reply that would exceed the limit in a
single batch gets a preview only.

The [receipt reader](receipts.py) shows inline resource text and its URI.
A link shows the returned locator and name. Datum does not open it.
Use an authorized application lookup to verify the record. A binary
attachment requires a successful `save_to` copy of the full response.
An unknown or malformed block leaves the outcome unconfirmed, even
when neighboring blocks are readable. A structured result must be
an object unless the application negotiated MCP 2026-07-28. For a
declared output schema the reader checks for a structured result,
its root type and required keys. Nested values, references and other
schema constraints remain unchecked. Confirm current state before
acting on an earlier result. Never repeat a change to obtain a copy.

Empty Word table rows and inspections that could not finish do not
supply review references. Retry a clipped structural report with fewer
files. A reference on a short page can still cover only part of a value.

For Word sources, `evidence` reads body blocks in `word/document.xml`.
It follows internal footnotes and endnotes by type and ID. A label such
as `B2 R3 C1 footnote id=7` refers to the third row of the second block,
its first physical cell and an internal ID. Printed numbering and merged
columns can differ. Queries match body or note text. A note can appear
on a later page of results. Narrow the block range for more than 256
references or 1,048,576 characters of linked notes in one reading.

In a Word text run, the reader writes an explicit nonbreaking hyphen
as `-`. For example, search for `2-4` in a range stored with
`w:noBreakHyphen`. Literal text keeps its original hyphen character.
The reader skips content inside deleted and moved-from runs. It can
still include material from a deleted row or a hidden field instruction.

For a simple Office Math fraction, the reader keeps both integers and
their order. Search for `1/2` to find a stacked half. The reader accepts
one digit run per operand, including a font selection. It does not
calculate the value. A stack without a bar can mean a binomial.
For an uncertain equation, the reader withholds that paragraph or
table cell and its attached notes. Other cells remain searchable.
An equation inside a note can also make the note unreadable.
Adjacent body paragraphs can share a line when a paragraph mark is
hidden, deleted or moved. If two or more paragraphs in that group
contain potentially live content, the reader withholds the group and
reports the direct reasons (`hidden`, `revision` or both), even for a
one-block query. A paragraph containing only deleted runs does not hide
its sole surviving neighbor. Range markers such as bookmarks leave
the original block numbers intact. A hidden join inside a table cell
withholds that cell and its notes. Other cells stay searchable.
The check follows Word content controls and custom XML wrappers.
Nested tables, other wrappers and inherited styles can escape it.
Check mixed numbers, compound equations and styled expressions in
the original document. Text typed outside Office Math can still lose
formatting such as superscripts.

Direct strikes, hidden runs, revisions and alternative branches can
trigger a warning. An unmarked line can still inherit a hidden style.
Where the choice matters, inspect `order.docx::word/document.xml`,
`order.docx::word/styles.xml` and the relevant note part identified in
`order.docx::word/_rels/document.xml.rels`. Check the authoritative issue.
The reader can flatten multiple renditions into a single line or skip
wrapped structures. A conversion can also attach notes to different rows.

For Excel sources, the reader keeps hidden values and repeats explicit
hidden column ranges with each row. Ambiguous widths, overlapping ranges
or more than 12 separate hidden ranges can produce a warning. Missing
row and cell indices continue from the previous position. Queries match
content, including cell addresses. A hidden value can still govern a
calculation. Check the instructions, formulas, formatting and revision.
Numeric cells show stored values. For displayed units, percentages and
dates, use `evidence` on `loads.xlsx::xl/workbook.xml` for the date system,
`loads.xlsx::xl/_rels/workbook.xml.rels` for the sheet path and
`loads.xlsx::xl/styles.xml` for number formats. Match the cell style in the
sheet XML to its format. Preserve the original precision in calculations.
CSV line numbers count physical lines. Parse quoted records before treating
lines as separate observations.

### Scanned sheets

Use `view(path="set.tif", page=2)` for the second image in a TIFF.
The viewer accepts pages 1 through 128 when present. It reads only
as far as the requested image and leaves the total unknown for
multipage scans. Check the drawing title, sheet number and revision
before using a mark. Crops use the displayed orientation. Animated
PNG, GIF and WebP previews show only the initial image.

Zoom in to confirm thin lines. Overview pixels can be faint or blend
together. The viewer maps the full unsigned 16-bit grayscale range
to eight bits. For signed integer and floating-point scans it warns
that values outside 0–255 can clip. Check the original samples and
units in the task before using a value.

### Checkbox conflicts on PDF drawings

[View](viewport.py) can warn when a checkbox's saved value and
appearance state disagree. The warning applies to the page, including
areas outside the crop. Reconcile the original form with the governing
instructions before using that selection. A visible checkmark and the
reader's checked indicator can agree even when the saved value differs.

This check covers simple AcroForm checkboxes with one control. It
compares short decoded names for Off and the on-state value. When they
conflict, it reopens the same bytes without filling forms to confirm
both names and the presence of an appearance entry. It cannot verify
the artwork or decide which state governs. Shared, nested, hidden,
conditional, dynamic and missing fields can escape detection. The check
skips pages with more than 64 annotations. A missing warning is inconclusive.

### Comments on PDF drawings

If an icon on a drawing might change a decision, use
`evidence(paths=["sheet.pdf#2"], comments=true)`. This searches
simple PDF Text annotations separately from page text. For each
message, check the page and stored box against a wider crop in
[view](viewport.py). Boxes use thousandths of the displayed page
from the upper left. The displayed icon can differ from that box.
Annotation order and names do not identify the affected component.
The reviewer must open the drawing separately for a reference.

Check replies, status and which version governs before relying on
a note. A page with over 64 annotations is skipped. The reader omits
rich messages, replies, hidden notes, optional layers, status entries,
out-of-page boxes and values over 4,096 UTF-16LE bytes including
the terminator. It flattens line breaks. A note can have a blank
appearance or stale text. Do not infer approval from a comment.

## Licensing

Code is available under [Apache 2.0](LICENSE). See [NOTICE](NOTICE) for the Google task bridge. Documentation is available under [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/). The [competition data terms](https://www.kaggle.com/competitions/physical-engineerings-last-exam/rules) apply to project data independently.
