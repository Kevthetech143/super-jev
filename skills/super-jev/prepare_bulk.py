#!/usr/bin/env python3
"""Bulk preparation: inventory -> cheap writer drafts descriptions -> Jev checks them -> connect the approved set.

Usage:
  python3 prepare_bulk.py --root DIR [--root DIR2 ...] --pointer NAME --principal AGENT [--principal AGENT2 ...]
                          [--exclude SUBPATH ...] [--no-recurse] [--name GLOB ...] [--limit 50] [--max-files 250]
                          [--batch 10] [--line 0.80] [--writer auto|claude|builtin] [--writer-model haiku]
                          [--writer-command 'COMMAND [ARG ...]']
                          [--no-connect]
                          [--findability] [--refresh] [--no-shared] [--shareable]

  Prints a `writer: <command>` banner at the start of every run: the resolved --writer-command
  (or the SUPERJEV_WRITER_COMMAND env var, checked when --writer-command is omitted), or the
  default `claude -p --model <writer-model>`. When neither flag nor env var is set, a second
  line recommends a cheap writer model -- bulk labeling should never run on a premium model --
  and names the proven default (Claude Code CLI, Haiku).

  --refresh replays the pointer's recorded recipe: roots, --exclude, --no-recurse, --name, --allow-target,
  --limit, every --principal and the writer. Anything given on the command line replaces that part and is
  recorded for later refreshes, so a refresh never widens or re-describes a pointer by accident. Run limits
  and gate settings (--max-files, --line, --batch, --findability, --no-connect) are never recorded.
  The writer flags (--writer, --writer-model, --writer-command) are one choice: give any one of them and
  the recorded writer is replaced whole; --writer auto switches back to auto. The SUPERJEV_WRITER_COMMAND env var is
  never recorded. A refresh may run from the skill folder (auto-heal, refresh_changed.py), so name a
  --writer-command on PATH or by absolute path, and keep keys out of it: it is stored in prepare-cache/
  and shown in the banner. A report from before the writer was recorded replays none: it keeps auto.

  python3 prepare_bulk.py --watch|--unwatch --pointer NAME --principal AGENT [--principal AGENT2 ...]
    --watch marks a connected pointer watched, once: every new file, new subfolder (at any depth) and changed file
    under its roots is taken in on a later ask (auto_heal.py --scan, refresh_changed.py), through the same holds
    (secret-like, too big, vault folders stay held; a vault folder is reported as its folder and a count only).
    The rule that protects other agents lives in the ENGINE and meets every connect and register: a file whose real
    path lies under a watched folder may only be registered to a pointer whose agents are a subset of the watched
    pointer's. A pointer that is not a subset is refused for those files only (they are held with the clearing
    command; its other files, and the pointer, carry on). --watch is refused (exit 2, REFUSED line naming each
    pointer) when a pointer inside the roots serves agents the watched one does not, records no agent, or has an
    unreadable report. --principal names the pointer's own agents (as for --refresh). --unwatch clears the mark.
    The mark is the engine's and the report's "watched": true, kept across refreshes; a refresh with a new
    --root/--exclude/--name drops it.

  python3 prepare_bulk.py --list [--pointer NAME] [--principal AGENT] [--status active] [--kind dashboard]
                          [--within-days 30] [--subject CLOV]
    No-judge local list: with --pointer, reads the already-gated labels back out of prepare-cache/<pointer>.json
    (and any <pointer>-N.json part caches); with --principal, also scans that principal's manual ask.py records
    (state dir manual/*.md, labelled the same way ask.py --add writes them), shown with pointer name
    <principal>-manual-* in the path column. At least one of --pointer/--principal is required; both may be
    given together. Filters apply the same way to either source. Prints them merged, sorted by as_of desc.
    Never calls the writer, the gate, or memory.

Pipeline per run:
  1. Inventory *.md (plus any --ext suffixes) under the union of one or more --root directories, in the order given (repeat --root for
     a whole agent brain spanning several folders). Skips .bak*, profile/, documents/, logins.md, *-secret.md,
     hidden directories, git worktree copies found below the root (any .claude/worktrees/ folder, or a checkout whose .git file points into
     another repo's .git/worktrees/; a --root that is itself a worktree is connected, since you pointed at it) and test/scratch output (ops/sj*/ except ops/sj-manual/, *superjev-test*, *-hand-test-*); --exclude SUBPATH (repeatable) also skips any file whose path relative to its
     root starts with that subpath; --no-recurse limits each root to its direct children only; --name GLOB (repeatable, e.g. SKILL.md)
     keeps only files whose name matches, so a skills folder connects its entry files and not every reference doc.
     Connect says what a DEFAULT rule leaves out: one `  SKIP  N ...` line per reason, with counts and folder
     or extension names (never file names or paths; only a known extension is named, anything else counts as
     "other") and the way in where there is one. Counted: every .md file left out (in a skipped folder --
     profile/, documents/, node_modules/, __pycache__/, .git/ or any hidden folder; connect that folder as its
     own set, --root FOLDER --pointer NEW-NAME, since reusing a pointer replaces that set's files -- or hidden,
     backup or credential-style named, empty, linked from outside every --root (add --allow-target), in a
     prepared dataset copy, test/scratch output or a worktree copy), and every file of another type (only .md
     connects) except hidden ones: a hidden file, or anything in a hidden folder such as .git/, is system
     clutter and is not counted. Files your own flags leave out (--exclude, --name, --no-recurse) are not
     counted. SKIP lines never change which files connect or the exit code. Files matching
     card/password-like patterns or over the size ceiling (250,000 bytes; a bigger note is held "too big, split it", never connected in sections) are HELD and never sent to the writer; a
     per-file reason (and, for the secret-pattern case, the matching line's pattern type and line number with
     all digits masked) is written to prepare-cache/<pointer>-held.txt for human review without opening files.
     The card-number check ignores ISO dates, URLs and uuids first (a long numeric id in a URL, a uuid, or a run of
     dates on one line, must not trigger it); the password/api-key keyword check is never affected. A held file has
     no override: remove or move the value, or split the note. A first connect
     (no cache yet) refuses above --max-files (default 250) total files, as a size guard. A --refresh of an
     already-cached pointer instead guards on files that actually need a writer call this run (unchanged
     cached files are free and reused); raise --max-files to opt into a larger writer cost.
  2. Cache (prepare-cache/<pointer>.json) keyed by path: unchanged sha256 with a passing verdict skips steps 3-4.
     --refresh additionally drops any cached path that no longer exists on disk from the cache and the connect
     set, noting it in the report. A pointer connected under several principals must repeat --principal for
     every one of them on --refresh (once each) -- naming only a subset narrows the pointer's registered
     scope and the harness refuses the reconnect with "scope-change".
  3. Writer (by default `claude -p --model <writer-model>`, or `--writer-command` for another adapter that
     reads the prompt on stdin and returns a JSON array on stdout) drafts, per batch, one factual description,
     one sample question a user would ask that this file answers, and four gated labels: kind (dashboard,
     playbook, ledger, record, index, pointer, research, note), status (active, closed, paper, done, unknown —
     using only what the file itself states; NOT FILED/pending/open counts as active, nothing stated is
     unknown), as_of (the date the file claims for that status, or unknown), and subject (1-4 words).
     Descriptions and labels are drafts, never trusted until gated (a --writer builtin description is checked locally,
     below).
  4. Jev gate (connect_checked.gate), two stages per file, never more than one label problem cost a file its
     place in the set:
       Stage 1 gates the description ALONE against the file, exactly the pre-labels claim. Fail -> one
       rewrite retry, verdict fed back; still failing -> EXCEPTION list, file goes no further.
       A --writer builtin description is only the file's own words quoted, so stage 1 checks it
       locally (rebuilt from the file, must match exactly: verdict QUOTED) with no judge call.
       Stage 2 (only for a file that passed stage 1) gates the label sentence ALONE ("This file is a <kind>
       about <subject>. Its status is <status>[ as of <as_of>].") against the file. SUPPORTED at or above
       --line keeps the drafted labels; anything else (under the line, NOT_SUPPORTED, CONTRADICTED, ERROR)
       resets kind/status/as_of/subject to "unknown" and records labels_verdict/labels_confidence in the
       cache entry -- the file still connects on its description alone. A label outside its enum is coerced
       to "unknown" locally, before the stage-2 claim is built, so a bad label from the writer never crashes
       the run. Cost: two judge calls per file when stage 1 passes, one when it doesn't.
  5. Connect the passing set through the normal preview -> confirm path (replace:true, with a one-line warning,
     if the pointer already exists). The description sent to the harness carries the labels in brackets
     (`<description> [kind: ...; status: ...; as_of: ...; subject: ...]`) only for a file whose stage-2 label
     gate passed; every other connected file carries its plain description. The harness accepts at most 50
     files per connect request, so a set over --limit (default 50, hard max 50) is split into parts named
     <pointer>, <pointer>-2, <pointer>-3, ... in stable sorted-path order, each connected separately; the
     cache and report stay keyed by the base pointer.
  6. Findability (only with --findability; it costs a search per file): each connected file's own sample question is navigated; the file must rank first or it is
     listed as a findability miss. Report only; no automatic loop beyond the one rewrite.
  7. Shared sets (onboarding default, skip with --no-shared): once every part connected, each --principal is added to
     the fleet's shared pointers listed in shared-pointers.json (share_pointers.py): register only, no writer or Jev call.
  Every connection is private (share_pointers.py refuses it) unless --shareable marks it for fleet-wide sharing;
  a refresh without the flag keeps the mark it had.
Every run ends with one line, `CONNECTED n, HELD m, FAILED k`, and exits 0 only when m and k are 0
(1 if anything failed, 3 if anything was held; a file the judge scored under the line counts as held, a failed judge call as failed), so a run that left files out never reads as a complete connect.
Exit 1 also means nothing was left to connect (every file failed or was held), and exit 2 means it refused.
--json prints exactly one JSON object instead of the text (the same run, the same exit code): v 1 and
{connected, held [{path, why}], failed [{path, why}], skipped [{kind, what, count, way_in}], refused {kind, why}}.
A field with nothing in it is left out; connected is always there; a refused run carries only refused. No scores
and no note text, only paths and plain reasons. The skipped rows are the SKIP lines. It covers a connect only:
--list with --json is refused (exit 2).
Every skipped row and every refusal carries a stable `kind`, a short fixed word, so a program words it from the
kind and never from the text; it shows `what` or `why` for a kind it does not know (a later version may add
one; v stays 1). Skipped kinds, one per default reason: `link` (a link points outside every --root), `linkdir` (a folder link leads outside the roots and home; not walked), `name`
(backup or credential-style name), `folder` (.md in a skipped folder), `folder_other` (other types in a skipped
folder), `hidden`, `dataset` (a prepared dataset copy), `test` (test or scratch output), `worktree` (a git
worktree copy), `empty`, `types` (files of other types). Refusal kinds: `too_many` (more files than one connect
takes; it also carries whole numbers `count`, how many files it would draft, and `max`, the limit, so a program words
"count is more than one connect takes (max)" without parsing `why`), `not_a_folder` (a --root is not a folder),
`watched` (a --watch/--unwatch, or a connect whose files all lie inside a watched folder of other agents, was
refused) and `usage` (the arguments are wrong).
Nothing here edits original files. Cache and report land under prepare-cache/ next to this script.

A label is only as true as the file it was drafted and gated from; as_of shows staleness, not currency.
Live truth for anything time-sensitive still needs a gated roll-up read fresh, not a cached label.
"""
import argparse, contextlib, fcntl, fnmatch, functools, hashlib, io, json, math, os, re, shlex, shutil, subprocess, sys, time, traceback, unicodedata
from datetime import date
from pathlib import Path

HERE = Path(__file__).resolve().parent
# Connect scope, also imported by coverage/preflight callers: Markdown notes only.
CONNECTABLE_EXTENSIONS = ('.md',)
MAX_FILES = 250  # --max-files default
WRITERS = ("auto", "claude", "builtin")  # --writer choices; the first is the default
UNCONNECTED_TRIES = 3  # refreshes that retry a new file whose connect failed
# Credential containers are not ordinary text inputs; no flag can opt
# them in. Check compound suffixes and symlink targets as well.
CREDENTIAL_SUFFIXES = frozenset({'env', 'pem', 'key', 'p12', 'pfx', 'jks', 'kdbx',
                                 'kdb', 'keystore', 'pkcs12', 'ppk', 'p8'})


def credential_suffix(name: str) -> bool:
    return bool(CREDENTIAL_SUFFIXES.intersection(name.lower().split('.')[1:]))


def given_path(value) -> Path:
    """Absolute spelling without dereferencing a release-switching symlink."""
    return Path(os.path.abspath(os.path.expanduser(str(value))))


sys.path.insert(0, str(HERE))
from connect_checked import KNOWN_VERDICTS, PaymentRequired, gate, gate_many, memory, watched_refusals  # noqa: E402
import watched  # noqa: E402
from watched import read_report_file, report_principals  # noqa: E402
from judge_profile import PROFILE as JUDGE_PROFILE  # noqa: E402

# Gate packing: TypeSafe's docs batch independent questions into one call (parallel
# questions, speculative fan-out). Small files are gated several to a call: each file's
# description claim and its label claim ride together, under a FILE header, so one judge
# call replaces up to 2 per file. A pack whose call fails or loses a claim row falls back
# to the one-file gate(). Off with SUPERJEV_BATCH_JEV=0, the same switch as ask's batching.
PACK_CHARS = 24000
PACK_FILES = 6


def pack_groups(paths: list, sizes: dict) -> list:
    """Consecutive groups of at most PACK_FILES files and PACK_CHARS characters. A file too
    big for a pack on its own is left out (it is gated alone)."""
    groups, cur, used = [], [], 0
    for p in paths:
        n = sizes.get(str(p), PACK_CHARS + 1)
        if n > PACK_CHARS:
            continue
        if cur and (len(cur) >= PACK_FILES or used + n > PACK_CHARS):
            groups.append(cur); cur, used = [], 0
        cur.append(p); used += n
    if cur:
        groups.append(cur)
    return [g for g in groups if len(g) > 1]


def gate_pack(items: list) -> dict:
    """items: [(path, description, label_claim or None)]. One judge call for the whole pack;
    returns {path: (description verdict, label verdict or None)}, or {} when the call failed. A failed
    pack is retried as its two halves (a payment refusal is not retried: gate_many raises it)."""
    import tempfile
    parts, claims, slots = [], [], []
    for i, (p, desc, label_claim) in enumerate(items, 1):
        tag = f"F{i}"
        parts.append(f"===== FILE {tag} =====\n" + (clean_text(Path(p).read_text(errors="replace"), p) or ""))
        claims.append(f"File {tag}: {desc}"); slots.append((str(p), 0))
        if label_claim:
            claims.append(f"File {tag}: {label_claim}"); slots.append((str(p), 1))
    fd, tmp = tempfile.mkstemp(suffix=".md")
    try:
        with os.fdopen(fd, "w") as fh:
            fh.write("\n\n".join(parts))
        got = gate_many(claims, tmp)
    finally:
        os.unlink(tmp)
    if not got:
        if len(items) > 1:
            half = (len(items) + 1) // 2
            return {**gate_pack(items[:half]), **gate_pack(items[half:])}
        return {}
    out = {str(p): [None, None] for p, _d, _l in items}
    for (p, k), v in zip(slots, got):
        out[p][k] = v
    return {p: tuple(v) for p, v in out.items()}

from dispatch import state_root  # noqa: E402
# An isolated run (SUPERJEV_STATE_DIR set) keeps its cache under that state root; default location unchanged.
CACHE_DIR = state_root() / "prepare-cache" if os.environ.get("SUPERJEV_STATE_DIR") else HERE / "prepare-cache"
# The per-pointer prepare lock is kept out of the release dir (the cache may live there), so an old and a new release exclude each other.
LOCK_DIR = state_root() / "locks"
# What one run found, for both printers: the text lines and --json read the same rows
# (skipped, held, failed, refused, connected). main() clears it at the start of a run.
_RESULT = {}
# Names of the files written into CACHE_DIR, one per line; uninstall deletes only these.
WRITTEN_MANIFEST = ".superjev-written"


def _record_written(path: Path, cache_dir: Path = None) -> None:
    m = (cache_dir or CACHE_DIR) / WRITTEN_MANIFEST
    names = set(m.read_text().split("\n")) if m.is_file() else set()
    if path.name not in names:
        with m.open("a") as fh:
            fh.write(path.name + "\n")


