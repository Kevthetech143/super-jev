"""Pure-stdlib widened lexical retrieval primitives for Super Jev (`widened_lexical_full`).

Ports the blind-validated lexical upgrades from the retrieval benchmark with zero
external dependencies:
  - Conversational stopword filtering (with base-stopword fallback)
  - Lightweight general English suffix stemming
  - Discounted everyday English synonyms (exact/stem = 1.0, synonym TF = 0.45, cov = 0.65)
  - Relaxed coverage gate (0.15) with soft coverage multiplier (0.30 + 0.70 * cov^0.75)
  - Domain-agnostic folder + series-pattern diversity cap (max_per_folder=4, max_per_series=2)
    applied inside the lexical branch ONLY (deferred, never dropped).
"""
from __future__ import annotations

import collections
import difflib
import re
from pathlib import Path

WIDE_MIN_COVERAGE = 0.15
SYN_TF_WEIGHT = 0.45
SYN_COV_WEIGHT = 0.65
SOFT_COV_BASE = 0.30
SOFT_COV_SCALE = 0.70
SOFT_COV_EXP = 0.75
DIV_MAX_PER_FOLDER = 4
DIV_MAX_PER_SERIES = 2
DIV_MIN_WINDOW = 25

BASE_STOPWORDS = frozenset({
    "a", "an", "the", "is", "was", "are", "were", "did", "does", "do", "what", "where",
    "who", "how", "why", "when", "which", "of", "for", "to", "in", "on", "and", "or",
    "his", "her", "their", "my", "your", "its", "it", "this", "that", "with", "at",
    "by", "from", "as", "be", "been", "has", "have", "had",
    "i", "me", "we", "our", "us", "you", "can", "could", "should", "would", "will", "get",
    "got", "much", "many", "any", "now", "still", "need", "there", "about", "into", "out",
    "whats", "hows", "whens", "wheres", "whos", "im", "ive", "dont", "not", "no", "yes",
    "all", "some", "just", "so", "if", "than", "then", "up", "tell", "know", "right",
    # Spanish functional words (mirrors ask.py)
    "que", "cual", "cuales", "quien", "quienes", "como", "donde", "cuando", "cuanto", "cuanta",
    "cuantos", "cuantas", "por", "para", "con", "sin", "del", "los", "las", "una", "uno", "unos",
    "unas", "mis", "tus", "sus", "esta", "este", "estos", "estas", "esa", "ese", "eso",
    "fue", "muy", "pero", "tiene", "tengo",
})

# Pure discourse/conversational filler words common in voice transcripts & chat questions.
# Distinguishing qualifiers (old/new/first/last/next/work/today/back/down/real/best/good/better/big/small)
# are deliberately NOT stripped so queries like "old phone" or "work address" keep their signal.
# Kept separate from ask.QUERY_STOPWORDS so WORD_INDEX_VERSION / FTS_VERSION stay stable.
CONVERSATIONAL_STOPWORDS = BASE_STOPWORDS | frozenset({
    "yet", "too", "also", "even", "very", "more", "most", "really", "actually", "already",
    "since", "before", "after", "over", "under", "through", "between", "these", "those",
    "each", "every", "other", "another", "same", "such", "own", "only", "here", "again",
    "once", "always", "never", "maybe", "perhaps", "please", "hey", "ok", "okay", "well",
    "like", "kind", "sort", "lot", "lots", "bit", "thing", "things", "something", "anything",
    "everything", "nothing", "way", "one", "two", "let", "lets", "make", "made", "done",
    "doing", "using", "used", "use", "go", "going", "went", "come", "came", "see", "look",
    "looks", "looking", "say", "said", "says", "want", "wanted", "trying", "try", "think",
    "thought", "find", "found", "keep", "keeps", "take", "give", "given", "put",
    "weve", "youve", "theyve", "thats", "theres", "heres", "doesnt", "didnt", "cant",
    "wont", "couldnt", "wouldnt", "shouldnt", "isnt", "arent", "wasnt", "werent",
    "currently", "basically", "simply", "easily", "theoretically", "curious", "understand",
    "walk", "left", "able", "mean", "meant", "guess", "forgot", "ahead", "off",
})