# One pattern source shared with Node (src/secret-scan.ts): secret_patterns.json.
# Token shapes are adapted from gitleaks' default rules; "1Password" (the app) is not
# a password (digit lookbehind); a keyword holds only a literal value, never a placeholder or a call ({PH}). GENERIC keywords start a word and their tail is capped.
_PAT = json.loads((Path(__file__).resolve().parent / "secret_patterns.json").read_text())
TEST_CARDS = frozenset(_PAT["test_cards"])
CARD_RE = re.compile(_PAT["card"], re.A)
CARD_IIN_RE = re.compile(_PAT["card_iin"], re.A)
AMEX_RE = re.compile(_PAT["amex"], re.A)
WORD_RE = re.compile(_PAT["word"].replace("{PH}", _PAT["placeholder"]).replace("{STOP}", _PAT["stop"]), re.I | re.A)
TOKEN_RE = re.compile(_PAT["token"].replace("{PH}", _PAT["placeholder"]), re.I | re.A)
GENERIC_RE = re.compile(_PAT["generic"], re.I | re.A)
# PRIV-1 shapes (all Python-side, on normalized text): a credential label then a value on one line, a
# credential column in a pipe table, 12-24 seed words, a US SSN, and a card whose groups are split by . or /.
def _shape(key: str) -> str:
    return (_PAT[key].replace("{PH}", _PAT["placeholder"]).replace("{STOP}", _PAT["stop"])
            .replace("{PROSE}", _PAT["cred_prose"]).replace("{SEEDSTOP}", _PAT["seed_stop"]))


CRED_RE = re.compile(_shape("cred_label"), re.I | re.A | re.M)
SEED_LABEL_RE, SEED_BARE_RE = (re.compile(_shape(k), re.I | re.A | re.M) for k in ("seed_label", "seed_bare"))
SSN_RES = [re.compile(_PAT[k], re.I | re.A) for k in ("ssn", "ssn_label")]
PEM_BLOB_RE = re.compile(_PAT["pem_blob"], re.I | re.A)
LOGIN_RE = re.compile(_PAT["login_value"], re.I | re.A)
ZERO_WIDTH_RE = re.compile("[\u200b-\u200d\u2060\ufeff\u00ad]")  # hidden chars that split a key in two
DIGIT_RE = re.compile("[0-9]")
CARD_SEP_RE = re.compile(_PAT["card_sep"], re.A)
TABLE_LABEL_RE = re.compile(_PAT["table_label"], re.I | re.A)
TABLE_NONVALUE_RE = re.compile(_PAT["table_nonvalue"], re.I | re.A)
# An ISO date or a URL can contain a run of digits that coincidentally matches the
# card-number pattern (a long numeric id in a query string, a table of dates on one
# line). Both are scrubbed out before the card check only; the keyword rule below
# always runs against the original, unscrubbed text.
ISO_DATE_RE = re.compile(_PAT["iso_date"], re.A)
URL_RE = re.compile(_PAT["url"], re.A)
# A uuid's digit groups can read as a Luhn-valid card (about 1 random uuid4 in 8,000), so an RFC uuid
# (version 1-8, so v7 time-ordered ids too; variant 8-b) is scrubbed before the card check too. The version and variant are required:
# a card written in uuid shape without them ("40000566-5566-5556-0000-000000000000") is still held.
UUID_RE = re.compile(_PAT["uuid"], re.A)
# A spaced USPS tracking number (22 or 26 digits in groups of 4) starts with a card-shaped
# 16-digit run, and about one in ten such numbers passes Luhn there by chance.
# A whole run in USPS layout (TRACKING_RE: starts 91-95, groups of 4 then a final 2, one separator)
# with a valid check digit is removed before the card check only. The exact layout matters: a loose
# run would let a short 91-95 number in front of a card turn "number + card" into a tracking number.
# A run with a Luhn-valid window after its first group is not removed; about 1 in 100 real 22-digit
# numbers (1 in 50 for 26 digits) are then still held by the card rule, down from 1 in 10.
# CARD_RE.finditer never overlaps, so it tests only the first 16-digit window of a longer grouped run and
# missed "order 1234 4111 1111 1111 1111". Later windows are tested too, but only with a card-network prefix
# (CARD_IIN_RE) on top of Luhn and with 1 to 4 digit groups before and at most 4 after them in the run, at most
# 2 of 4+ digits on each side (an order number, phone or date, then an expiry and CVV; _near_ok), so a long
# row of 4-digit numbers is not held for its many windows by chance. They are read with every
# check-digit-valid USPS run removed, so a USPS number standing alone is held exactly as often as before.
TRACKING_RE = re.compile(_PAT["tracking"], re.A)
_CTRL_RE = re.compile(r"[\x00-\x09\x0b-\x1f\x7f]")
_NON_ASCII_RE = re.compile(r"[^\x00-\x7f]+")
_FOLD = {}


def _fold_char(c: str) -> str:
    if c not in _FOLD:
        cat = unicodedata.category(c)
        _FOLD[c] = "x" if cat[0] in "LM" or cat == "Cn" else "0" if cat == "Nd" else " "
    return _FOLD[c]


def _fold_run(m) -> str:
    return "".join(map(_fold_char, m.group()))


def normalize_for_scan(text: str) -> str:
    """The one normalization both scanners apply (twin: normalizeForScan in src/secret-scan.ts):
    NFKC, casefold, every control or whitespace char but newline to a space, any remaining
    non-ASCII letter/mark/unassigned to "x" and digit to "0", anything else non-ASCII to a space."""
    s = text.casefold() if text.isascii() else unicodedata.normalize("NFKC", text).casefold()
    return _CTRL_RE.sub(" ", _NON_ASCII_RE.sub(_fold_run, s))
SKIP_PARTS = {"profile", "documents", "__pycache__", "node_modules", ".git"}
VAULT_NAMES = {"profile", "documents"}  # the SKIP_PARTS folders that hold a person's private records
# One file's size limit. The label gate splits evidence over Jev's input ceiling into parts and
# merges the verdicts (lib/jev_client.check; the fleet door does the same), and the writer reads an
# excerpt, so a big file needs no hand split. The old 90,000-byte hold left every notes log, dead-ends
# list and knowledge file over it unsearchable. 250,000 bytes keeps one file's gate to about 5 Jev
# calls; a bigger file is still held with a split hint.
CEILING_BYTES = JUDGE_PROFILE.file_ceiling_bytes
# Secret-like text is never sent, so no flag could connect it.
SECRET_NOT_APPROVABLE = ("held for secret-like text; Super Jev never sends that text. "
                         "Remove or move the value, then reconnect.")
# One connect (a part pointer) may hold at most 5 MiB (path_connect.MAX_BYTES); parts close early
# before that. Under the old 90,000-byte file limit 50 files never reached it, so parts are unchanged.
PART_BYTES = 4_500_000

# Four gated labels drafted by the writer, validated locally, then folded into the one
# claim gated per file. A value outside its own enum is coerced to "unknown" rather than
# ever crashing the run on a bad writer response.
KIND_VALUES = {"dashboard", "playbook", "ledger", "record", "index", "pointer", "research", "note"}
STATUS_VALUES = {"active", "closed", "paper", "done", "unknown"}
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def validate_labels(d: dict) -> dict:
    """Coerce a writer's draft labels to their enums. Never raises."""
    kind = d.get("kind")
    kind = kind if kind in KIND_VALUES else "unknown"
    status = d.get("status")
    status = status if status in STATUS_VALUES else "unknown"
    as_of = d.get("as_of")
    as_of = as_of if isinstance(as_of, str) and DATE_RE.match(as_of) else "unknown"
    subject = d.get("subject")
    subject = subject.strip() if isinstance(subject, str) and subject.strip() else "unknown"
    return {"kind": kind, "status": status, "as_of": as_of, "subject": subject}


def claim_sentence(labels: dict) -> str:
    s = f"This file is a {labels['kind']} about {labels['subject']}. Its status is {labels['status']}"
    if labels["as_of"] != "unknown":
        s += f" as of {labels['as_of']}"
    return s + "."


def label_bracket(labels: dict) -> str:
    return (f"[kind: {labels['kind']}; status: {labels['status']}; "
            f"as_of: {labels['as_of']}; subject: {labels['subject']}]")


def labeled_description(description: str, labels: dict) -> str:
    """The connect description sent to the harness: the description plus labels in
    brackets, so ranking sees them."""
    return f"{description} {label_bracket(labels)}"


def sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def relstr(p, roots) -> str:
    """Path relative to whichever --root contains it; falls back to the raw path."""
    pr = Path(p).resolve()
    for r in roots:
        try:
            return str(pr.relative_to(r))
        except ValueError:
            continue
    return str(p)


# Test/scratch output (e.g. a Super Jev test report that repeats the test questions) outranks the real
# answer in word search, so it is never connected or searched. Kept narrow: real ops notes stay, and so
# does a run folder's own STATUS.md (the run's outcome record) unless the folder is a bench/eval/test one.
TEST_MATERIAL_RE = re.compile(r"(^|/)ops/sj(?!-manual/)(?![^/]*/STATUS\.md$)[^/]*/"  # ops/sj-manual/ holds real facts
                              r"|(^|/)ops/sj[^/]*(bench|eval|test)[^/]*/|superjev-test|-hand-test-", re.I)


# Fixture/sample folders (a test fixture, sample data, or an evidence run's copied
# sources) hold made-up text about other companies, never the user's own facts; a
# fixture releases.md once answered "what was decided about releasing v1.0.22".
# Names only a test tool uses count on their own; a plain fixtures/ or
# evidence/*/sources/ folder counts only under a test or docs folder, so a
# lighting business's fixtures/ or a legal case's evidence/ stays visible.
TEST_CONTEXT = r"(^|/)(tests?|__tests__|specs?|e2e|docs|examples|bench(marks?)?)/(.+/)?"
FIXTURE_RE = re.compile(r"(^|/)(__fixtures__|__mocks__|test[-_]?data|sample[-_]data)/"
                        rf"|{TEST_CONTEXT}(fixtures?/|evidence/(.+/)?sources/)", re.I)


def is_test_material(path: str, named: bool = False) -> bool:
    """A file its connector named exactly (named=True) is judged by its folder only: naming a
    run log such as superjev-test-timeline.md connects it on purpose, while a named file inside
    a test/scratch or fixture folder stays out."""
    p = Path(path).as_posix()
    if named:
        p = p.rpartition("/")[0] + "/"
    return bool(TEST_MATERIAL_RE.search(p) or FIXTURE_RE.search(p))


def named_exactly(filename: str, names) -> bool:
    """True when a --name with no wildcard is this file's own name (case-insensitive)."""
    return any(isinstance(n, str) and not any(c in n for c in "*?[") and n.casefold() == filename.casefold()
               for n in names or [])


# Super Jev's own bench/eval datasets (e.g. health-selected-passages): copies of passages,
# never a real note, so they must not be connected or show up in real ask results.
BENCH_DATASET_RE = re.compile(r"/\.local/retrieval-datasets/")


def is_bench_dataset(path: str) -> bool:
    return bool(BENCH_DATASET_RE.search(Path(path).as_posix()))


def _excluded(rel_posix: str, excludes: list) -> bool:
    return any(rel_posix == ex or rel_posix.startswith(ex + "/") for ex in excludes)


def _scrub_non_cards(text: str) -> str:
    """Remove URL, uuid and ISO-date substrings before testing the card-number pattern, so a
    long numeric id in a URL, a uuid or a run of dates on one line cannot trigger a false hold."""
    return ISO_DATE_RE.sub(" ", UUID_RE.sub(" ", URL_RE.sub(" ", text)))


def _entropy(s: str) -> float:
    return -sum(s.count(c) / len(s) * math.log2(s.count(c) / len(s)) for c in set(s))


def _token_hit(text: str) -> bool:
    """A known token shape, or a key/token/secret assignment whose value looks random
    (entropy >= 3.5 bits/char, the gitleaks generic-api-key threshold, and mixes letters with digits)."""
    if TOKEN_RE.search(text):
        return True
    return any(_entropy(v) >= 3.5 and re.search(r"\d", v) and re.search(r"[A-Za-z]", v)
               for v in (m.group(4) for m in GENERIC_RE.finditer(text)))


NON_ASCII_DIGIT_RE = re.compile(r"(?![0-9])\d")


def _luhn(digits: str) -> bool:
    total = 0
    for i, d in enumerate(reversed(digits)):
        n = int(d) * (2 if i % 2 else 1)
        total += n - 9 if n > 9 else n
    return total % 10 == 0


def _real_card(digits: str) -> bool:
    """Luhn-valid and not one of the published processor test numbers (TEST_CARDS: fake, no real account)."""
    return _luhn(digits) and digits not in TEST_CARDS


def _usps_check_ok(run: str) -> bool:
    """A TRACKING_RE run (prefix and layout already checked) of 22 or 26 digits with a valid GS1 mod-10 check digit."""
    d = re.sub(r"\D", "", run)
    if len(d) not in (22, 26):
        return False
    total = sum(int(c) * (3 if i % 2 == 0 else 1) for i, c in enumerate(reversed(d[:-1])))
    return (10 - total % 10) % 10 == int(d[-1])


def _usps_tracking(run: str) -> bool:
    """A _usps_check_ok run with no Luhn-valid 16-digit window starting at its 2nd or 3rd group, where a card
    could sit behind a short 91-95 number ("9100 4111 1111 1111 1111 01"). Such a run is not exempt and the
    first-window card rule decides."""
    d = re.sub(r"\D", "", run)
    return _usps_check_ok(run) and not any(_luhn(d[i:i + 16]) for i in range(4, len(d) - 15, 4))


def _groups_near(text: str, start: int, end: int) -> tuple:
    """Digit groups, joined by single spaces or dashes, running up to start and on from end: (all, 4+ digits)
    before, then after. Each side stops after 5 groups."""
    counts = []
    for step in (-1, 1):
        i, total, long = (start - 1, 0, 0) if step < 0 else (end, 0, 0)
        while total < 5 and 0 <= i + step < len(text) and text[i] in "- " and "0" <= text[i + step] <= "9":
            j = i + step
            while 0 <= j + step < len(text) and "0" <= text[j + step] <= "9":
                j += step
            total += 1
            long += abs(j - i) >= 4
            i = j + step
        counts += [total, long]
    return tuple(counts)


def _near_ok(before: int, before_long: int, after: int, after_long: int) -> bool:
    """A later card window: 1 to 4 digit groups before it and at most 4 after, at most 2 of 4+ digits on each side,
    so an order number, phone number or date before it and an expiry and CVV after it are allowed, and a long
    row of 4-digit numbers is not tested window by window."""
    return 1 <= before <= 4 and after <= 4 and before_long <= 2 and after_long <= 2


def _overlapping(rx, text: str):
    m = rx.search(text)
    while m:
        yield m
        m = rx.search(text, m.start() + 1)


def card_hit(text: str, luhn: bool = True) -> bool:
    """A standalone 16-digit run or 15-digit Amex number (dates/URLs/uuids and whole USPS tracking numbers scrubbed)
    that passes the Luhn check, or a 16-digit window after other digit groups ("1234 4111 1111 1111 1111"; see
    _near_ok) that passes Luhn and starts with a card-network prefix; the later window is read with every
    check-digit-valid USPS run removed. luhn=False when the raw text had non-ASCII digits: normalizing folds them
    to 0, so their true value is lost, any card-shaped run is held and no run is exempted as a tracking number."""
    text = CARD_SEP_RE.sub(" ", _scrub_non_cards(text))
    if not luhn:
        return bool(CARD_RE.search(text) or AMEX_RE.search(text))
    plain = TRACKING_RE.sub(lambda m: " " if _usps_check_ok(m.group()) else m.group(), text)
    text = TRACKING_RE.sub(lambda m: " " if _usps_tracking(m.group()) else m.group(), text)
    if any(_real_card(re.sub(r"\D", "", m.group())) for m in (*CARD_RE.finditer(text), *AMEX_RE.finditer(text))):
        return True
    for m in _overlapping(CARD_RE, plain):
        d = re.sub(r"\D", "", m.group())
        if CARD_IIN_RE.match(d) and _real_card(d) and _near_ok(*_groups_near(plain, m.start(), m.end())):
            return True
    return False


def _table_hit(text: str) -> bool:
    """A pipe table with a password/PIN column and a real value under it (a placeholder, a dash or a word
    like 'required' is not a value). Header, separator row and value rows are read from the same text."""
    cells_of = lambda ln: [c.strip().strip("*_`") for c in ln.strip().strip("|").split("|")]
    idx = None
    for ln in text.split("\n"):
        s = ln.strip()
        if not s.startswith("|"):
            idx = None
            continue
        cells = cells_of(s)
        if idx is None:
            idx = [i for i, c in enumerate(cells) if TABLE_LABEL_RE.match(c)]
        elif idx and not re.fullmatch(r"[\s|:-]+", s):
            for i in idx:
                v = cells[i] if i < len(cells) else ""
                if v and not TABLE_NONVALUE_RE.match(v) and not re.fullmatch(_PAT["placeholder"], v, re.I | re.A):
                    return True
    return False


def _bare_seed(text: str) -> bool:
    """A whole line of 12-24 short lowercase words, almost all different (a repeated word, as in a chopped
    passage of filler, is not a seed phrase)."""
    for m in SEED_BARE_RE.finditer(text):
        w = re.findall(r"[a-z]+", m.group())
        if len(set(w)) >= len(w) - 1:
            return True
    return False