# Everyday English synonyms plus Super Jev's existing SYNONYMS pairs (e.g. rebalance/holdings -> watchlist).
GENERAL_SYNONYMS: dict[str, tuple[str, ...]] = {
    "verify": ("check", "feedback", "validate", "confirm"),
    "rebalance": ("watchlist", "allocation"),
    "holdings": ("positions", "watchlist"),
    "money": ("funding", "revenue", "cash"),
    "kidney": ("renal",),
    "renal": ("kidney",),
    "mom": ("mother",),
    "mother": ("mom",),
    "dad": ("father",),
    "father": ("dad",),
    "computer": ("hardware", "machine", "desktop", "workstation"),
    "hardware": ("computer", "machine", "gpu", "cpu"),
    "quirk": ("bug", "issue", "gotcha", "glitch"),
    "kick": ("ban", "cancel", "terminate", "discipline", "suspend"),
    "failing": ("broken", "error", "retry", "down", "failure"),
    "fail": ("broken", "error", "retry", "failure"),
    "stuck": ("frozen", "hung", "unresponsive", "stopped", "dead"),
    "stopped": ("stuck", "frozen", "hung", "unresponsive"),
    "philosophy": ("framework", "principles", "guidelines", "rules"),
    "information": ("fact", "facts", "data", "claim", "evidence"),
    "open": ("pending", "unresolved", "outstanding", "todo"),
    "pending": ("open", "unresolved", "outstanding", "todo"),
    "signup": ("register", "registration", "enroll", "account", "portal"),
    "increment": ("improve", "improvement", "upgrade", "enhancement"),
    "flow": ("pipeline", "workflow", "process"),
    "steps": ("workflow", "pipeline", "process", "stages"),
    "cycle": ("loop", "pipeline", "workflow"),
    "buying": ("buy", "purchase"),
    "win": ("winning", "winner"),
    "winning": ("win", "winner"),
}

_DATE_YMD_RE = re.compile(r"\b\d{4}-\d{2}-\d{2}\b")
_DATE_YM_RE = re.compile(r"\b\d{4}-\d{2}\b")
_DATE_COMPACT_RE = re.compile(r"\b20\d{6}\b")
_PR_RE = re.compile(r"\bpr-?\d+[a-z]?\b")
_PART_RE = re.compile(r"\bpart-?\d+\b")
_VER_RE = re.compile(r"\bv\d+(?:\.\d+)*\b")
_REV_RE = re.compile(r"\b[rc]\d+[a-z]?\b")
_PG_RE = re.compile(r"\bpg\b")
_FINAL_RE = re.compile(r"\bfinal\d*\b")
_DAILY_SRC_RE = re.compile(r"(?:^|-)source(?:-\d+)?\.md$")
_DIGITS_RE = re.compile(r"\d+")


def singular_of(t: str) -> str:
    """Singular of a plural-looking English word, or '' when it is not one."""
    if len(t) > 4 and t.endswith("ies"):
        return t[:-3] + "y"
    if len(t) > 4 and t.endswith(("sses", "xes", "zes", "ches", "shes")):
        return t[:-2]
    if len(t) > 3 and t.endswith("s") and not t.endswith(("ss", "us", "is")):
        return t[:-1]
    return ""