def shape_hit(text: str) -> bool:
    """The PRIV-1 shapes on already-normalized text: see CRED_RE, _table_hit, the seed rules, SSN_RES."""
    # cheap substring tests first: a long line with none of the words or digits never reaches a regex
    has_digit = DIGIT_RE.search(text) is not None
    return ((("pw" in text or "pin" in text or "pass" in text) and bool(CRED_RE.search(text)))
            or ("|" in text and _table_hit(text))
            or bool(SEED_LABEL_RE.search(text)) or _bare_seed(text)
            or ("mii" in text and bool(PEM_BLOB_RE.search(text)))
            or ("login" in text and bool(LOGIN_RE.search(text)))
            or (has_digit and any(r.search(text) for r in SSN_RES)))


def has_secret(text: str) -> bool:
    """Scans normalize_for_scan(text). Card-number check runs on the scrubbed text
    (dates/URLs/uuids removed); the keyword and token checks run on the unscrubbed text."""
    luhn = not NON_ASCII_DIGIT_RE.search(text)
    bare = normalize_for_scan(ZERO_WIDTH_RE.sub("", text)) if not text.isascii() else None
    text = normalize_for_scan(text)
    return (card_hit(text, luhn) or bool(WORD_RE.search(text))
            or _token_hit(text) or shape_hit(text)
            or (bare is not None and bare != text and (_token_hit(bare) or bool(WORD_RE.search(bare)))))


def secret_spans(text: str, path):
    """[(start, end)] lines withheld when only parts of the file hold secret-shaped text, else None (hold it whole)."""
    import toc_search
    clean, spans = toc_search.withhold_secret_sections(text, str(path), has_secret)
    return spans if clean is not None else None


def clean_text(text: str, path: str):
    """The text that may leave this machine: the file with each secret-shaped section withheld (line numbers kept),
    or None when the file must be held whole (see toc_search.withhold_secret_sections)."""
    if not has_secret(text):
        return text
    import toc_search
    return toc_search.withhold_secret_sections(text, str(path), has_secret)[0]


# Evidence that is judged (a worktree diff, a file a claim is checked against) may carry
# secret-shaped test fixtures: a card scanner's fake card numbers, a redaction test's sample
# key. Refusing the whole request left such a change uncheckable. The scanner finds where a
# secret starts (a card number, a token, a password assignment, a key's BEGIN line) but not
# its extent: the rest of it can sit beside the hit, on the lines after it (a wrapped token, a
# key body, a concatenated value) or before it in a hunk. No span inside a file is provably
# clean, so evidence is judged file by file: every section of a file, across all the evidence
# (a diff may show one file twice, committed and uncommitted, under an old and a new name, or
# in two patches), is withheld whole when any of them scans as a secret, real and fake values
# alike, and every other file is sent as it is. An evidence item that is not exactly git's diff
# output (text outside a diff, a hunk that ends early) counts as one file. The promise is per file: a file's changes go out only when the
# scanner passes all of them. A secret cut into two files, with no marker in the second, is out
# of reach of any per-file scan, as it was before. Claims and drafts are never masked (they are
# refused), and ask() keeps its full scan.
SECRET_WITHHELD = "[secret-shaped text: {n} line(s) withheld here; nothing in them can be checked]"
_FILE_START_RE = re.compile(r"diff --(?:git|cc|combined) ")
_FILE_NAME_RE = re.compile(r"^(?:--- |\+\+\+ |rename from |rename to |copy from |copy to |diff --(?:cc|combined) )(.+)$")
# The lines git writes before a file's first hunk; a held file keeps only these.
_HEADER_RE = re.compile(r"(?:index |--- |\+\+\+ |new file mode |deleted file mode |old mode |new mode "
                        r"|similarity index |dissimilarity index |rename from |rename to |copy from |copy to "
                        r"|Binary files )")
_HUNK_RE = re.compile(r"@@ -\d+(?:,(\d+))? \+\d+(?:,(\d+))? @@")


def _flagged(text: str, luhn: bool) -> bool:
    """has_secret, with the card check's Luhn test off when the whole evidence had it off (a
    non-ASCII digit anywhere), so a part is flagged whenever it adds to the evidence's hit."""
    return has_secret(text) or (not luhn and card_hit(normalize_for_scan(text), False))


def _diff_parts(lines: list) -> list:
    """One text cut into ("file", lines, head) sections, each exactly as git writes one (the
    diff line, header lines, then hunks read by the line counts in their @@ lines; a combined
    @@@ hunk runs to the next diff line), and ("prose", lines, []) runs of anything else. A
    section whose hunk ends before its counts do is ("broken", lines, head): what follows it
    may still be its text."""
    parts, prose, i, n = [], [], 0, len(lines)
    while i < n:
        if not _FILE_START_RE.match(lines[i]):
            prose.append(lines[i])
            i += 1
            continue
        if prose:
            parts.append(("prose", prose, []))
            prose = []
        j = i + 1
        while j < n and _HEADER_RE.match(lines[j]):
            j += 1
        head_end, old, new = j, 0, 0
        while j < n:
            if lines[j].startswith("@@@") and not lines[i].startswith("diff --git "):
                j += 1
                while j < n and not _FILE_START_RE.match(lines[j]):
                    j += 1
                break
            m = _HUNK_RE.match(lines[j])
            if not m:
                break
            old, new = int(m.group(1) or 1), int(m.group(2) or 1)
            j += 1
            while j < n and (old > 0 or new > 0):
                c = lines[j][:1]
                if c in (" ", ""):  # a context line (its space stripped by some tools)
                    old, new = old - 1, new - 1
                elif c == "-":
                    old -= 1
                elif c == "+":
                    new -= 1
                elif c != "\\":
                    break
                j += 1
            while j < n and lines[j].startswith("\\"):  # "\ No newline at end of file"
                j += 1
            if old > 0 or new > 0:
                break
        kind = "broken" if (old > 0 or new > 0) else "file"
        parts.append((kind, lines[i:j], lines[i:head_end]))
        i = j
    if prose:
        parts.append(("prose", prose, []))
    return parts


def _file_keys(head: list) -> set:
    """What ties diff sections to one file: the diff line itself, the two names of a diff --git
    line (split at each " b/", or in the middle when both halves match, as with no prefix), and
    every name in the header (---, +++, rename, copy and diff --cc lines), with and without a
    one-letter a/, b/, i/, w/ prefix. Sharing any key joins two sections; joining too much only
    withholds more."""
    keys = {head[0]}
    if head[0].startswith("diff --git "):
        rest = head[0][len("diff --git "):].rstrip("\r")
        cuts = [m.start() for m in re.finditer(r" [a-z]/", rest)]
        if len(rest) % 2 and rest[:len(rest) // 2] == rest[len(rest) // 2 + 1:]:
            cuts.append(len(rest) // 2)
        for cut in cuts:
            for name in (rest[:cut], rest[cut + 1:]):
                keys |= {name.strip('"'), re.sub(r"^[a-z]/", "", name.strip('"'))}
    for line in head:
        m = _FILE_NAME_RE.match(line)
        if m:
            name = m.group(1).rstrip("\t\r").strip('"')
            if name != "/dev/null":
                keys |= {name, re.sub(r"^[a-z]/", "", name)}
    return keys


def _file_name(head: list) -> str:
    name = next((m.group(1).rstrip("\t\r").strip('"') for line in reversed(head)
                 if (m := _FILE_NAME_RE.match(line)) and "/dev/null" not in line), "a file")
    return re.sub(r"^[a-z]/", "", name)


def mask_evidence(items: list):
    """([(path, masked_text or None)], withheld) for evidence items [(path, text)], judged
    together: each file whose text anywhere in the evidence scans as a secret is replaced, in
    every section, by its clean header lines and one SECRET_WITHHELD line; an item's text
    outside any diff is one file. withheld names what was held back. An item left with nothing
    judgeable, or still scanning as a secret, comes back as None: the caller drops it."""
    luhn = not any(NON_ASCII_DIGIT_RE.search(text or "") for _, text in items)
    if not any(_flagged(text or "", luhn) for _, text in items):
        return list(items), []
    split = []
    for path, text in items:
        text = text or ""
        ends_in_newline = text.endswith("\n")
        split.append((ends_in_newline, _diff_parts((text[:-1] if ends_in_newline else text).split("\n"))))
    flat = [(k, part) for k, (_nl, parts) in enumerate(split) for part in parts]
    group = list(range(len(flat)))

    def root(g):
        while group[g] != g:
            group[g] = group[group[g]]
            g = group[g]
        return g

    # An item that is not exactly git's diff output (text outside a diff: a notes file, tool
    # output around a diff; or a hunk that ends before its counts) is one file: any text in it
    # may belong to any file in it. A build-cycle worktree diff never has such text.
    loose = {k for k, (kind, _l, _h) in flat if kind != "file"}
    owner = {}
    for g, (k, (kind, _lines, head)) in enumerate(flat):
        keys = {("item", k)} if k in loose else set()
        for key in keys | (_file_keys(head) if kind != "prose" else set()):
            group[root(g)] = root(owner.setdefault(key, g))
    held = {root(g) for g, (_k, (_kind, lines, _h)) in enumerate(flat) if _flagged("\n".join(lines), luhn)}
    out, withheld, g = [], [], 0
    for (path, _text), (ends_in_newline, parts) in zip(items, split):
        lines, kept = [], False
        for kind, part, head in parts:
            if root(g) in held:
                head = [] if any(_flagged(line, luhn) for line in head) else head
                name = _file_name(head) if kind != "prose" else path
                if name not in withheld:
                    withheld.append(name)
                lines += head + [SECRET_WITHHELD.format(n=len(part) - len(head))]
            else:
                lines += part
                kept = True
            g += 1
        masked = "\n".join(lines) + ("\n" if ends_in_newline else "")
        if not kept or has_secret(masked):
            masked = None
            if path not in withheld:
                withheld.append(path)
        out.append((path, masked))
    return out, withheld


def mask_secrets(text: str, path: str = "the text"):
    """mask_evidence for one text: (masked_text or None, withheld)."""
    items, withheld = mask_evidence([(path, text)])
    return items[0][1], withheld


# The WORD_RE/GENERIC_RE keyword checks above only fire in a key=value, key:value,
# or "key is value" shape -- prose or a plain word is not a secret. A file NAME or
# PATH is different: nobody writes a "password: <value>" line as a filename, they write
# password-hunter2xyz-notes.md, so the same keywords glued to other characters with
# a "-"/"_" joiner are treated as secret-shaped there. Requires a non-alnum (or
# start-of-segment) boundary before the keyword (so "tokenizer.py" does not
# false-positive) AND the token immediately glued on after the joiner to carry a
# digit, the way an actual secret value does ("hunter2xyz", "prod789") -- a plain
# word after the joiner ("secret_held_does_not_save", a test's own tmp dir name,
# "token_metrics") is prose, not a leaked value, and must not be flagged.
PATH_SECRET_KEYWORDS = r"(?:password|passwd|secret|token|api[_-]?key|private[_-]?key)"
PATH_SECRET_RE = re.compile(
    rf"(?<![0-9A-Za-z]){PATH_SECRET_KEYWORDS}[-_\u2010-\u2015](?=[A-Za-z0-9]*[0-9])[A-Za-z0-9]+(?:[-_][A-Za-z0-9]+)*",
    re.I)


def path_has_secret(text: str) -> bool:
    """True when any segment of a path/filename string looks like it carries a
    secret keyword glued to a value, e.g. 'password-hunter2xyz-notes.md'."""
    return bool(PATH_SECRET_RE.search(text or ""))


def redact_path_secrets(text: str) -> str:
    """Replace every secret-keyword-shaped run in a path/filename string with
    '<keyword>-[REDACTED]', leaving the rest of the path (directories, extension)
    intact. No-op when nothing matches."""
    def _sub(m):
        kw = re.match(PATH_SECRET_KEYWORDS, m.group(0), re.I).group(0).lower()
        return f"{kw}-[REDACTED]"
    return PATH_SECRET_RE.sub(_sub, text or "")


# Fields the tool builds itself (hashes, ids, pointer names, engine uuids); never user text, so never scanned.
MACHINE_KEYS = frozenset({"sha256", "id", "sourceId", "rootId", "children", "pointer", "principals", "ticket", "attemptId"})


def payload_has_secret(obj) -> bool:
    """has_secret over every user-text string inside a request payload (dicts, lists, tuples);
    values under MACHINE_KEYS are skipped."""
    if isinstance(obj, str):
        return has_secret(obj)
    if isinstance(obj, dict):
        return any(payload_has_secret(k) or (k not in MACHINE_KEYS and payload_has_secret(v))
                   for k, v in obj.items())
    if isinstance(obj, (list, tuple)):
        return any(payload_has_secret(v) for v in obj)
    return False


def is_worktree_copy(path: Path, root: Path) -> bool:
    """A file inside a git worktree copy found UNDER `root` (a `.claude/worktrees/` folder, or a
    folder whose `.git` is a file pointing into another repo's .git/worktrees/) is a stale duplicate
    of a repo or brain met by a broad sweep: one agent once carried 23 pointers of a Claude
    worktree's copy of its own brain. Only folders below `root` count: a root that is itself a
    worktree (or sits inside one) was pointed at on purpose, so its files connect. A submodule's
    .git file (.git/modules/) is not a worktree."""
    try:
        parts = path.relative_to(root).parts[:-1]
    except ValueError:
        return False
    if any(a == ".claude" and b == "worktrees" for a, b in zip(parts, parts[1:])):
        return True
    for i in range(1, len(parts) + 1):
        g = root.joinpath(*parts[:i]) / ".git"
        try:
            if g.is_file() and "/worktrees/" in g.read_text(errors="replace"):
                return True
        except OSError:
            pass
    return False


def _stat_bases(folders) -> list:
    """[(real path, os.stat)] of the folders that exist, for _within."""
    out = []
    for f in folders:
        real = os.path.realpath(f)
        try:
            out.append((real, os.stat(real)))
        except OSError:
            pass
    return out


def _within(path, bases: list) -> bool:
    """Is `path` under one of `bases` (from _stat_bases)? The string test settles most; the fallback walks up
    the path comparing file identity, so case spellings on a case-insensitive disk are not told apart."""
    p = str(path)
    if any(p == b or p.startswith(b.rstrip(os.sep) + os.sep) for b, _ in bases):
        return True
    while True:
        try:
            st = os.stat(p)
        except OSError:
            return False
        if any(os.path.samestat(st, bst) for _, bst in bases):
            return True
        up = os.path.dirname(p)
        if up == p:
            return False
        p = up


def walk_md(root: Path, no_recurse: bool = False, others: list = None, extensions=CONNECTABLE_EXTENSIONS, trace: dict = None, excludes: list = None, allow: list = None):
    """Markdown files under `root`, sorted, plus resolved folder symlink targets. When `others` is a list,
    it also receives what connect reports about files of other types, ready to tally as
    (key, path under root, reason, label, count): one entry per file outside the skipped folders, and one
    per skipped folder (node_modules/, documents/) with its count. Nothing hidden is reported (a hidden file,
    anything in a hidden folder). That is decided once per folder, so a folder of tens of thousands of files
    costs no path work per file. The caller reports them; none connect.
    Path.rglob does not descend into a symlinked folder (Python 3.12), which silently dropped every
    symlinked skill folder from a skills root; os.walk(followlinks=True) does, with a guard so a link
    loop is walked once. `trace` (a dict) receives "link_dirs" (the folder each returned link sat in, parallel to
    the links) and "dups" (the folders skipped as already walked), so a caller can reuse this walk for a root inside it.
    `excludes` (connect's --exclude, trailing slashes already stripped) keeps the walk out of a folder they name.
    A second path to such a folder, or into it, is then skipped exactly when a walk without `excludes` would have taken
    the excluded path first, so the updater (which prunes here) and connect (which filters afterwards) list the same files.
    A folder symlink is followed when its real path is under `root`, a folder in `allow` (the other connected
    roots and --allow-target folders) or the user's home folder (installed skills are links into a release
    folder under home). A link that leaves all of them (a temp folder, /Applications, another volume) is not
    walked, so a connect never wanders outside what the user named; each one is added to trace["skipped_links"]
    for the caller to say. Containment is by file identity, so a link spelled in another case on a
    case-insensitive disk still counts as inside. A FILE symlink is unchanged: it is listed and inventory()
    judges its target against the roots and allow-targets (the "link" skip).
    """
    def note_others(real_dir, rel_parts, real_parts, names):
        # A folder is hidden or skipped by its path under the root or by its real path (a link into
        # documents/ is still documents/), the same two views the .md rule in inventory() uses.
        parts = rel_parts + real_parts
        if others is None or any(x.startswith(".") for x in parts):
            return
        names = [n for n in names if not n.startswith(".") and not n.lower().endswith(tuple(extensions))]
        if not names:
            return
        rel_dir = "/".join(rel_parts)
        folder = skipped_folder(parts)   # no hidden part is left, so this is a vault or generated folder
        if folder:
            others.append(((real_dir, ""), rel_dir, "folder_other", folder + "/", len(names)))
        else:
            others.extend(((real_dir, n), f"{rel_dir}/{n}" if rel_dir else n, "types", extension_label(n), 1)
                          for n in names)

    if no_recurse:
        kids = sorted(p for p in root.iterdir() if p.is_file())
        note_others(os.path.realpath(root), (), (), [p.name for p in kids])
        return [p for p in kids if p.name.lower().endswith(tuple(extensions))], []
    out, linked, walked = [], [], set()
    pruned = []  # (real path of an excluded folder, the folders beside it that are walked before it)
    real_root = os.path.realpath(root)
    inside = _stat_bases([real_root] + list(allow or []) + [os.path.expanduser("~")])
    for dirpath, dirnames, filenames in os.walk(root, followlinks=True):
        real = os.path.realpath(dirpath)
        if real in walked or any((real + os.sep).startswith(x + os.sep) and not (dirpath + os.sep).startswith(before)
                                 for x, before in pruned):
            dirnames[:] = []
            if trace is not None:
                trace.setdefault("dups", []).append(dirpath)
            continue
        walked.add(real)
        if excludes:
            rel_dir = os.path.relpath(dirpath, root)
            kept = []
            for d in dirnames:
                if _excluded(d if rel_dir == "." else f"{rel_dir.replace(os.sep, '/')}/{d}", excludes):
                    x = os.path.realpath(os.path.join(dirpath, d))
                    if x not in walked:  # (an excluded link back to a folder already walked hides nothing)
                        pruned.append((x, tuple(os.path.join(dirpath, k) + os.sep for k in kept)))
                else:
                    kept.append(d)
            dirnames[:] = kept
        new = []
        for d in list(dirnames):
            if os.path.islink(os.path.join(dirpath, d)):
                target = Path(os.path.realpath(os.path.join(dirpath, d)))
                if _within(target, inside):
                    new.append(target)
                else:
                    dirnames.remove(d)   # a link out of every connected folder and home is not walked
                    if trace is not None:
                        trace.setdefault("skipped_links", []).append(os.path.join(dirpath, d))
        linked += new
        if trace is not None:
            trace.setdefault("link_dirs", []).extend([dirpath] * len(new))
        out += [Path(dirpath) / n for n in filenames if n.lower().endswith(tuple(extensions))]
        rel, real_rel = os.path.relpath(dirpath, root), os.path.relpath(real, real_root)
        note_others(real, () if rel == "." else tuple(rel.split(os.sep)),
                    () if real_rel == "." or real_rel.split(os.sep)[0] == ".." else tuple(real_rel.split(os.sep)),
                    filenames)
    return sorted(out), linked


# Every .md file a DEFAULT rule leaves out of a connect, and every file of another type that is not
# hidden, is counted under one of these reasons: (what, way in), the way in empty where there is none.
# One reason is one "  SKIP  N what; way in" line (counts plus folder names and extensions, never file
# names or paths) and one {kind, what, count, way_in} row of --json, where the kind is the reason's key
# (the list in the docstring). Files the user's own flags leave out
# (--name, --exclude, --no-recurse) are never counted. Dict order is print order.
SKIP_REASONS = {
    "link": ("linked file(s) point outside every --root", "add --allow-target FOLDER to admit them"),
    "linkdir": ("folder link(s) lead outside your home folder and were not looked at", "connect the target as its own set, or add --allow-target FOLDER"),
    "name": (".md file(s) with backup or credential-style names (.bak, logins, *-secret); never connected", ""),
    "folder": (".md file(s) in folders skipped by default: {names}",
               "to connect one, connect that folder as its own set (--root FOLDER --pointer NEW-NAME)"),
    "folder_other": ("file(s) of other types in folders skipped by default: {names}", "only .md files connect"),
    "hidden": ("hidden .md file(s)", "rename to connect"),
    "dataset": ("file(s) in prepared dataset copies (.local/retrieval-datasets/)",
                "they connect through their own dataset pointer"),
    "test": ("test/scratch output file(s) (e.g. *superjev-test*, ops/sj*/)", "name one exactly with --name to connect it"),
    "worktree": ("file(s) inside git worktree copies (.claude/worktrees/ or a worktree checkout)", ""),
    "empty": ("empty .md file(s)", ""),
    "types": ("file(s) of other types ({names})", "only .md files connect"),
}
SKIP_NAMES_SHOWN = 5  # folders or extensions named per line; the rest is "+K more"


def skipped_folder(parts):
    """The first folder name in `parts` that a default rule skips (a vault, generated or hidden folder), else None."""
    return next((x for x in parts if x.casefold() in SKIP_PARTS or x.startswith(".")), None)


# The only extensions a SKIP line names. What follows a file name's last dot can be part of the name
# (a person, a client, an account number), and the line never prints names: any other suffix, and a
# name with no dot, is counted as "other".
KNOWN_EXTENSIONS = frozenset(
    ".pdf .doc .docx .rtf .odt .txt .csv .tsv .xls .xlsx .ods .ppt .pptx .key .pages .numbers .epub "
    ".json .jsonl .yaml .yml .toml .xml .html .htm .ini .log .ipynb .sql .sh "
    ".py .js .ts .tsx .jsx .go .rs .rb .java .c .h .cpp .cs .php .swift .kt "
    ".png .jpg .jpeg .gif .svg .webp .heic .mp3 .mp4 .mov .wav .zip .tar .gz".split())


def extension_label(name: str) -> str:
    """The file's extension when it is on KNOWN_EXTENSIONS (".py"), else "other"."""
    ext = os.path.splitext(name)[1].lower()
    return ext if ext in KNOWN_EXTENSIONS else "other"


def link_dir_line(pointer: str, link: str) -> str:
    return (f"HELD  {pointer}: the folder link {link} leads outside your home folder and was not looked at "
            "(connect its target as its own set, or add --allow-target FOLDER)")


def skip_rows(skips: dict, extensions=CONNECTABLE_EXTENSIONS) -> list:
    """One {kind, what, count, way_in} row per reason in `skips` ({reason: {folder or extension: count}}), in print
    order; way_in is left out where the reason has none."""
    rows = []
    for reason, (what, way_in) in SKIP_REASONS.items():
        counts = skips.get(reason)
        if not counts:
            continue
        ranked = sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))
        fmt = "{} ({})" if reason.startswith("folder") else "{} {}"
        names = ", ".join(fmt.format(k, n) for k, n in ranked[:SKIP_NAMES_SHOWN])
        if len(ranked) > SKIP_NAMES_SHOWN:
            names += f", +{len(ranked) - SKIP_NAMES_SHOWN} more"
        if tuple(extensions) != CONNECTABLE_EXTENSIONS:
            way_in = way_in.replace("only .md files connect", f"only {', '.join(extensions)} files connect")
        rows.append({"kind": reason, "what": what.format(names=names), "count": sum(counts.values()),
                     **({"way_in": way_in} if way_in else {})})
    return rows


def print_skips(rows: list) -> None:
    """One SKIP line per row; --json prints the same rows."""
    for r in rows:
        print(f"  SKIP  {r['count']} {r['what']}" + (f"; {r['way_in']}" if "way_in" in r else ""))


def inventory(roots: list, excludes: list = None, no_recurse: bool = False,
              names: list = None, allow_targets: list = None, extensions=CONNECTABLE_EXTENSIONS):
    """Union of Markdown files under `roots`, in root order then sorted-per-root order. Each file is counted once
    even if reachable through more than one root. A file the secret scan holds, or one over CEILING_BYTES
    ("too big, split it"), is listed in `held` and never connected: there is no override.
    A symlinked file is judged on its target too: the target must sit under a root or an `allow_targets`
    folder (--allow-target) and pass the same name/folder/secret-name checks, so a link cannot reach profile/,
    logins.md or any other file the roots would never have admitted."""
    bases = [Path(r).resolve() for r in list(roots) + list(allow_targets or [])]
    excludes = [e.strip("/") for e in (excludes or []) if e.strip("/")]
    files, held, seen = [], [], set()
    skips, counted = {}, set()
    _RESULT["linkdirs"] = []   # folder links not walked, for a caller that reports them (heal notes)

    def skip(key, reason, label="", n=1):
        """Tally what a default rule leaves out, once per physical file even when a link or a second
        root reaches it: `key` is the file's resolved path (a folder's, with a count, for a skipped folder)."""
        if key not in counted:
            counted.add(key)
            tally = skips.setdefault(reason, {})
            tally[label] = tally.get(label, 0) + n

    for root in roots:
        others = [] if not names else None  # other file types are reported only when nothing narrows by name
        tr = {}
        glob_iter, linked = walk_md(root, no_recurse, others, extensions, trace=tr, allow=bases)
        for link in tr.get("skipped_links", []):
            skip(Path(link), "linkdir")
            if link not in _RESULT["linkdirs"]:
                _RESULT["linkdirs"].append(link)
        for key, rel, reason, label, n in others or []:
            if not _excluded(rel, excludes):
                skip(key, reason, label, n)
        # A folder symlinked inside a root was placed there on purpose (install.sh links the Super Jev
        # skills into ~/.claude/skills), so its target is admitted like a root, unless it is a vault folder.
        bases += [t for t in linked if not SKIP_PARTS.intersection(x.casefold() for x in t.parts)]
        for p in glob_iter:
            rp = p.resolve()
            if rp in seen:
                continue
            if credential_suffix(p.name) or credential_suffix(rp.name):
                held.append((str(p), 'credential/key file suffix; cannot be overridden'))
                continue
            # Case-insensitive: 225 of 315 fleet skills name the entry file skill.md, not SKILL.md.
            if names and not any(fnmatch.fnmatch(p.name.lower(), n.lower()) for n in names):
                continue
            rel = p.relative_to(root).as_posix()
            if _excluded(rel, excludes):
                continue
            # From here on a default rule decides; the first one that matches is the one counted.
            base = next((b for b in bases if rp.is_relative_to(b)), None)
            if base is None:
                skip(rp, "link")
                continue
            if any(".bak" in n or Path(n).stem == "logins" or Path(n).stem.endswith("-secret") for n in (p.name.casefold(), rp.name.casefold())):
                if p.suffix.lower() in CONNECTABLE_EXTENSIONS:
                    skip(rp, "name")
                else:  # a file the person asked for by suffix is named, never silently skipped
                    held.append((str(p), "backup or credential-style file name; cannot be overridden"))
                continue
            folder = skipped_folder(p.relative_to(root).parts[:-1] + rp.relative_to(base).parts[:-1])
            if folder:
                skip(rp, "folder", folder + "/")
                continue
            if p.name.startswith(".") or rp.name.startswith("."):
                skip(rp, "hidden")
                continue
            if is_bench_dataset(str(rp)):
                skip(rp, "dataset")
                continue
            if is_test_material(rel, named_exactly(p.name, names)):
                skip(rp, "test")
                continue
            if is_worktree_copy(p.absolute(), root.absolute()) or is_worktree_copy(rp, base):
                skip(rp, "worktree")
                continue
            b = p.read_bytes()
            if not b.strip():
                skip(rp, "empty")
                continue
            seen.add(rp)
            if len(b) > CEILING_BYTES:
                held.append((str(p), f"over size ceiling ({len(b):,} bytes, max {CEILING_BYTES:,}); "
                                     "too big, split it into smaller "
                                     + ("files" if tuple(extensions) != CONNECTABLE_EXTENSIONS
                                        else ".md files, e.g. one per ## section"))); continue
            if b"\x00" in b:
                held.append((str(p), "binary file (contains null bytes), not text; skipped")); continue
            try:
                text = b.decode("utf-8")
            except UnicodeDecodeError:
                held.append((str(p), "not UTF-8 text; re-save it as UTF-8 to connect it")); continue
            if any(ord(c) < 32 and c not in '\n\r\t' for c in text):
                held.append((str(p), "binary/control-character content, not text; skipped")); continue
            if has_secret(text):
                # Whole-file hold: the connect backend re-reads and stores the raw file, so a
                # section hold here could not keep the secret lines out of it.
                spans = secret_spans(text, p)
                where = (" (lines " + ", ".join(f"{a}-{b}" for a, b in spans) + ")") if spans else ""
                held.append((str(p), f"card/password-like text{where}; {SECRET_NOT_APPROVABLE}")); continue
            if path_has_secret(p.name) or path_has_secret(rp.name):
                held.append((str(p), f"secret-keyword-like file name; {SECRET_NOT_APPROVABLE}")); continue
            files.append(p)
    # What a vault folder (profile/, documents/) holds back, as folder -> count: a watched pointer says it.
    _RESULT["vault"] = {k: n for k, n in skips.get("folder", {}).items() if k.rstrip("/").casefold() in VAULT_NAMES}
    _RESULT["skipped"] = skip_rows(skips, extensions)
    print_skips(_RESULT["skipped"])
    return files, held


def secret_detail(p: Path):
    """First matching line for a secret-pattern hold, with digits masked. Returns the pattern type and line
    number for review; never returns the raw matched text."""
    try:
        text = p.read_text(errors="replace")
    except Exception:
        return None
    for i, line in enumerate(text.splitlines(), start=1):
        if card_hit(line):
            return {"type": "card-number-like digits", "line": i, "masked": re.sub(r"\d", "#", line)}
        if WORD_RE.search(line):
            return {"type": "password/api-key keyword", "line": i, "masked": re.sub(r"\d", "#", line)}
        if _token_hit(line):
            return {"type": "token/key-like text", "line": i, "masked": re.sub(r"[A-Za-z0-9]", "#", line)}
    return None


def split_parts(ordered: list, limit: int, part_bytes: int = None) -> list:
    """Files in order, cut into parts of at most `limit` files and `part_bytes` bytes (PART_BYTES)."""
    part_bytes = PART_BYTES if part_bytes is None else part_bytes
    parts, cur, size = [], [], 0
    for p in ordered:
        n = Path(p).stat().st_size if Path(p).exists() else 0
        if cur and (len(cur) >= limit or size + n > part_bytes):
            parts.append(cur); cur, size = [], 0
        cur.append(p); size += n
    if cur:
        parts.append(cur)
    return parts


def write_held_txt(pointer: str, held: list) -> None:
    if not held:
        # A run that holds nothing clears the last run's list, or a fixed file reads as still held.
        (CACHE_DIR / f"{pointer}-held.txt").unlink(missing_ok=True)
        return
    lines = []
    for p, why in held:
        lines.append(f"{p}\t{why}")
        if "card/password" in why:
            d = secret_detail(Path(p))
            if d:
                lines.append(f"    pattern={d['type']}  line={d['line']}  masked={d['masked']}")
    (CACHE_DIR / f"{pointer}-held.txt").write_text("\n".join(lines) + "\n")
    _record_written(CACHE_DIR / f"{pointer}-held.txt")


EXCERPT_HEADS = 15
EXCERPT_MORE_HEADS = 10
SAMPLE_OVER = 12_000
SAMPLES = 8
SAMPLE_CHARS = 350