def stem_word(t: str) -> str:
    """Lightweight general English suffix stemmer (exact match to retrieval_bench.stem_word)."""
    if len(t) <= 3 or t.isdigit():
        return t
    if t.endswith("ies") and len(t) > 4:
        return t[:-3] + "y"
    if t.endswith(("sses", "xes", "zes", "ches", "shes")) and len(t) > 4:
        return t[:-2]
    if t.endswith("ing") and len(t) > 5:
        base = t[:-3]
        if len(base) >= 3 and base[-1] == base[-2] and base[-1] not in "lsz":
            base = base[:-1]
        return base
    if t.endswith("ied") and len(t) > 4:
        return t[:-3] + "y"
    if t.endswith("ed") and len(t) > 4:
        base = t[:-2]
        if len(base) >= 3 and base[-1] == base[-2] and base[-1] not in "lsz":
            base = base[:-1]
        return base
    if t.endswith("ly") and len(t) > 5:
        return t[:-2]
    if t.endswith("er") and len(t) > 5 and not t.endswith(("ter", "ber", "der", "her", "ver", "ner", "mer")):
        return t[:-2]
    if t.endswith("s") and not t.endswith(("ss", "us", "is")) and len(t) > 3:
        return t[:-1]
    return t


def stem_plural_forms(t: str) -> set[str]:
    """Exact + singular + stem + regular plural forms for path/name matching."""
    forms = {t}
    one = singular_of(t)
    if one:
        forms.add(one)
    st = stem_word(t)
    if st:
        forms.add(st)
    if len(t) > 2 and not t.endswith("s"):
        forms.add(t + "s")
        if t.endswith(("s", "x", "z", "ch", "sh")):
            forms.add(t + "es")
        if t.endswith("y") and len(t) > 3:
            forms.add(t[:-1] + "ies")
    return forms


def wide_query_words(raw_words: list[str], extra_stop: frozenset[str] = frozenset()) -> list[str]:
    """Filter query tokens with conversational stopwords, falling back to base stopwords if empty."""
    stop = CONVERSATIONAL_STOPWORDS | extra_stop
    terms = list(dict.fromkeys(w for w in raw_words if len(w) > 2 and w not in stop))
    if not terms:
        base = BASE_STOPWORDS | extra_stop
        terms = list(dict.fromkeys(w for w in raw_words if len(w) > 2 and w not in base))
    return terms


def wide_term_variants(
    terms: list[str],
    vocab,
    synonyms: dict[str, tuple[str, ...]] | dict[str, list[str]] = GENERAL_SYNONYMS,
) -> tuple[dict[str, set[str]], dict[str, set[str]]]:
    """Split each term's vocabulary matches into exact/stem/typo variants (weight 1.0)
    and synonym variants (discounted weight 0.45) so exact matches always outrank synonyms."""
    vset = vocab if isinstance(vocab, (set, frozenset)) else set(vocab)
    vlist = sorted(vset) if not isinstance(vocab, list) else vocab
    exact_out: dict[str, set[str]] = {}
    syn_out: dict[str, set[str]] = {}

    # Pre-index by prefix and length once per query for fast O(|terms|) lookups even on large vocabs.
    by_p5: dict[str, list[str]] = collections.defaultdict(list)
    by_p4: dict[str, list[str]] = collections.defaultdict(list)
    by_p3: dict[str, list[str]] = collections.defaultdict(list)
    by_len: dict[int, list[str]] = collections.defaultdict(list)
    for w in vlist:
        lw = len(w)
        by_len[lw].append(w)
        if lw >= 5:
            by_p5[w[:5]].append(w)
        if lw >= 4:
            by_p4[w[:4]].append(w)
        if lw >= 3:
            by_p3[w[:3]].append(w)

    for t in terms:
        v: set[str] = set()
        sv: set[str] = set()
        lt = len(t)
        if t in vset:
            v.add(t)
        if lt > 5:
            v.update(by_p5.get(t[:5], ()))
        elif lt >= 3:
            pool_p = by_p5.get(t, ()) if lt == 5 else by_p4.get(t, ()) if lt == 4 else by_p3.get(t, ())
            v.update(w for w in pool_p if len(w) - lt <= 2)
        else:
            v.update(w for w in vlist if w.startswith(t) and len(w) - lt <= 2)
        if lt > 3:
            # Exact length window for SequenceMatcher ratio >= 0.80: 2*min/(la+lb) >= 0.80
            lo = (4 * lt + 5) // 6
            hi = (6 * lt) // 4
            grams = {t[i:i + 2] for i in range(lt - 1)}
            near_pool = [
                w for ln in range(lo, hi + 1) for w in by_len.get(ln, ())
                if any(g in w for g in grams)
            ]
            if near_pool:
                v.update(difflib.get_close_matches(t, near_pool, n=3, cutoff=0.80))
        one = singular_of(t)
        if one and one in vset:
            v.add(one)
        st = stem_word(t)
        if st and st != t:
            if st in vset:
                v.add(st)
            lst = len(st)
            if lst >= 4:
                pool_st = by_p5.get(st[:5], ()) if lst >= 5 else by_p4.get(st, ())
                v.update(w for w in pool_st if w.startswith(st) and len(w) - lst <= 3)
        for s in synonyms.get(t, ()):
            if s in vset and s not in v:
                sv.add(s)
        if st:
            for s in synonyms.get(st, ()):
                if s in vset and s not in v:
                    sv.add(s)
        exact_out[t] = v
        syn_out[t] = sv
    return exact_out, syn_out


def soft_coverage_factor(coverage: float) -> float:
    """Smoothly rewards higher query coverage without hard-dropping 0.15-0.49 partial matches."""
    cov = max(0.0, min(1.0, float(coverage)))
    return SOFT_COV_BASE + SOFT_COV_SCALE * (cov ** SOFT_COV_EXP)


def folder_series_keys(path: str, home: Path | None = None) -> tuple[str, str]:
    """Immediate parent folder + normalized series-pattern keys (dates, PR/part/version tags,
    pr-history folders, and daily source digests) for lexical diversity capping."""
    p = Path(path)
    parent = str(p.parent)
    rel = path
    home_str = str(home if home is not None else Path.home())
    if rel.startswith(home_str + "/"):
        rel = rel[len(home_str) + 1:]
    parts = rel.split("/")

    norm_parts = []
    for seg in parts:
        s = seg.lower()
        s = _DATE_YMD_RE.sub("DATE", s)
        s = _DATE_YM_RE.sub("YM", s)
        s = _DATE_COMPACT_RE.sub("DATE", s)
        s = _PR_RE.sub("PR", s)
        s = _PART_RE.sub("PART", s)
        s = _VER_RE.sub("VER", s)
        s = _REV_RE.sub("REV", s)
        s = _PG_RE.sub("REV", s)
        s = _FINAL_RE.sub("REV", s)
        norm_parts.append(s)

    if len(norm_parts) >= 2 and norm_parts[-2].endswith("pr-history"):
        series_key = "/".join(norm_parts[:-1]) + "/PR-HISTORY"
    elif len(norm_parts) >= 2 and _DAILY_SRC_RE.search(norm_parts[-1]):
        series_key = "/".join(norm_parts[:-2]) + "/DAILY-SOURCE"
    else:
        fn = _DIGITS_RE.sub("N", norm_parts[-1])
        series_key = "/".join(norm_parts[:-1] + [fn])

    return parent, series_key


def apply_diversity_cap(
    ranked: list,
    *,
    max_per_folder: int = DIV_MAX_PER_FOLDER,
    max_per_series: int = DIV_MAX_PER_SERIES,
    top_window: int = DIV_MIN_WINDOW,
    home: Path | None = None,
) -> list:
    """Keep at most `max_per_folder` files per immediate parent folder and `max_per_series`
    per normalized series pattern inside the top `top_window` slots. Deferred items are appended
    afterwards in their original score order so nothing is permanently discarded.
    Accepts items shaped as `(score, path, ...)` or plain path strings."""
    kept, deferred = [], []
    folder_cnt: dict[str, int] = collections.Counter()
    series_cnt: dict[str, int] = collections.Counter()
    for item in ranked:
        if len(kept) >= top_window:
            deferred.append(item)
            continue
        path = item if isinstance(item, str) else item[1]
        parent, series = folder_series_keys(path, home=home)
        if folder_cnt[parent] >= max_per_folder or series_cnt[series] >= max_per_series:
            deferred.append(item)
            continue
        folder_cnt[parent] += 1
        series_cnt[series] += 1
        kept.append(item)
    return kept + deferred