def excerpt(p: Path) -> dict:
    """What the writer reads of one file: its headings and first 1,200 characters, plus, for a big
    file, headings and short passages taken evenly across the rest. The gate judges the whole file,
    so a writer that saw only the top described only the top (a 37 KB changelog drafted as its
    oldest versions) and was refused. The first 15 headings and the start stay exactly as before,
    so builtin_writer's quote rebuilds identically; the added part is bounded (at most 10 headings,
    8 x 350 characters) whatever the file's size."""
    text = p.read_text(errors="replace")
    all_heads = [l.strip() for l in text.splitlines()
                 if l.startswith("#")]
    heads = all_heads[:EXCERPT_HEADS]
    rest = all_heads[EXCERPT_HEADS:]
    if len(rest) > EXCERPT_MORE_HEADS:
        rest = [rest[i * len(rest) // EXCERPT_MORE_HEADS] for i in range(EXCERPT_MORE_HEADS - 1)] + [rest[-1]]
    heads += [h[:200] for h in rest]
    out = {"path": str(p), "headings": heads, "start": text[:1200]}
    if len(text) > SAMPLE_OVER:
        samples, span = [], len(text) - 1200
        for i in range(SAMPLES):
            # Start each passage at a line start, so it opens on a heading or bullet, not mid-word.
            pos = text.find("\n", 1200 + i * span // SAMPLES) + 1
            if pos <= 0 or (samples and pos < samples[-1][0] + SAMPLE_CHARS):
                continue
            chunk = text[pos:pos + SAMPLE_CHARS]
            if pos + SAMPLE_CHARS < len(text):
                cut = max(chunk.rfind("\n"), chunk.rfind(" "))
                chunk = chunk[:cut] if cut > 0 else chunk
            if chunk.strip():
                samples.append((pos, chunk.strip()))
        out["samples"] = [c for _pos, c in samples]
    return out


class WriterError(RuntimeError):
    """The external description writer did not produce a usable response."""


class InvalidJSONError(WriterError):
    """The writer ran but its output was not a JSON array (a batch-local problem, not a dead writer)."""


def writer(items: list, model: str, feedback: dict | None = None, command: list[str] | None = None) -> dict:
    """Run a writer that reads the prompt from stdin and returns a JSON array on stdout."""
    fb = ""
    if feedback:
        fb = ("\nPrevious drafts were REJECTED by a fact checker for these paths; write more literally from the file "
              "and do not claim anything not in it:\n" + json.dumps(feedback, indent=1))
    prompt = (
        "You write catalog descriptions for files. For EACH file below, return one JSON object with keys "
        "path, description, question, kind, status, as_of, subject.\n"
        "description: one factual sentence, at most 40 words, naming the main topics and purpose exactly as the file "
        "shows them; no praise, no guessing beyond the excerpt and headings; if the file is a stub or pointer, say so. "
        "A long file also has samples, short passages taken evenly across it: describe the whole file, not just "
        "its start.\n"
        "question: one natural question a user would ask that THIS file answers better than any sibling file; mention a "
        "specific detail from it.\n"
        "kind: one of dashboard (a status/tracker page for one campaign or case), playbook, ledger (dated rows), "
        "record, index, pointer, research, note.\n"
        "status: one of active, closed, paper, done, unknown. Use ONLY what the file itself states; 'NOT FILED', "
        "'pending', or 'open' means active; if the file states nothing about status, use unknown.\n"
        "as_of: the date the file itself claims for that status, as YYYY-MM-DD, or unknown if it states none.\n"
        "subject: the ticker, person, case, or topic the file is about, 1 to 4 words.\n"
        "Return ONLY a JSON array, no prose." + fb + "\n\nFILES:\n" + json.dumps(items, indent=1)
    )
    # The one place the writer prompt leaves this machine: scan it here, whoever called. Scan the
    # file text itself, not its JSON form: escaping (\" and \n) turned a safe shell line such as
    # KEY="$(cat file)", which the inventory scan admits, into a key=value hit, and that one file
    # failed every refresh of its pointer.
    if payload_has_secret(items) or payload_has_secret(feedback or {}):
        raise WriterError("the writer prompt contains a secret; not sent")
    argv = command or ["claude", "-p", "--model", model]
    for attempt in range(2):
        try:
            r = subprocess.run(argv, input=prompt, capture_output=True, text=True)
        except OSError as e:
            raise WriterError(f"could not start writer: {e.strerror or e.__class__.__name__}") from e
        if r.returncode:
            raise WriterError(f"writer exited with status {r.returncode}")
        m = re.search(r"\[.*\]", r.stdout, re.S)
        if m:
            try:
                arr = json.loads(m.group(0))
                return {x["path"]: x for x in arr if isinstance(x, dict) and x.get("path")}
            except Exception:
                pass
    raise InvalidJSONError("writer returned invalid JSON after 2 attempts")


BUILTIN_QUOTE_WORDS = 60


def builtin_writer(items: list) -> dict:
    """No-model writer: a description quoted from the file's own headings and first words.

    Used when no claude CLI is installed or with --writer builtin: connecting then makes no model
    call and no judge call (no TypeSafe key is used), except the searches --findability adds. Labels are left unknown; each description is
    checked locally, rebuilt from the file and compared (verdict QUOTED)."""
    out = {}
    for it in items:
        heads = [h.lstrip("#").strip() for h in it["headings"] if h.lstrip("#").strip()]
        body = [l.strip() for l in it["start"].splitlines() if l.strip() and not l.startswith("#")]
        words = " ".join(body).split()[:BUILTIN_QUOTE_WORDS]
        if heads:
            desc = f'This file is titled "{heads[0]}"'
            if len(heads) > 1:
                desc += " with sections " + ", ".join(f'"{h}"' for h in heads[1:5])
            desc += "."
            # Navigation ranks files on their description alone; headings only let it guess
            # (hits flipped to no-candidates, absent facts matched on topic). Quote the body too.
            if words:
                desc += f' It begins: "{" ".join(words)}"'
            question = f"What does {heads[0]} say?"
        else:
            desc = f'This file begins: "{" ".join(words)}"'
            question = f"Which file says {' '.join(words[:8])}?"
        subject = " ".join((heads[0] if heads else Path(it["path"]).stem).split()[:4])
        out[it["path"]] = {"path": it["path"], "description": desc, "question": question,
                           "kind": "unknown", "status": "unknown", "as_of": "unknown",
                           "subject": subject}
    return out


def navigate(pointer: str, principal: str, question: str) -> list:
    """Paths of the ranked candidates. A search that failed (no key, an unreachable judge) raises, so a
    failure is never read as "ranked absent"."""
    out = memory({"action": "navigate", "pointer": pointer, "principal": principal, "question": question})
    if out.get("status") == "error":
        raise RuntimeError(out.get("reason") or out.get("raw") or "the search returned an error")
    return [c.get("originalPath") for c in out.get("candidates", [])]


def connect_outcome(connected: int, held: int, failed: int, note: str = "") -> int:
    """The last line of every run, and its exit code: 0 all connected, 1 something failed, 3 something held.
    A script (or an agent) can never read a run that left files out as a complete connect."""
    print(f"CONNECTED {connected}, HELD {held}, FAILED {failed}" + (f" ({note})" if note else ""))
    return 1 if failed else 3 if held else 0


def _engine_word(answer) -> str:
    """The engine's own short word for what went wrong (its reason or status), never file text."""
    return str((answer or {}).get("reason") or (answer or {}).get("status") or "no answer")[:80]


def refused_line(answer: dict) -> None:
    """The engine's watched-folder refusal, in its own words (it names the pointer and the way to clear it)."""
    if answer.get("reason") == "watched-refused":
        print(f"REFUSED: {answer.get('message')}")


def connect_part(pointer: str, principals: list, part_files: list, cache: dict, shareable: bool = False) -> dict:
    """Preview -> confirm connect for one pointer (a whole pointer or one split part of one).
    Labels ride in the bracketed description only for a file whose stage-2 label gate passed
    (cache["labels_ok"]); a cache entry without that key (pre-two-stage cache) defaults to
    carrying its labels, since it passed under the old single-claim gate. Everything else
    connects on its plain description -- a label problem never drops a file.

    `principals` carries every principal this pointer must stay registered for -- a pointer
    connected under several principals (e.g. me + work) must repeat all of
    them on every reconnect, or the harness sees the request as narrowing its scope and
    refuses with "scope-change"."""
    sources = []
    for p in part_files:
        c = cache[str(p)]
        if c.get("labels_ok", True):
            desc = labeled_description(c["description"], {
                "kind": c.get("kind", "unknown"),
                "status": c.get("status", "unknown"),
                "as_of": c.get("as_of", "unknown"),
                "subject": c.get("subject", "unknown"),
            })
        else:
            desc = c["description"]
        sources.append({"path": str(p), "description": desc})
    held = [s["path"] for s in sources if payload_has_secret(s)]
    if held:
        print(f"connect held for {pointer}: secret-like text in {', '.join(held)}; not sent")
        return {"connected": False, "why": "secret-like text in the description; not sent"}
    req = {"action": "connect", "pointer": pointer, "principals": list(principals), "sources": sources}
    if shareable:
        req["shareable"] = True
    # Whether the pointer exists is asked of EVERY principal, not just the first: a part that one
    # of them cannot see yet (never shared to it) still exists, and a fresh connect of it fails
    # "already-connected" on every refresh and heal. Refresh it in the scope it has, then widen.
    seen_by = [p for p in principals
               if any((x.get("pointer") if isinstance(x, dict) else x) == pointer
                      for x in memory({"action": "panel", "principal": p}).get("pointers", []))]
    widen_to = None
    if seen_by:
        req["replace"] = True
        print(f"WARNING: replace:true on pointer {pointer} rotates that pointer's approved answers")
        if set(seen_by) != set(principals):
            widen_to = list(principals)
            req["principals"] = seen_by
    prev = memory(req)
    refused_line(prev)
    if prev.get("status") != "preparation-required":
        print(f"connect preview failed for {pointer}:", json.dumps(prev)[:300])
        return {"connected": False, "why": f"connect preview failed ({_engine_word(prev)})"}
    # The backend echoes each path in realpath form: a symlinked file (a skill folder whose SKILL.md
    # links into tools/) came back under its target and crashed the skills reconnect with a KeyError.
    hashes = {os.path.realpath(x["path"]): x["sha256"] for x in prev["sources"]}
    for s in req["sources"]:
        s["sha256"] = hashes[os.path.realpath(s["path"])]
    req["reviewed"] = True
    reg = memory(req)
    wider = reg.get("registeredPrincipals") if reg.get("reason") == "scope-change" else None
    if req.get("replace") and wider:
        # A refresh naming only some of the pointer's principals would narrow it; the harness
        # refuses that, which left the pointer stale. Keep its registered scope instead.
        print(f"refresh: {pointer} is registered for {', '.join(wider)}; reconnecting with all of them")
        principals[:] = list(dict.fromkeys(list(principals) + list(wider)))
        req["principals"] = list(wider)
        reg = memory(req)
    if reg.get("status") == "registered" and widen_to and not set(widen_to) <= set(req["principals"]):
        scope = sorted(set(req["principals"]) | set(widen_to))
        print(f"refresh: {pointer} was registered for {', '.join(req['principals'])} only; "
              f"widening to {', '.join(scope)} like the rest of this connect")
        reg = {**reg, **memory({"action": "register", "pointer": pointer,
                                "dataset": reg.get("dataset") or pointer, "principals": scope})}
    connected = reg.get("status") == "registered"
    refused_line(reg)
    print(f"connect: {reg.get('status')} pointer={reg.get('pointer')} sources={len(reg.get('sources', []))}")
    if not connected:
        print(json.dumps(reg)[:300])
    return {"connected": connected, **({} if connected else {"why": f"the engine did not register it ({_engine_word(reg)})"})}


def load_cache_files(pointer: str) -> dict:
    """Merge prepare-cache/<pointer>.json with any <pointer>-N.json part caches. No provider calls."""
    entries = {}
    if not CACHE_DIR.is_dir():
        return entries
    pat = re.compile(rf"^{re.escape(pointer)}(-\d+)?\.json$")
    for p in sorted(CACHE_DIR.glob(f"{pointer}*.json")):
        if not pat.match(p.name):
            continue
        try:
            entries.update(json.loads(p.read_text()))
        except Exception:
            continue
    return entries


def _label_match(c_kind: str, c_status: str, c_as_of: str, c_subject: str, today: date,
                  status: str = None, kind: str = None, within_days: int = None, subject: str = None):
    """Shared filter for one label set against --status/--kind/--subject/--within-days.
    Returns (included, excluded_unknown_date) -- excluded_unknown_date is only meaningful
    when within_days was given and the row was dropped for an unresolvable as_of."""
    if status and c_status != status:
        return False, False
    if kind and c_kind != kind:
        return False, False
    if subject and subject.lower() not in c_subject.lower():
        return False, False
    if within_days is not None:
        try:
            if c_as_of == "unknown" or (today - date.fromisoformat(c_as_of)).days > within_days:
                return False, c_as_of == "unknown"
        except ValueError:
            return False, True
    return True, False


def list_cmd(pointer: str, status: str = None, kind: str = None,
             within_days: int = None, subject: str = None):
    """No-judge local filter over already-gated labels. Returns (rows, excluded_unknown_date)."""
    entries = load_cache_files(pointer)
    today = date.today()
    rows, excluded = [], 0
    for path, c in entries.items():
        if not c.get("pass"):
            continue
        c_kind = c.get("kind", "unknown"); c_status = c.get("status", "unknown")
        c_as_of = c.get("as_of", "unknown"); c_subject = c.get("subject", "unknown")
        ok, exc = _label_match(c_kind, c_status, c_as_of, c_subject, today, status, kind, within_days, subject)
        if exc:
            excluded += 1
        if not ok:
            continue
        rows.append((c_subject, c_status, c_as_of, c_kind, path))
    rows.sort(key=lambda r: (r[2] != "unknown", r[2]), reverse=True)
    return rows, excluded


def _state_dir(principal: str) -> Path:
    """The shared resolver (dispatch.state_root), the same one ask.py's state_dir uses."""
    from dispatch import state_root
    return state_root() / principal


def manual_label_rows(principal: str, status: str = None, kind: str = None,
                       within_days: int = None, subject: str = None):
    """Scan a principal's ask.py manual records (state-dir manual/*.md) for the same
    kind/status/as_of/subject header lines ask.py --add writes, filtered the same way
    as list_cmd. Path column shows the manual pointer name (<principal>-manual-*), not
    a filesystem path. Never calls the writer, the gate, or memory."""
    manual_dir = _state_dir(principal) / "manual"
    today = date.today()
    rows, excluded = [], 0
    if not manual_dir.is_dir():
        return rows, excluded
    for p in sorted(manual_dir.glob("*.md")):
        labels = {"kind": "unknown", "status": "unknown", "as_of": "unknown", "subject": "unknown"}
        try:
            text = p.read_text(errors="replace")
        except OSError:
            continue
        for line in text.splitlines():
            for key in labels:
                prefix = f"{key}:"
                if line.startswith(prefix):
                    labels[key] = line.split(":", 1)[1].strip()
        ok, exc = _label_match(labels["kind"], labels["status"], labels["as_of"], labels["subject"],
                                today, status, kind, within_days, subject)
        if exc:
            excluded += 1
        if not ok:
            continue
        rows.append((labels["subject"], labels["status"], labels["as_of"], labels["kind"], p.stem))
    return rows, excluded


def keep_unrecorded(report: dict, a) -> None:
    """A report that recorded no principal records the stand-in one only after every part connected.
    A part that failed (e.g. one only another agent may see) must not leave the stand-in as the
    pointer's principal: the next refresh would register that part for it."""
    if getattr(a, "standin", False) and not report.get("connected"):
        report.pop("principal", None); report.pop("principals", None)


class BadExtensions(ValueError):
    """--ext, or an extension list recorded in a recipe, that is not a list of literal non-credential suffixes."""


def checked_suffixes(items) -> list:
    """The suffixes a connect takes: .md plus `items` (lower case, dotted). The one check for --ext and for a
    recorded recipe: a non-list, an empty suffix, a non-literal one or a credential or key suffix is refused by name."""
    if not isinstance(items, (list, tuple)):
        raise BadExtensions(f"extensions {items!r} is not a list of suffixes")
    sfx = [e.strip().lower().lstrip('.') if isinstance(e, str) else e for e in items]
    bad = [repr(e) if not isinstance(e, str) or not e else '.' + e for e in sfx
           if not isinstance(e, str) or not re.fullmatch(r'[a-z0-9]+(?:[.-][a-z0-9]+)*', e) or credential_suffix('.' + e)]
    if bad:
        raise BadExtensions(f"extensions {', '.join(bad) or items!r}: only literal suffixes such as py,ts,sh connect; "
                            "credential and key suffixes never do")
    return list(dict.fromkeys((*CONNECTABLE_EXTENSIONS, *('.' + e for e in sfx))))


def replay_recipe(a) -> None:
    """--refresh replays the pointer's recorded recipe for anything not given on the command line,
    so a refresh never widens a pointer (a missing --no-recurse once grew tools/ to 634 files)."""
    rep = read_report_file(CACHE_DIR / f"{a.pointer}-report.json")
    if rep is None:
        return
    # Whoever named the principal here (auto_heal's asking agent) is only a stand-in: see keep_unrecorded.
    a.standin = not (rep.get("principals") or rep.get("principal"))
    a.watched = rep.get("watched") is True  # a mark is kept across refreshes
    # Only a new root set, --exclude or --no-recurse on the command line rescopes a pinned pointer;
    # a refresh that repeats the recorded roots/excludes (typed by hand or by an older script) must not unpin it.
    new_roots = bool(a.roots and sorted(str(given_path(r)) for r in a.roots) != sorted(rep.get("roots") or []))
    if a.extensions is None:
        a.extensions = checked_suffixes(rep["extensions"]) if rep.get("extensions") is not None else list(CONNECTABLE_EXTENSIONS)
    rescoped = bool((a.excludes and sorted(a.excludes) != sorted(rep.get("excludes") or []))
                    or (a.names and sorted(a.names) != sorted(rep.get("names") or []))
                    or (a.no_recurse and not rep.get("noRecurse"))
                    or new_roots)
    if rescoped:
        a.watched = False  # the mark was checked against the old folders, not these
    a.roots = a.roots or rep.get("roots") or None
    a.principals = a.principals or rep.get("principals") or ([rep["principal"]] if rep.get("principal") else [])
    a.excludes = a.excludes or rep.get("excludes") or []
    # A new root set is a new scope: the old root's --no-recurse does not carry over to it.
    a.no_recurse = a.no_recurse or (not new_roots and bool(rep.get("noRecurse")))
    a.names = a.names or rep.get("names") or []
    a.allow_targets = a.allow_targets or rep.get("allowTargets") or []
    if a.limit is None and isinstance(rep.get("limit"), int):
        a.limit = rep["limit"]
    # The writer is one choice: give any of --writer, --writer-model, --writer-command and the recorded
    # one is replaced whole; give none and it is replayed. A rescope below keeps it too.
    if a.writer is None and a.writer_model is None and a.writer_command is None:
        a.writer, a.writer_model, a.writer_command = (rep.get(k) for k in ("writer", "writerModel", "writerCommand"))
        a.writer = a.writer if a.writer in WRITERS else None
        a.writer_model = a.writer_model if isinstance(a.writer_model, str) else None
        a.writer_command = a.writer_command if isinstance(a.writer_command, str) else None
    # builtin outranks a command when the writer is chosen (main), so it is what the line names too.
    shown = "builtin" if a.writer == "builtin" else a.writer_command or a.writer or "auto"
    print(f"refresh: replaying recorded recipe (roots {len(a.roots or [])}, excludes {a.excludes}, "
          f"extensions {', '.join(a.extensions)}, no-recurse {a.no_recurse}, part size {a.limit or 50}, writer {shown})")
    # A report from before recipes were recorded has no noRecurse key: its root alone would re-inventory
    # the whole (possibly grown) folder, so its recorded file list is the scope instead.
    # The pinned list is re-recorded as scopeFiles so later refreshes stay pinned too.
    if rescoped:
        return
    a.unconnected_new = [p for p in rep.get("unconnectedNew") or [] if isinstance(p, str)]
    a.unconnected_tries = rep.get("unconnectedTries") if isinstance(rep.get("unconnectedTries"), int) else 0
    if isinstance(rep.get("scopeFiles"), list):
        a.legacy_scope = set(rep["scopeFiles"])
    elif "noRecurse" not in rep:
        a.legacy_scope = {str(e[0] if isinstance(e, list) else e)
                          for k in ("approved", "exceptions", "held") for e in rep.get(k) or []}
    if getattr(a, "legacy_scope", None) is not None:
        print(f"refresh: legacy report without a recorded recipe; keeping its {len(a.legacy_scope)} recorded files "
              "(pass --root/--exclude/--no-recurse to rescope)")


def pinned_folders(scope) -> set:
    """The folders a pinned file list connects: a file written later directly in one belongs to it."""
    return {str(Path(f).parent) for f in scope}


# Rebuilt automatically (SKILL.md: keep them out with --exclude so they do not stale a pointer daily).
AUTO_REBUILT = frozenset({"links.md", "index.md"})


def _real(folder) -> str:
    """One spelling per folder: a symlinked or re-cased path is the same folder."""
    return os.path.realpath(folder).casefold()


def vault_folder(folder) -> bool:
    """A folder inside profile/, documents/ or another SKIP_PARTS folder anywhere on its real path.
    The inventory skips those parts only below a root, so a root placed inside one (the
    documents/<person>/medical pointers) is walked; its new files never join on their own."""
    return any(part.casefold() in SKIP_PARTS for part in Path(os.path.realpath(folder)).parts)


def born_after(path, since: float) -> bool:
    """True for a file created after `since` (birth time where the system has one, else last change time)."""
    try:
        st = os.stat(path)
    except OSError:
        return False
    return getattr(st, "st_birthtime", st.st_ctime) > since


def growth_path(pointer: str, cache_dir: Path = None) -> Path:
    return (cache_dir or CACHE_DIR) / "growth" / f"{pointer}.json"


def read_snapshot(pointer: str, cache_dir: Path = None) -> dict | None:
    try:
        snap = json.loads(growth_path(pointer, cache_dir).read_text())
    except (OSError, ValueError):
        return None
    ok = (isinstance(snap, dict) and isinstance(snap.get("since"), (int, float))
          and isinstance(snap.get("present"), list))
    return snap if ok else None


def take_snapshot(pointer: str, scope, paths, others, cache_dir: Path = None, since: float = None,
                  roots=()) -> dict | None:
    """The pinned list's growth snapshot, taken once, the first time its folders are looked at.
    A legacy report never recorded its --exclude, and a birth time cannot tell a note written after
    the connect from one left out on purpose (a write-then-rename save gives it a new one), so every
    connectable file then in a pinned folder but not in the list ("present") is treated as possibly
    left out on purpose: none joins on its own, and its folder only grows once a person has admitted
    every such file (--admit PATH). Only files created after the snapshot join automatically.
    Auto-rebuilt indexes and files another pointer connects never count. `since` is when the walk
    that produced `paths` started, so a note written during the walk still counts as new. None
    (nothing taken) while any of `roots` or a non-vault pinned folder is missing, or such a folder
    holds none of its listed files."""
    snap = read_snapshot(pointer, cache_dir)
    if snap is not None:
        return snap
    # A snapshot can only list what it sees: with a root or pinned folder missing (unmounted, being
    # restored) it would open that folder to every file later put back. Take none; look again later.
    if any(not os.path.isdir(r) for r in roots) or any(
            not os.path.isdir(Path(f).parent) for f in scope if not vault_folder(Path(f).parent)):
        return None
    # Nor while a pinned folder holds none of its listed files (a restore or sync still filling it):
    # the files left out at connect may not be back yet either.
    by_folder = {}
    for f in scope:
        if not vault_folder(Path(f).parent):
            by_folder.setdefault(str(Path(f).parent), []).append(f)
    if any(not any(os.path.isfile(f) for f in fs) for fs in by_folder.values()):
        return None
    folders = {_real(Path(f).parent) for f in scope}
    present = sorted({str(p) for p in paths if str(p) not in scope and _real(Path(p).parent) in folders
                      and str(p) not in others and os.path.realpath(p) not in others
                      and Path(p).name.casefold() not in AUTO_REBUILT and not vault_folder(Path(p).parent)})
    snap = {"since": time.time() if since is None else since, "present": present}
    target = growth_path(pointer, cache_dir)
    target.parent.mkdir(parents=True, exist_ok=True)
    _record_written(target.parent, target.parent.parent)  # setup.py --uninstall removes growth/
    tmp = target.parent / f".{target.name}.{os.getpid()}"
    tmp.write_text(json.dumps(snap, indent=1))
    try:
        os.link(tmp, target)  # first writer wins; a racing scan or refresh reads the same snapshot
    except FileExistsError:
        snap = read_snapshot(pointer, cache_dir) or snap
    finally:
        tmp.unlink(missing_ok=True)
    return snap


def waiting_files(snap: dict, scope) -> list:
    """Files in a pinned folder at its snapshot that are still outside the list (a person decides)."""
    return [p for p in snap.get("present") or [] if p not in scope and os.path.isfile(p)]


def growth(scope, paths, snap: dict, others, admit=()) -> list:
    """Of inventoried `paths`, the files that join a pinned list: waiting files a person admitted, and files
    created after its snapshot directly in a folder the list connects that (a) held nothing outside
    the list at the snapshot, or whose such files a person has all admitted since (take_snapshot),
    and (b) no other pointer's files share (`others`: every other report's files), so a note never
    lands in a pointer whose principals differ from its neighbours'. Never links.md/INDEX.md, and never
    in a vault folder (vault_folder: a person reconnects those by hand).
    refresh_changed.new_files uses this too, so both sides agree."""
    folders = {_real(Path(f).parent) for f in scope}
    shared = {_real(Path(k).parent) for k in others}
    closed = {_real(Path(p).parent) for p in snap.get("present") or [] if p not in scope}
    waiting = set(snap.get("present") or [])
    admit = {x for x in set(admit) | {os.path.realpath(x) for x in admit} if x in waiting}
    grown = []
    for p in map(str, paths):
        if p in scope:
            continue
        if p in admit or os.path.realpath(p) in admit:
            grown.append(p)
            continue
        parent = _real(Path(p).parent)
        if (parent not in folders or parent in shared or parent in closed or vault_folder(Path(p).parent)
                or p in others or os.path.realpath(p) in others or Path(p).name.casefold() in AUTO_REBUILT):
            continue
        if born_after(p, snap["since"]):
            grown.append(p)
    return grown


# --- watched folders ---------------------------------------------------------------------------------------
# A person marks a connected pointer watched once (--watch). The rule that protects other agents is the engine's
# (experiments/verified-pointer-memory, Service.watched_refusal), met on every connect and register; this file keeps
# the mark in the report, checks it at the mark, and leaves out of a run the files the engine would refuse.

ENGINE_OLD = ("nsupported action", "Unknown action")  # an engine from before the rule has no such actions


def engine_mark(on: bool, pointer: str, principals: list, folders=()) -> tuple:
    """Set or clear the engine's mark. (True, "") done; (True, "old") an engine from before the rule (nothing to
    set); (False, why) refused or not asked."""
    got = memory({"action": "watch" if on else "unwatch", "pointer": pointer, "principals": list(principals),
                  "folders": [str(f) for f in folders]})
    if got.get("status") == "ok" or (not on and got.get("reason") == "unknown-pointer"):
        return True, ""
    if any(w in str(got) for w in ENGINE_OLD):
        return True, "old"
    return False, got.get("message") or got.get("reason") or "the engine could not be asked; retry in a moment"


def write_report(pointer: str, report: dict, announce: bool = True) -> None:
    """Write a report in one step. A write that drops a watched mark says so, clears the engine's mark too, and
    says how to mark it again."""
    target = CACHE_DIR / f"{pointer}-report.json"
    old = read_report_file(target)
    if announce and old and old.get("watched") is True and report.get("watched") is not True:
        ok, why = engine_mark(False, pointer, report_principals(report))
        print(f"WATCH REMOVED: {pointer} is no longer watched (its folders or filters changed, so the mark was not "
              f"kept). To watch it again: python3 prepare_bulk.py --watch --pointer {pointer} "
              + " ".join(f"--principal {x}" for x in report_principals(report))
              + ("" if ok else f"\n  the engine's mark was not cleared: {why}"))
    watched.save_report(pointer, report, CACHE_DIR)
    _record_written(target)


def vault_line(pointer: str, folder: str, n: int) -> str:
    """What a watched pointer says about a vault folder: the folder and a count, never a file name or path."""
    return (f"HELD  {pointer}: {folder} {n} file(s) in a vault folder are never taken in on their own; "
            "connect it as its own set")


def watch_cmd(a) -> int:
    """--watch / --unwatch: set or clear the mark in the engine and in the pointer's own report."""
    if a.watch and a.unwatch:
        return refuse("usage", "give --watch or --unwatch, not both")
    if not a.pointer or not a.principals:
        return refuse("usage", "--watch and --unwatch need --pointer and --principal (the pointer's own)")
    path = CACHE_DIR / f"{a.pointer}-report.json"
    rep = read_report_file(path)
    again = (f"To watch it again: python3 prepare_bulk.py --watch --pointer {a.pointer} "
             + " ".join(f"--principal {x}" for x in a.principals))
    if a.unwatch:  # the engine's mark goes first: it is the one that protects, and it does not need the report
        ok, why = engine_mark(False, a.pointer, a.principals)
        if not ok:
            return refuse("watched", f"cannot clear the mark of {a.pointer}: {why}. Not changed")
        if rep is not None:
            rep.pop("watched", None)
            write_report(a.pointer, rep, announce=False)
        elif path.exists():
            print(f"NOTE: the report of {a.pointer} cannot be read; {watched.recovery(a.pointer, path)}")
        print(f"{a.pointer} is not watched now; it takes in new files as it did before. {again}")
        return 0
    if rep is None:
        return refuse("watched", f"cannot mark {a.pointer} watched: its report is missing or cannot be read. Not marked. "
                                 + watched.recovery(a.pointer, path))
    if set(a.principals) != set(report_principals(rep)):
        return refuse("watched", f"cannot change {a.pointer}: --principal must name the agents it serves "
                                 f"(recorded: {', '.join(report_principals(rep)) or 'none'}). Not changed")
    if not rep.get("roots"):
        return refuse("watched", f"cannot mark {a.pointer} watched: its report records no folders. Not marked")
    bad = watched.mark_problems(a.pointer, rep, CACHE_DIR)
    if bad:
        lines = "\n".join(f"  {n}: {why}" for n, why in bad)
        return refuse("watched", f"cannot mark {a.pointer} watched: pointers inside its folders do not fit its "
                                 f"agents:\n{lines}\nNot marked watched.")
    ok, why = engine_mark(True, a.pointer, a.principals, rep["roots"])
    if why == "old":
        return refuse("watched", f"cannot mark {a.pointer} watched: the engine is older than the watched-folder rule "
                                 "(it has no watch action), so nothing would protect other agents. Update Super Jev. Not marked")
    if not ok:
        return refuse("watched", why)
    rep["watched"] = True
    write_report(a.pointer, rep)
    print(f"{a.pointer} is watched: every new or changed file under its folders is taken in on a later ask "
          "(secret-like, too-big and vault files stay held)")
    return 0


def leave_out_refused(a, files: list, held: list):
    """Ask the engine's watched rule about every file this run would register and leave out the ones it would
    refuse: they are held, named, with the way to clear it; the rest carries on, so an enclosing pointer of other
    agents keeps refreshing. (files, held, None); or (None, None, why) when nothing is left to register."""
    gone, why = watched_refusals(a.pointer, a.principals, [str(p) for p in [*files, *(h[0] for h in held)]])
    if not gone:
        return files, held, None
    out = set(gone)
    files = [p for p in files if str(p) not in out]
    kept = [h for h in held if str(h[0]) not in out]
    if not files and not kept:
        return None, None, why
    print(f"REFUSED: {why}")
    return files, kept + [(p, "inside a watched folder that serves other agents; see REFUSED above") for p in sorted(out)], None


def principal_name(name: str) -> str:
    """argparse type for --principal: the memory runtime's agent-name rule, checked before any
    state path is built from it (letters, digits, ".", "_", "-"; starts with a letter or digit)."""
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}", name):
        raise argparse.ArgumentTypeError(f"invalid agent name {name!r}: letters, digits, '.', '_', '-'; "
                                         "no spaces or slashes")
    return name


def refuse(kind: str, why: str, **numbers: int) -> int:
    """A run that did nothing: print REFUSED and return exit code 2. --json reads the same reason, with
    its kind (the refusal kinds in the docstring) and any numbers the kind carries; text mode shows neither."""
    _RESULT["refused"] = {"kind": kind, "why": why, **numbers}
    print(f"REFUSED: {why}")
    return 2


def fail(path, why: str) -> None:
    """One thing that failed: a file, or (for a whole-run failure) the first root, with a plain reason."""
    _RESULT.setdefault("failed", []).append((str(path), why))


def result_object() -> dict:
    """The --json object, built from the rows the text lines were printed from. `connected` is always
    there; every other field is left out when empty. Paths lose any secret-looking name part. A refused
    run did nothing, so it reports only why it refused."""
    if _RESULT.get("refused"):
        return {"v": 1, "connected": 0, "refused": _RESULT["refused"]}

    def rows(key):
        return [{"path": redact_path_secrets(str(p)), "why": why} for p, why in _RESULT.get(key, [])]
    out = {"connected": _RESULT.get("connected", 0), "held": rows("held"), "failed": rows("failed"),
           "skipped": _RESULT.get("skipped", [])}
    return {"v": 1, **{k: v for k, v in out.items() if v or k == "connected"}}


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        """Under --json an argument error is one more refusal: the same object, exit 2."""
        if "--json" in sys.argv[1:]:
            _RESULT.clear()
            _RESULT["refused"] = {"kind": "usage", "why": message}
            print(json.dumps(result_object()))
            raise SystemExit(2)
        super().error(message)


def run_json(a) -> int:
    """--json: do the run exactly as text mode does, its lines held back, then print one object and
    return the same exit code. A crash is a failure (exit 1, as in text mode) with the traceback on stderr."""
    try:
        with contextlib.redirect_stdout(io.StringIO()):
            rc = run(a)
    except PaymentRequired:
        raise  # main() prints the one clean payment message, no traceback
    except Exception as e:
        traceback.print_exc()
        text = f"{type(e).__name__}: {e}"
        fail(given_path(a.roots[0]) if a.roots else "", "internal error: " + (type(e).__name__ if has_secret(text) else text))
        rc = 1
    print(json.dumps(result_object()))
    return rc


def pointer_generations(principals) -> dict:
    """{pointer: generation} as the registry shows them to these principals now; {} when unreadable."""
    out = {}
    for principal in principals:
        try:
            for row in memory({"action": "panel", "principal": principal}).get("pointers", []):
                if isinstance(row, dict) and row.get("pointer"):
                    out[row["pointer"]] = row.get("generation")
        except Exception:  # noqa: BLE001
            pass
    return out


def kick_index_updater(principals, bypass_throttle: bool = False) -> None:
    """After a connect or refresh: start the file-index updater detached, one per principal (ask.py does nothing
    unless the index flag is on). Never on the caller's clock, never a failure. Not under pytest, not in a replay,
    and at most once per INDEX_SPAWN_EVERY_SECS per principal (the stamp ask.py keeps): a refreshed file is already
    in the prepare-cache the updater reads, and an ask that finds it out of date starts the updater itself.
    A run that changed a pointer's generation (bypass_throttle) starts it now: until the index is re-seeded, every
    ask on that pointer is served by the slow path."""
    if "PYTEST_CURRENT_TEST" in os.environ or os.environ.get("SUPERJEV_REPLAY") == "1":
        return
    for principal in principals:
        try:
            sdir = state_root() / principal
            stamp, bypass = sdir / "index-sync.stamp", bypass_throttle
            try:
                if bypass_throttle and time.time() - (sdir / "index-fail.stamp").stat().st_mtime < 120:  # = ask.INDEX_FAIL_COOLDOWN_SECS
                    bypass = False  # the last pass raised a moment ago: only the normal throttle
            except OSError:
                pass
            try:
                if not bypass and time.time() - stamp.stat().st_mtime < 600:  # = ask.INDEX_SPAWN_EVERY_SECS
                    continue
            except OSError:
                pass
            sdir.mkdir(parents=True, exist_ok=True)
            stamp.touch()
            subprocess.Popen([sys.executable, str(Path(__file__).resolve().parent / "ask.py"), "--principal", principal,
                              "--index-update-if-on"], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL, start_new_session=True)
        except Exception:  # noqa: BLE001
            pass

def main() -> int:
    ap = _Parser()
    ap.add_argument("--root", dest="roots", action="append")
    ap.add_argument("--pointer")
    ap.add_argument("--principal", dest="principals", action="append", default=[], type=principal_name,
                    help="repeatable. On --refresh, a pointer registered for several principals "
                         "(e.g. me + work) must repeat --principal for each one it "
                         "still serves, or the harness refuses the refresh with scope-change")
    ap.add_argument("--exclude", dest="excludes", action="append", default=[])
    ap.add_argument("--no-recurse", action="store_true")
    ap.add_argument("--ext", action="append", default=None, help="extra text suffixes, comma-separated (default: md only)")
    ap.add_argument("--rejudge", action="store_true",
                    help="on --refresh, judge a held file again even if it is unchanged (a refresh otherwise keeps its "
                         "earlier verdict and makes no call for it)")
    ap.add_argument("--admit", action="append", default=[],
                    help="repeatable; on --refresh of a legacy pinned pointer, add this WAITING file (only those) "
                         "after checking it, through the usual holds, review and gate")
    ap.add_argument("--name", dest="names", action="append", default=[])
    ap.add_argument("--allow-target", dest="allow_targets", action="append", default=[],
                    help="folder a symlinked file may point into besides the roots (repeatable)")
    ap.add_argument("--limit", type=int, default=None); ap.add_argument("--max-files", type=int, default=MAX_FILES)
    ap.add_argument("--batch", type=int, default=10); ap.add_argument("--line", type=float, default=JUDGE_PROFILE.confidence_line)
    ap.add_argument("--writer", choices=WRITERS, default=None,
                    help="builtin: no model call and no judge call (no TypeSafe key is used to connect, unless --findability adds its searches); "
                         "descriptions are quoted from each file's headings and checked locally. auto (default): --writer-command if given, else builtin when any principal has harness_only: true (or SUPERJEV_HARNESS_ONLY=1) or no claude CLI is "
                         "installed, else claude. The writer flags are recorded and replayed by --refresh as one "
                         "choice (give any one and the recorded writer is replaced whole); --writer auto switches back to auto")
    ap.add_argument("--writer-model", default=None,
                    help="model passed to the default Claude writer (default haiku); recorded and replayed with --writer")
    ap.add_argument("--writer-command", metavar="COMMAND",
                    help="shell-style command for another writer; it receives the prompt on stdin and returns a JSON array on stdout. "
                         "Recorded and replayed by --refresh, which can run from the skill folder: use a command on PATH "
                         "or an absolute path, and keep keys out of it (it is stored in prepare-cache/ and shown in the "
                         "banner). Falls back to the SUPERJEV_WRITER_COMMAND env var when omitted; the env var is not recorded")
    ap.add_argument("--no-connect", action="store_true")
    ap.add_argument("--json", action="store_true",
                    help="print one JSON object (v 1: connected, held, failed, skipped, refused) instead of text; "
                         "same run, same exit code; a connect only")
    ap.add_argument("--no-findability", action="store_true", help=argparse.SUPPRESS)  # the default now
    ap.add_argument("--findability", action="store_true",
                    help="after connecting, search each file's own sample question (one search per file, "
                         "paid judge calls) and report the misses; off by default")
    ap.add_argument("--refresh", action="store_true")
    ap.add_argument("--watch", action="store_true",
                    help="mark the pointer watched: every new file and subfolder under its folders is taken in on later "
                         "asks. Refused when a pointer inside serves agents it does not (--principal: its own)")
    ap.add_argument("--unwatch", action="store_true", help="clear the watched mark (--principal: the pointer's own)")
    ap.add_argument("--shareable", action="store_true",
                    help="mark this connection shareable with other agents (default private); a person's decision")
    ap.add_argument("--no-shared", action="store_true",
                    help="skip the onboarding default: sharing the fleet's shared-pointers.json list with --principal")
    ap.add_argument("--list", action="store_true",
                    help="no-judge local list: read already-gated labels from prepare-cache and filter them; "
                         "never calls the writer, the gate, or memory")
    ap.add_argument("--status", default=None); ap.add_argument("--kind", default=None)
    ap.add_argument("--subject", default=None)
    ap.add_argument("--within-days", type=int, default=None)
    a = ap.parse_args()
    a.extensions = None
    a.no_findability = a.no_findability or not a.findability
    _RESULT.clear()
    lock = None
    if a.pointer and not (a.list or a.watch or a.unwatch):
        # one run per pointer at a time, whoever launched it; the kernel frees the lock if this process dies
        LOCK_DIR.mkdir(parents=True, exist_ok=True)
        lock = open(LOCK_DIR / f".{a.pointer}.prepare-lock", "a")
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            if a.json:
                print(json.dumps({"skipped": True, "pointer": a.pointer, "reason": "refresh-running"}))
            else:
                print(f"refresh already running for {a.pointer}; skipping")
            return 0
    try:
        return run_json(a) if a.json else run(a)
    except PaymentRequired as e:
        # nothing is written: the set stays as it was (stale) until the balance is topped up
        fail(a.pointer or "refresh", str(e))
        print(json.dumps(result_object()) if a.json else f"ERROR: {e}")
        return 1
    finally:
        if lock:
            lock.close()


def harness_only_principals(principals: list[str]) -> bool:
    """True when SUPERJEV_HARNESS_ONLY=1 or any served principal's settings.json sets harness_only: true.
    Mirrors ask.py's per-principal no-judge switch so auto connects and refreshes make no paid judge call."""
    if os.environ.get("SUPERJEV_HARNESS_ONLY") == "1":
        return True
    import context_setting
    from dispatch import state_root
    root = state_root()
    return any(context_setting.harness_only(root / p) for p in principals)


def run(a) -> int:
    """One connect (or --list) as text mode prints it; --json reads the same rows."""
    prev_ho_env = os.environ.get("SUPERJEV_HARNESS_ONLY")
    try:
        return _run_impl(a)
    finally:
        if prev_ho_env is None:
            os.environ.pop("SUPERJEV_HARNESS_ONLY", None)
        else:
            os.environ["SUPERJEV_HARNESS_ONLY"] = prev_ho_env


def _run_impl(a) -> int:
    """Inner implementation of run(a) with SUPERJEV_HARNESS_ONLY restored on exit."""
    if a.json and a.list:
        return refuse("usage", "--json covers a connect only; --list prints its own table")
    if a.list:
        if not a.pointer and not a.principals:
            return refuse("usage", "--list needs --pointer and/or --principal")
        rows, excluded = [], 0
        if a.pointer:
            r, e = list_cmd(a.pointer, a.status, a.kind, a.within_days, a.subject)
            rows += r; excluded += e
        for principal in a.principals:
            r, e = manual_label_rows(principal, a.status, a.kind, a.within_days, a.subject)
            rows += r; excluded += e
        rows.sort(key=lambda r: (r[2] != "unknown", r[2]), reverse=True)
        print(f"{'subject':20} | {'status':8} | {'as_of':10} | {'kind':10} | path")
        for subject, status, as_of, kind, path in rows:
            print(f"{subject:20} | {status:8} | {as_of:10} | {kind:10} | {path}")
        if a.within_days is not None:
            print(f"\n{excluded} excluded (as_of unknown)")
        return 0

    if a.watch or a.unwatch:
        return watch_cmd(a)
    explicit_model_writer = (a.writer == "claude") or bool(a.writer_command)
    try:
        ext = getattr(a, "ext", None)
        if ext:
            a.extensions = checked_suffixes([e for g in ext for e in g.split(',')])
        if a.refresh and a.pointer:
            replay_recipe(a)
    except BadExtensions as e:
        return refuse("usage", str(e).replace("extensions", "--ext" if getattr(a, "ext", None) else "recorded extensions", 1))
    if a.extensions is None:
        a.extensions = list(CONNECTABLE_EXTENSIONS)
    if a.limit is None:
        a.limit = 50
    # What was chosen about the writer (given, or replayed) goes in the report; the defaults are applied
    # after, so they are never recorded and can still change. The env var is never recorded either.
    writer_recipe = {k: v for k, v in (("writer", a.writer), ("writerModel", a.writer_model),
                                       ("writerCommand", a.writer_command or None)) if v is not None}
    if a.writer is None:
        a.writer = WRITERS[0]
    if a.writer_model is None:
        a.writer_model = "haiku"
    if not a.roots or not a.principals or not a.pointer:
        return refuse("usage", "--root, --pointer and --principal are required unless --list is given")
    if a.limit > 50:
        return refuse("usage", "connect accepts at most 50 files per pointer part; use --limit <= 50 (parts split automatically)")
    writer_command_str = a.writer_command or os.environ.get("SUPERJEV_WRITER_COMMAND")
    try:
        writer_command = shlex.split(writer_command_str) if writer_command_str else None
    except ValueError as e:
        return refuse("usage", f"invalid --writer-command: {e}")
    if writer_command_str and not writer_command:
        return refuse("usage", "--writer-command must name a command")

    harness_only = harness_only_principals(a.principals)
    if harness_only and explicit_model_writer:
        return refuse(
            "harness_only",
            "a model writer (--writer claude / --writer-command) requires the judge, which is disabled "
            "by harness_only; omit those flags or pass --writer builtin",
        )
    if harness_only:
        os.environ["SUPERJEV_HARNESS_ONLY"] = "1"
    use_builtin = a.writer == "builtin" or harness_only or (
        a.writer == "auto" and not writer_command and not shutil.which("claude")
    )
    if use_builtin:
        why = ("" if a.writer == "builtin"
               else " (harness-only)" if harness_only
               else " (no claude CLI found)")
        print(f"writer: builtin{why} -- descriptions quoted from each file's headings, no model call")
    else:
        banner_cmd = " ".join(writer_command) if writer_command else f"claude -p --model {a.writer_model}"
        print(f"writer: {banner_cmd}")
    if not writer_command and not use_builtin:
        print("tip: bulk labeling should run on a cheap writer model, never a premium one; the proven default "
              "is claude -p --model haiku (the Claude Code Haiku command) -- set --writer-command or "
              "SUPERJEV_WRITER_COMMAND for another adapter that reads the prompt on stdin and prints JSON")

    roots = [given_path(r) for r in a.roots]
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    cache_path = CACHE_DIR / f"{a.pointer}.json"
    cache = json.loads(cache_path.read_text()) if cache_path.is_file() else {}
    t0 = time.time()

    missing = [str(r) for r in roots if not r.is_dir()]
    if missing:
        return refuse("not_a_folder", f"--root is not a folder: {', '.join(missing)}")
    walked_at = time.time()  # a growth snapshot counts as "since" only what the walk below could miss
    files, held = inventory(roots, a.excludes, a.no_recurse, a.names, a.allow_targets, a.extensions)
    if getattr(a, "watched", False):
        # A watched pointer takes a new file only if its real path lies inside its real roots; a link that leads
        # out is held (named, not what is behind it). Files it already connected stay as they were.
        new = [p for p in [*files, *(h[0] for h in held)] if str(p) not in cache]
        _, links = watched.split_out(new, [str(r) for r in roots])
        outside = {str(p) for p in new if not watched.inside_roots(p, [str(r) for r in roots])}
        files = [p for p in files if str(p) not in outside]
        held = [h for h in held if str(h[0]) not in outside]
        for link in links:
            print(watched.link_line(a.pointer, link))
    files, held, why = leave_out_refused(a, files, held)
    if why:
        return refuse("watched", why)
    scope = getattr(a, "legacy_scope", None)
    if a.admit and scope is None:
        print("  --admit applies only to a --refresh of a legacy pinned pointer; nothing admitted "
              "(every file under a recorded recipe's roots is already in scope)")
    if scope is not None and any(vault_folder(r) for r in roots):
        print("refresh: this pointer's root sits inside a vault folder (profile/, documents/ ...); "
              "it never takes in new files on its own")
    elif scope is not None and getattr(a, "watched", False):
        # Watched: every file under the roots that no other pointer connects joins, at any depth.
        from refresh_changed import known_across
        others = known_across(CACHE_DIR, skip=a.pointer)
        grown = [str(p) for p in [*files, *(h[0] for h in held)]
                 if str(p) not in scope and str(p) not in others and os.path.realpath(p) not in others]
        if len(grown) > a.max_files:
            print(f"refresh: {len(grown)} new files in a watched folder exceed --max-files "
                  f"{a.max_files}; not added (raise --max-files to take them in)")
        elif grown:
            print(f"refresh: {len(grown)} new file(s) in a watched folder join the pinned list")
            scope = a.legacy_scope = scope | set(grown)
            a.grown = grown
        files = [p for p in files if str(p) in scope]
        held = [(p, why) for p, why in held if str(p) in scope]
    elif scope is not None:
        # A note written later into a folder the pinned list already connects joins the scope
        # (same holds, review and connect gate as every file); files in other folders stay out.
        from refresh_changed import known_across
        paths = [str(p) for p in files] + [str(h[0]) for h in held]
        others = known_across(CACHE_DIR, skip=a.pointer)
        snap = take_snapshot(a.pointer, scope, paths, others, CACHE_DIR, since=walked_at, roots=roots)
        if snap is None:
            print("refresh: a folder this pointer's list connects is missing or holds none of its listed files; "
                  "new files are not taken in until it is back (so a restored folder cannot bring back files "
                  "left out at connect)")
            snap = {"since": float("inf"), "present": []}  # grows nothing this run
        admit = {str(given_path(x)) for x in a.admit} if snap["since"] != float("inf") else set()
        grown = growth(scope, paths, snap, others, admit)
        for x in sorted(admit - set(grown) - scope):
            print(f"  --admit {x}: not a WAITING file of this pointer (listed below when there are any); nothing admitted")
        if len(grown) > a.max_files:
            print(f"refresh: {len(grown)} new files in already-connected folders exceed --max-files "
                  f"{a.max_files}; not added (pass --root/--exclude/--no-recurse to rescope)")
        elif grown:
            print(f"refresh: {len(grown)} new file(s) in already-connected folders join the pinned list")
            scope = a.legacy_scope = scope | set(grown)
            a.grown = grown
        waiting = waiting_files(snap, scope)
        if waiting:
            print(f"refresh: {len(waiting)} file(s) were in this pointer's folders before new-file pickup "
                  "started and are not in it (a legacy connect may have left them out on purpose); their "
                  "folders take in new notes only after a person checks each one and runs this again with "
                  "--admit PATH:")
            for x in waiting[:20]:
                print(f"  WAITING  {x}")
        gone = [x for x in snap["present"] if x not in scope and not os.path.isfile(x)]
        if gone:
            print(f"refresh: {len(gone)} file(s) listed at the growth snapshot are gone ({Path(gone[0]).name}"
                  f"{', ...' if len(gone) > 1 else ''}); their folders stay closed to new notes, since whatever left "
                  "them out may still apply. Reconnect with --root (not --refresh) to rescope.")
        files = [p for p in files if str(p) in scope]
        held = [(p, why) for p, why in held if str(p) in scope]
    _RESULT["held"] = held
    if getattr(a, "watched", False):
        for folder, n in sorted((_RESULT.get("vault") or {}).items()):
            print(vault_line(a.pointer, folder, n))
    print(f"inventory: {len(files)} files to prepare, {len(held)} held")
    for p, why in held:
        print(f"  HELD  {relstr(p, roots)}  ({why})")
    write_held_txt(a.pointer, held)
    if not files and not held:
        fail(roots[0], "no .md file left to connect")
        print(f"ERROR: no .md file left to connect under {', '.join(str(r) for r in roots)}; nothing to connect "
              "(the SKIP lines above, if any, say what was left out)"); return 1

    # First connect (no cache yet) has no way to know how many files would actually need a
    # writer call, so the guard is on the raw inventory. A refresh already has a cache: most
    # files are unchanged and cost nothing to keep serving, so a big folder must not be blocked
    # from refreshing just because it once grew past --max-files. There, the guard moves to the
    # files that would actually need a writer call (below), and total size is reported, not refused.
    if not (a.refresh and cache):
        if len(files) > a.max_files:
            return refuse("too_many", f"{len(files)} files exceed --max-files {a.max_files}; narrow --root/--exclude/--no-recurse or raise --max-files",
                          count=len(files), max=a.max_files)

    removed = []
    if a.refresh:
        live = {str(p) for p in files}
        for k in list(cache.keys()):
            if k not in live and not Path(k).exists():
                removed.append(k)
                cache.pop(k, None)
        if removed:
            print(f"refresh: {len(removed)} cached files removed from disk, dropped from cache and connect set")
            for k in removed:
                print(f"  REMOVED  {relstr(k, roots)}")
    # Word search reads this cache as the pointer's file list, so an entry outside the current
    # scope (an old --root, a narrowed --exclude/--name) would keep surfacing unconnected files.
    in_scope = {str(p) for p in files} | {str(p) for p, _ in held}
    out_of_scope = [k for k in cache if k not in in_scope]
    for k in out_of_scope:
        cache.pop(k, None)
    if out_of_scope:
        print(f"cache: {len(out_of_scope)} entries outside the current scope dropped")

    todo, reused, kept_held = [], [], []
    for p in files:
        c = cache.get(str(p))
        if c and c.get("sha256") == sha(p) and c.get("pass"):
            reused.append(p)
        elif (a.refresh and not a.rejudge and c and c.get("pass") is False and c.get("sha256") == sha(p)
              and c.get("verdict") in KNOWN_VERDICTS):
            kept_held.append((p, c))  # an unchanged file the judge held: its verdict stands, no call is paid again
        else:
            todo.append(p)
    print(f"cache: {len(reused)} unchanged and already passing, {len(todo)} to draft")
    if kept_held:
        print(f"cache: {len(kept_held)} unchanged held file(s) keep their earlier verdict (--rejudge judges them again)")

    if a.refresh and cache and len(files) > a.max_files:
        print(f"refresh: {len(files)} files total (over --max-files {a.max_files}), "
              f"but only {len(todo)} need a writer call this run (cost); the rest are unchanged and reused for free")
        if len(todo) > a.max_files:
            return refuse("too_many", f"{len(todo)} files need drafting, which itself exceeds --max-files {a.max_files}; "
                          "raise --max-files to opt into the larger writer cost, or narrow --root/--exclude/--no-recurse first",
                          count=len(todo), max=a.max_files)

    # Finished batches are saved as they go, so a retry after a failed run resumes from them.
    # Built-in runs never resume prior model drafts: a model-written description would mismatch
    # builtin_writer's quote check below and trigger a paid judge call.
    drafts_path = CACHE_DIR / f"{a.pointer}-drafts.json"
    saved = {}
    if not use_builtin:
        try:
            saved = json.loads(drafts_path.read_text())
        except (OSError, ValueError):
            saved = {}
    drafts = {}
    for p in todo:
        e = saved.get(str(p)) if isinstance(saved, dict) else None
        if isinstance(e, dict) and e.get("sha256") == sha(p) and (e.get("draft") or {}).get("description"):
            drafts[str(p)] = e["draft"]
    if drafts:
        print(f"resume: {len(drafts)} drafts kept from an earlier run, not redrafted")
    todo_draft = [p for p in todo if str(p) not in drafts]

    def write_chunk(chunk: list) -> dict:
        items = [excerpt(p) for p in chunk]
        if use_builtin:
            return builtin_writer(items)
        if writer_command:
            return writer(items, a.writer_model, command=writer_command)
        return writer(items, a.writer_model)

    def draft_batch(batch: list) -> dict:
        try:
            return write_chunk(batch)
        except InvalidJSONError as e:
            print(f"writer: invalid JSON for a batch of {len(batch)} ({e}); retrying it in smaller pieces")
        got = {}
        size = max(1, len(batch) // 2)
        for j in range(0, len(batch), size):
            chunk = batch[j:j + size]
            try:
                if len(chunk) == len(batch):
                    raise InvalidJSONError("a batch of one cannot be made smaller")
                got.update(write_chunk(chunk))
            except InvalidJSONError:
                print(f"writer: falling back to the builtin writer for {len(chunk)} files in this batch only")
                got.update(builtin_writer([excerpt(p) for p in chunk]))
        return got

    for i in range(0, len(todo_draft), a.batch):
        batch = todo_draft[i:i + a.batch]
        try:
            got = draft_batch(batch)
        except WriterError as e:
            fail(roots[0], f"description writer failed: {e}")
            print(f"ERROR: description writer failed: {e}")
            if not writer_command:
                print("  The claude CLI must be installed and logged in for this writer. Or re-run with "
                      "--writer builtin (no model call).")
            return 1
        drafts.update(got)
        if not use_builtin:
            for p in batch:
                if (got.get(str(p)) or {}).get("description"):
                    saved[str(p)] = {"sha256": sha(p), "draft": got[str(p)]}
            drafts_path.write_text(json.dumps(saved, indent=1))
            _record_written(drafts_path)
        print(f"writer batch {i // a.batch + 1}: {len(got)}/{len(batch)} drafted")

    def fmt_conf(verdict: dict) -> str:
        if verdict.get("state") == "QUOTED":
            return "quoted"
        c = verdict.get("confidence")
        return f"{c:.2f}" if isinstance(c, (int, float)) else "n/a"

    packed = {}
    if not use_builtin and os.environ.get("SUPERJEV_BATCH_JEV") != "0":
        sizes = {}
        for p in todo:
            try:
                sizes[str(p)] = len(Path(p).read_text(errors="replace"))
            except OSError:
                pass
        ready = [p for p in todo if (drafts.get(str(p)) or {}).get("description")]
        for group in pack_groups(ready, sizes):
            items = [(p, drafts[str(p)]["description"].strip(),
                      claim_sentence(validate_labels(drafts[str(p)]))) for p in group]
            packed.update(gate_pack(items))
        if packed:
            print(f"gate packs: {len(packed)} files checked in shared calls")

    exceptions, passing = [], []
    low = []  # exceptions that are a real judge verdict (a low score), not a failed call: reported as held

    def reject(p, why: str, plain: str, verdict: dict = None) -> None:
        exceptions.append((str(p), why))
        if verdict and verdict.get("state") in KNOWN_VERDICTS:
            low.append((str(p), plain))
            return
        fail(p, plain)

    for p, c in kept_held:  # same rows as when the judge held it
        exceptions.append((str(p), f"{c['verdict']} {c.get('confidence', '')} {c.get('reason') or ''}".strip()))
        low.append((str(p), f"the description check did not pass ({c['verdict']})"))

    for p in todo:
        d = drafts.get(str(p))
        if not d or not d.get("description"):
            reject(p, "writer returned no draft", "the description writer returned no draft"); continue

        # Stage 1: gate the description alone -- exactly the pre-labels claim. A label
        # problem must never cost a file its place; only a description problem does.
        desc = d["description"].strip()
        if use_builtin:
            # A built-in description is only the file's own headings and words, quoted; rebuilding
            # it from the file proves that exactly. The judge scored such quotes 0.29-0.89, so a
            # plain note could fall under the line and be set aside for no real reason. If the file
            # changed on disk between drafting and checking, reject it here instead of falling
            # through to the paid judge.
            if d["description"] == builtin_writer([excerpt(p)])[str(p)]["description"]:
                v = {"state": "QUOTED", "confidence": None}
            else:
                v = {"state": "CHANGED", "reason": "file changed during built-in check"}
        elif packed.get(str(p)):
            v = packed[str(p)][0]
        else:
            # one call carries both claims; a failed call falls back to the description alone
            lc = None if use_builtin else claim_sentence(validate_labels(d))
            pair = gate_many([desc, lc], str(p)) if lc else None
            if pair:
                packed[str(p)] = (pair[0], pair[1])
                v = pair[0]
            else:
                v = gate(desc, str(p))
        ok = v["state"] == "QUOTED" or (v["state"] == "SUPPORTED" and v.get("confidence", 0) >= a.line)
        if not ok:
            fb = {str(p): {"draft": desc, "verdict": v["state"], "confidence": v.get("confidence"), "reason": v.get("reason")}}
            try:
                if use_builtin:
                    redo = None  # a quoted description has nothing to rewrite
                elif writer_command:
                    redo = writer([excerpt(p)], a.writer_model, feedback=fb, command=writer_command).get(str(p))
                else:
                    redo = writer([excerpt(p)], a.writer_model, feedback=fb).get(str(p))
            except WriterError as e:
                fail(roots[0], f"description writer failed: {e}")
                print(f"ERROR: description writer failed: {e}"); return 1
            if redo and redo.get("description"):
                redo_desc = redo["description"].strip()
                v2 = gate(redo_desc, str(p))
                if v2["state"] == "SUPPORTED" and v2.get("confidence", 0) >= a.line:
                    d, desc, v, ok = redo, redo_desc, v2, True

        if not ok:
            cache[str(p)] = {"sha256": sha(p), "description": d["description"], "question": d.get("question", ""),
                             "kind": "unknown", "status": "unknown", "as_of": "unknown", "subject": "unknown",
                             "verdict": v["state"], "confidence": v.get("confidence"), "pass": False,
                             "reason": v.get("reason"), "labels_ok": False,
                             "checkedAt": time.strftime("%Y-%m-%dT%H:%M:%S%z")}
            conf_str = "" if v.get("confidence") is None else v.get("confidence")
            print(f"  {v['state']:14}{conf_str:>5}  {relstr(p, roots)}")
            reject(p, f"{v['state']} {conf_str} {v.get('reason') or ''}".strip(),
                   f"the description check did not pass ({v['state']})", v)
            continue

        # Stage 2 (only reached on a stage-1 pass): gate the label sentence alone. A miss here
        # never drops the file -- it connects on its plain description with labels unknown.
        labels = validate_labels(d)
        # the built-in writer drafts no labels, so there is nothing worth a judge call
        pre = packed.get(str(p))
        v_labels = ({"state": "SKIPPED"} if use_builtin
                    else pre[1] if pre and pre[1] and pre[0] is v
                    else gate(claim_sentence(labels), str(p)))
        labels_ok = v_labels["state"] == "SUPPORTED" and v_labels.get("confidence", 0) >= a.line
        if not labels_ok:
            labels = {"kind": "unknown", "status": "unknown", "as_of": "unknown", "subject": "unknown"}

        cache[str(p)] = {"sha256": sha(p), "description": d["description"],
                         "question": d.get("question", ""), "kind": labels["kind"], "status": labels["status"], "as_of": labels["as_of"],
                         "subject": labels["subject"],
                         "verdict": v["state"], "confidence": v.get("confidence"), "pass": True,
                         "labels_ok": labels_ok, "labels_verdict": v_labels["state"],
                         "labels_confidence": v_labels.get("confidence"),
                         "checkedAt": time.strftime("%Y-%m-%dT%H:%M:%S%z")}
        if labels_ok:
            print(f"  PASS {fmt_conf(v)} | labels ok {fmt_conf(v_labels)}  {relstr(p, roots)}")
        else:
            print(f"  PASS {fmt_conf(v)} | labels unknown ({fmt_conf(v_labels)})  {relstr(p, roots)}")
        passing.append(p)
    connect_set = reused + passing
    cache_path.write_text(json.dumps(cache, indent=1))
    _record_written(cache_path)
    drafts_path.unlink(missing_ok=True)  # the cache now holds the result; the resume file is spent

    lowp = {p for p, _ in low}
    print(f"\napproved: {len(connect_set)}  exceptions: {len(exceptions) - len(low)}  held: {len(held) + len(low)}")
    rerun = "python3 " + shlex.join(sys.argv)
    if a.refresh and not a.rejudge:
        rerun += " --rejudge"  # an unchanged held file is only judged again when asked
    hint = ("" if use_builtin else
            " --writer builtin\n      (later refreshes keep this writer; give your writer flag again to change it)")
    for p, why in exceptions:
        label = "HELD     " if p in lowp else "EXCEPTION"
        print(f"  {label}  {relstr(p, roots)}  ({why})\n"
              f"      to include it: check the file says what it should, then run: {rerun}" + hint)
    for p, why in held:
        print(f"  HELD  {relstr(p, roots)}  ({why})")
        if "binary" not in why and "backup or credential-style" not in why:
            print(f"      then run: {rerun}")

    # The recipe: what --refresh replays (replay_recipe), so every later refresh runs it as connected.
    report = {"pointer": a.pointer, "roots": [str(r) for r in roots], "principal": a.principals[0],
              "principals": a.principals,
              "extensions": a.extensions, "excludes": a.excludes, "noRecurse": a.no_recurse, "names": a.names, "allowTargets": [str(Path(t).expanduser().resolve()) for t in a.allow_targets], "limit": a.limit,
              **writer_recipe,
              **({"scopeFiles": sorted(a.legacy_scope)} if getattr(a, "legacy_scope", None) is not None else {}),

              "approved": [str(p) for p in connect_set],
              "exceptions": exceptions, "held": held, "removed": removed, "findability": None,
              # the sha each judge-held file had when judged: an ask tells an edited one without opening this cache
              "heldSha": {f: e["sha256"] for f, e in cache.items() if isinstance(e, dict) and e.get("pass") is False
                          and e.get("sha256") and f not in set(map(str, connect_set))},
              "connected": False, "parts": []}
    if getattr(a, "watched", False):
        report["watched"] = True
    held_n = len(held)
    if a.no_connect or not connect_set:
        keep_unrecorded(report, a)
        write_report(a.pointer, report)
        print(f"no connect ({'--no-connect' if a.no_connect else 'nothing approved'}); {time.time() - t0:.0f}s")
        if a.no_connect:
            return connect_outcome(0, held_n, len(exceptions), f"--no-connect: {len(connect_set)} ready, none sent")
        # Nothing connected is a failure, never a quiet success; name the shared cause when there is one.
        reasons = sorted({why for _, why in exceptions})
        cause = reasons[0] if len(reasons) == 1 else f"{len(reasons)} different reasons, listed above"
        print(f"ERROR: all {len(exceptions) + len(held)} files failed or were held; nothing connected"
              + (f" ({cause})" if exceptions else ""))
        connect_outcome(0, held_n, len(exceptions))
        return 1

    ordered = sorted(connect_set, key=str)
    parts = split_parts(ordered, a.limit)
    if len(parts) > 1:
        print(f"splitting {len(ordered)} approved files into {len(parts)} parts of at most {a.limit}")

    all_connected = True
    connected_n = failed_n = 0
    hits, total, misses, search_failed = 0, 0, [], ""
    if harness_only and not a.no_findability:
        search_failed = "harness-only mode (no judge call)"
    gens_before = pointer_generations(a.principals)  # one registry read each side of a run
    for idx, part_files in enumerate(parts):
        pname = a.pointer if idx == 0 else f"{a.pointer}-{idx + 1}"
        result = connect_part(pname, a.principals, part_files, cache, shareable=a.shareable)
        report["parts"].append({"pointer": pname, "count": len(part_files), "connected": result["connected"]})
        if not result["connected"]:
            all_connected = False
            failed_n += len(part_files)
            for p in part_files:
                fail(p, result.get("why") or "the engine did not register it")
            continue
        connected_n += len(part_files)
        _RESULT["connected"] = connected_n  # as each part connects, so a crash after part 1 still reports it
        if not a.no_findability and not search_failed:
            for p in part_files:
                q = cache[str(p)].get("question") or ""
                total += 1
                if not q:
                    misses.append((str(p), "no question")); continue
                try:
                    top = navigate(pname, a.principals[0], q)
                except RuntimeError as e:
                    search_failed = str(e).strip()[:200]
                    break
                if top and top[0] == str(p):
                    hits += 1
                else:
                    misses.append((str(p), f"ranked {'#' + str(top.index(str(p)) + 1) if str(p) in top else 'absent'}; top={Path(top[0]).name if top else 'none'}"))
    report["connected"] = all_connected
    unsent = [p for p in dict.fromkeys(getattr(a, "grown", []) + getattr(a, "unconnected_new", []))
              if p in report["approved"]] if not all_connected else []
    if unsent:
        # refresh_changed.new_files keeps them new until they connect, for UNCONNECTED_TRIES refreshes:
        # a connect that fails every time (a held payload, a refusal) must not eat the heal budget.
        report["unconnectedNew"] = unsent
        report["unconnectedTries"] = getattr(a, "unconnected_tries", 0) + 1 if getattr(a, "unconnected_new", []) else 1
    if all_connected and not a.no_shared:
        # Onboarding default: every connected principal also sees the fleet's shared sets
        # (shared knowledge, skills catalog). Zero cost: register only, no writer or Jev call.
        from share_pointers import share_defaults
        share_defaults(a.principals, memory=memory)

    if search_failed:
        report["findability"] = {"notRun": search_failed}
        print(f"findability: not completed ({search_failed}); no hit rate reported")
    elif not a.no_findability:
        report["findability"] = {"hits": hits, "total": total, "misses": misses}
        print(f"findability: {hits}/{total} files rank first on their own question")
        for p, why in misses:
            print(f"  MISS  {relstr(p, roots)}  ({why})")

    keep_unrecorded(report, a)
    write_report(a.pointer, report)
    print(f"done in {time.time() - t0:.0f}s; report -> {CACHE_DIR / (a.pointer + '-report.json')}")
    changed = any(n not in gens_before or g != gens_before[n] for n, g in pointer_generations(a.principals).items())  # a new pointer counts
    kick_index_updater(a.principals, bypass_throttle=changed)
    # A low judge score is a verdict the run reached, like a held file: exit 3, listed in held. A failed call stays a failure.
    _RESULT["held"] = list(_RESULT.get("held") or []) + low
    return connect_outcome(connected_n, held_n + len(low), len(exceptions) - len(low) + failed_n)


if __name__ == "__main__":
    sys.exit(main())
