"""Optional, fail-open dense vector branch for Super Jev file retrieval (`hybrid_widefull_blink8m_rrf_k40_55`).

Frozen configuration (blind-validated before any tuning on held-out sets):
  - Model: minishlab/blink-8M (via model2vec + numpy, 256-d L2-normalized static embeddings)
  - Document view: `meta_terms` (path + heading + toc description/purpose + section titles + top 45 body terms)
  - Fusion: Reciprocal Rank Fusion (RRF) with k=40, w_lex=0.5, w_vec=0.5
  - Post-RRF diversity cap: NONE (diversity cap runs inside the lexical branch only)

Fail-open contract:
  - When `SUPERJEV_HYBRID_VEC=0` (or false/no/off) or `model2vec`/`numpy` are not installed,
    returns immediately with zero crash, zero latency hit, and zero side effects; callers
    fall back cleanly and deterministically to `widened_lexical_full`.
  - Embeddings are cached incrementally in a local SQLite file beside `index.sqlite`, keyed
    per path by a content/metadata signature so stale embeddings are automatically invalidated
    whenever any file's sha, mtime/size, or metadata changes.
  - Secret-held files are never passed here; defense-in-depth scrubbing strips secret-shaped
    tokens from metadata strings before encoding or caching.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import threading
from pathlib import Path
from typing import Callable

from lexical_wide import CONVERSATIONAL_STOPWORDS

MODEL_ID = "minishlab/blink-8M"
RRF_K = 40
W_LEX = 0.5
W_VEC = 0.5
VEC_TOP_K = 200
# Minimum cosine similarity for a document to enter the vector candidate list.
# Drops unrelated / zero-similarity documents so vector search never fabricates matches.
VEC_MIN_COSINE = 0.25
# Stricter cosine floor when the lexical branch found zero candidates at all (e.g. nonsense query).
VEC_ALONE_MIN_COSINE = 0.45
# Relative RRF floor for final read-slot selection (keeps top-1..10 single-branch rescues while
# dropping weak single-branch tail noise).
HYBRID_REL_FLOOR = 0.45
# Pre-RRF lexical floor for dual-branch candidates: a document not in `vec_paths` (cosine < VEC_MIN_COSINE)
# must clear lexical-only FALLBACK_REL_FLOOR (0.55) so weak zero-cosine lexical hits never leak; a document
# that IS corroborated by `vec_paths` can also contribute lexical RRF down to 25% of top lexical score
# (and true semantic rescues below 25% still enter via `vec_paths`).
HYBRID_LEX_REL_FLOOR = 0.25
CACHE_FILENAME = "hybrid-vec-blink8m.sqlite"
CACHE_VERSION = 1

_DISABLE_VALUES = frozenset({"0", "false", "no", "off"})

# Defense-in-depth scrubbing of secret-shaped strings before embedding or caching.
_SECRET_PATTERNS = (
    re.compile(r"\b(?:sk|pk|rk|ghp|gho|ghu|ghs|xoxb|xoxp|AIza)[A-Za-z0-9_\-]{12,}\b"),
    re.compile(r"\b[0-9a-f]{32,}\b", re.I),
    re.compile(r"(?i)(?:password|passwd|api[_-]?key|secret[_-]?key|bearer|token)\s*[:=]\s*\S+"),
)
_HEX_CHARS = frozenset("0123456789abcdef")
_PATH_SEP_RE = re.compile(r"[/_\-.]+")

# Process-local caches (lazy; zero import overhead when disabled or unavailable).
_DEPS_AVAILABLE: bool | None = None
_MODEL_CACHE: dict[str, object] = {}


def reset_runtime_caches() -> None:
    """Reset process-local availability and model caches (for unit tests)."""
    global _DEPS_AVAILABLE
    _DEPS_AVAILABLE = None
    _MODEL_CACHE.clear()


def env_disabled(env=None) -> bool:
    """True when SUPERJEV_HYBRID_VEC explicitly disables the vector branch."""
    src = os.environ if env is None else env
    val = str(src.get("SUPERJEV_HYBRID_VEC", "1")).strip().lower()
    return val in _DISABLE_VALUES


def deps_available() -> bool:
    """Return True iff numpy and model2vec can be imported (cached once per process)."""
    global _DEPS_AVAILABLE
    if _DEPS_AVAILABLE is None:
        try:
            import numpy  # noqa: F401
            import model2vec  # noqa: F401
            _DEPS_AVAILABLE = True
        except Exception:
            _DEPS_AVAILABLE = False
    return _DEPS_AVAILABLE


def is_enabled(env=None, *, has_custom_encoder: bool = False) -> bool:
    """True iff the hybrid vector branch should run for this call."""
    if env_disabled(env):
        return False
    if has_custom_encoder:
        try:
            import numpy  # noqa: F401
            return True
        except Exception:
            return False
    return deps_available()


def resolved_model_id(env=None) -> str:
    src = os.environ if env is None else env
    return str(src.get("SUPERJEV_HYBRID_MODEL") or MODEL_ID).strip() or MODEL_ID


def scrub_text(text: str) -> str:
    """Defense-in-depth scrub of secret-shaped strings and whitespace collapse."""
    if not text:
        return ""
    out = text
    for pat in _SECRET_PATTERNS:
        out = pat.sub("[REDACTED]", out)
    return " ".join(out.split())


def build_meta_terms_text(
    path: str,
    *,
    heading: str = "",
    toc_desc: str = "",
    purpose: str = "",
    parts: list[str] | tuple[str, ...] = (),
    whole: dict[str, int] | None = None,
    home: Path | None = None,
) -> str:
    """Build the exact frozen `meta_terms` text view for one file.

    Matches export_m2v_bench_data.build_doc_texts:
      meta_text       = " | ".join([rel_spaced, heading, toc_desc or purpose, parts])[:1200]
      top_terms       = top 45 non-stopword, non-hex body tokens from `whole`
      meta_terms_text = (meta_text + " | " + " ".join(top_terms))[:1600]
    """
    home_str = str(home if home is not None else Path.home()) + "/"
    rel = path[len(home_str):] if path.startswith(home_str) else path
    rel_spaced = _PATH_SEP_RE.sub(" ", rel)

    heading_c = scrub_text(heading)
    toc_c = scrub_text(toc_desc)
    purpose_c = scrub_text(purpose)
    parts_c = scrub_text(" ; ".join(
        str(p).strip() for p in list(parts)[:15]
        if str(p).strip() and str(p).strip() != "<intro>"
    ))

    meta_pieces = [rel_spaced]
    if heading_c:
        meta_pieces.append(heading_c)
    if toc_c:
        meta_pieces.append(toc_c)
    elif purpose_c:
        meta_pieces.append(purpose_c)
    if parts_c:
        meta_pieces.append(parts_c)
    meta_text = " | ".join(p for p in meta_pieces if p)[:1200]

    if whole:
        top_terms = [
            w for w, _c in sorted(whole.items(), key=lambda kv: (-kv[1], kv[0]))
            if len(w) > 2
            and not w.isdigit()
            and w not in CONVERSATIONAL_STOPWORDS
            and not (len(w) >= 10 and all(ch in _HEX_CHARS for ch in w))
        ][:45]
        if top_terms:
            return (meta_text + " | " + " ".join(top_terms))[:1600]
    return meta_text


def doc_signature(sha: str, meta_terms_text: str) -> str:
    """Stable content+metadata signature for automatic cache invalidation."""
    return hashlib.sha256(f"{sha}\n{meta_terms_text}".encode("utf-8", "replace")).hexdigest()[:32]


def rrf_fuse(
    lex_paths: list[str],
    vec_paths: list[str],
    *,
    k: int = RRF_K,
    w_lex: float = W_LEX,
    w_vec: float = W_VEC,
    limit: int = VEC_TOP_K,
) -> list[tuple[float, str]]:
    """Reciprocal Rank Fusion (frozen defaults: k=40, w_lex=0.5, w_vec=0.5, NO post-RRF diversity cap).

    Returns [(rrf_score, path), ...] sorted descending by score, tie-broken by lexical rank first
    (so a lexical match beats a tied vector-only file) and then by path ascending.
    """
    scores: dict[str, float] = {}
    lex_rank: dict[str, int] = {}
    for idx, p in enumerate(lex_paths, start=1):
        scores[p] = scores.get(p, 0.0) + w_lex / (k + idx)
        lex_rank.setdefault(p, idx)
    for idx, p in enumerate(vec_paths, start=1):
        scores[p] = scores.get(p, 0.0) + w_vec / (k + idx)
    ranked = sorted(scores.items(), key=lambda kv: (-round(kv[1], 6), lex_rank.get(kv[0], 10**9), kv[0]))
    return [(round(sc, 6), p) for p, sc in ranked[:limit]]


def _resolve_local_model_dir(model_id: str) -> str:
    """Resolve `model_id` strictly from a local directory or the local HuggingFace cache.

    Never makes any network request during an ask: if the model snapshot is not already
    present on disk, raises FileNotFoundError so callers fail open cleanly to lexical search.
    """
    local_dir = Path(model_id).expanduser()
    if local_dir.is_dir():
        return str(local_dir)
    # The hub cache's own layout, read directly (importing huggingface_hub costs 0.3 s per ask).
    hub = Path(os.environ.get("HF_HUB_CACHE") or os.environ.get("HUGGINGFACE_HUB_CACHE")
               or Path(os.environ.get("HF_HOME") or Path(os.environ.get("XDG_CACHE_HOME") or "~/.cache") / "huggingface") / "hub").expanduser()
    repo = hub / ("models--" + model_id.replace("/", "--"))
    try:
        snap = repo / "snapshots" / (repo / "refs" / "main").read_text().strip()
        if (snap / "model.safetensors").is_file():
            return str(snap)
    except OSError:
        pass
    raise FileNotFoundError(
        f"model '{model_id}' not in local cache (offline-only; cache it locally or set SUPERJEV_HYBRID_MODEL)"
    )


def _static_model(cls, folder: Path):
    """The model built from its three files with the library's own constructor, or None for a layout this does not know.
    from_pretrained() gives the same model but imports the hub client and an HTTP stack first (0.4 s per ask)."""
    try:
        from safetensors.numpy import load_file
        from tokenizers import Tokenizer
        config = json.loads((folder / "config.json").read_text())
        tensors = load_file(folder / "model.safetensors")
        if "embeddings" not in tensors or set(tensors) - {"embeddings", "weights", "mapping"}:
            return None
        return cls(vectors=tensors["embeddings"], tokenizer=Tokenizer.from_file(str(folder / "tokenizer.json")), config=config,
                   weights=tensors.get("weights"), token_mapping=tensors.get("mapping"),
                   normalize=config.get("normalize", False), max_length=config.get("max_length", 512))
    except Exception:  # noqa: BLE001 -- another library version or layout: its own loader decides
        return None


_LOAD_LOCK = threading.Lock()


def warm() -> threading.Thread:
    """Load the libraries and the model beside the ask's own disk reads (0.2 to 0.3 s that the vector step then does not
    wait for). It ends with the ask; a failure here is met again, and handled, by the search itself."""
    def load():
        try:
            if is_enabled():
                _load_model_encoder(resolved_model_id())
        except Exception:  # noqa: BLE001
            pass
    t = threading.Thread(target=load)
    t.start()
    return t


def _load_model_encoder(model_id: str) -> Callable[[list[str]], object]:
    """Lazily load and cache StaticModel from local disk ONLY (zero network calls)."""
    with _LOAD_LOCK:
        return _load_model_encoder_locked(model_id)


def _load_model_encoder_locked(model_id: str) -> Callable[[list[str]], object]:
    model = _MODEL_CACHE.get(model_id)
    if model is None:
        from model2vec import StaticModel
        local_dir = _resolve_local_model_dir(model_id)
        model = _static_model(StaticModel, Path(local_dir)) or StaticModel.from_pretrained(local_dir)
        _MODEL_CACHE[model_id] = model
    return model.encode


def _l2_normalize(arr):
    import numpy as np
    mat = np.asarray(arr, dtype=np.float32)
    if mat.ndim == 1:
        norm = float(np.linalg.norm(mat))
        return mat / norm if norm > 1e-12 else mat
    norms = np.linalg.norm(mat, axis=1, keepdims=True)
    return mat / np.maximum(norms, 1e-12)


class VectorCache:
    """Incremental SQLite embedding cache stored beside index.sqlite.

    Auto-invalidates globally if CACHE_VERSION or model_id changes, and per-document
    whenever a file's `doc_sig` (sha + metadata hash) changes.
    """

    def __init__(self, cache_path: Path, model_id: str = MODEL_ID):
        self.path = Path(cache_path)
        self.model_id = model_id
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(str(self.path), timeout=5.0)
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA synchronous=NORMAL")
        self.db.execute("CREATE TABLE IF NOT EXISTS meta(k TEXT PRIMARY KEY, v TEXT NOT NULL)")
        self.db.execute(
            "CREATE TABLE IF NOT EXISTS doc_vecs("
            "path TEXT PRIMARY KEY, doc_sig TEXT NOT NULL, dim INTEGER NOT NULL, vec BLOB NOT NULL)"
        )
        self._check_header()

    def _check_header(self) -> None:
        meta = dict(self.db.execute("SELECT k, v FROM meta"))
        if meta.get("cache_version") != str(CACHE_VERSION) or meta.get("model_id") != self.model_id:
            self.db.execute("DELETE FROM doc_vecs")
            self.db.execute("INSERT OR REPLACE INTO meta VALUES('cache_version', ?)", (str(CACHE_VERSION),))
            self.db.execute("INSERT OR REPLACE INTO meta VALUES('model_id', ?)", (self.model_id,))
            self.db.commit()

    def close(self) -> None:
        try:
            self.db.close()
        except Exception:
            pass

    def lookup(self, paths: list[str]) -> dict[str, tuple[str, int, bytes]]:
        """Return {path: (doc_sig, dim, blob)} for cached rows matching `paths`."""
        out: dict[str, tuple[str, int, bytes]] = {}
        for i in range(0, len(paths), 500):
            chunk = paths[i:i + 500]
            q = ",".join("?" * len(chunk))
            for p, sig, dim, blob in self.db.execute(
                f"SELECT path, doc_sig, dim, vec FROM doc_vecs WHERE path IN ({q})", chunk
            ):
                out[p] = (sig, int(dim), bytes(blob))
        return out

    def put_many(self, rows: list[tuple[str, str, int, bytes]]) -> None:
        if not rows:
            return
        self.db.executemany(
            "INSERT OR REPLACE INTO doc_vecs(path, doc_sig, dim, vec) VALUES(?, ?, ?, ?)", rows
        )
        self.db.commit()

    def prune(self, keep_paths: set[str]) -> int:
        """Delete cached embeddings for paths no longer present in the corpus."""
        have = [r[0] for r in self.db.execute("SELECT path FROM doc_vecs")]
        gone = [p for p in have if p not in keep_paths]
        if gone:
            for i in range(0, len(gone), 500):
                chunk = gone[i:i + 500]
                self.db.execute(f"DELETE FROM doc_vecs WHERE path IN ({','.join('?' * len(chunk))})", chunk)
            self.db.commit()
        return len(gone)


def _rank_matrix(paths: list[str], mat, qv, top_k: int, *, min_cosine: float = VEC_MIN_COSINE, keep=None) -> list[str]:
    import numpy as np
    if not paths or mat.shape[0] == 0:
        return []
    qnorm = float(np.linalg.norm(qv))
    if qnorm <= 1e-12:
        return []
    scores = mat @ qv
    eligible = np.flatnonzero(scores >= min_cosine)
    if eligible.size == 0:
        return []
    if keep is not None:  # a per-file rule too slow for the whole corpus: asked best-first, until top_k pass
        out = []
        for i in sorted(eligible.tolist(), key=lambda i: (-float(scores[i]), paths[i])):
            if keep(paths[i]):
                out.append(paths[i])
                if len(out) == top_k:
                    break
        return out
    k_eff = min(top_k, int(eligible.size))
    if k_eff < int(eligible.size):
        sub_scores = scores[eligible]
        part = np.argpartition(-sub_scores, k_eff - 1)[:k_eff]
        cand_idx = eligible[part].tolist()
    else:
        cand_idx = eligible.tolist()
    # Deterministic tie-break: score descending, then path ascending.
    ordered = sorted(cand_idx, key=lambda i: (-float(scores[i]), paths[i]))
    return [paths[i] for i in ordered[:k_eff]]


def search_vector_docs(
    question: str,
    docs: dict[str, tuple[str, str]],
    *,
    cache_path: Path | None = None,
    model_id: str | None = None,
    top_k: int = VEC_TOP_K,
    min_cosine: float = VEC_MIN_COSINE,
    encoder: Callable[[list[str]], object] | None = None,
    prune_cache: bool = False,
    env=None,
) -> tuple[list[str], dict]:
    """Score `docs` (`{path: (doc_sig, meta_terms_text)}`) with frozen blink-8M embeddings.

    Returns `(vec_paths, trace_info)`. Fails open cleanly with `([], {"used": False, ...})`
    whenever disabled, model2vec unavailable, or any runtime error occurs.
    """
    if not docs or not question.strip():
        return [], {"used": False, "reason": "empty input"}
    if not is_enabled(env, has_custom_encoder=encoder is not None):
        why = "disabled via SUPERJEV_HYBRID_VEC" if env_disabled(env) else "model2vec unavailable"
        return [], {"used": False, "reason": why}

    mid = model_id or resolved_model_id(env)
    cache: VectorCache | None = None
    try:
        import numpy as np
        encode_fn = encoder if encoder is not None else _load_model_encoder(mid)
        sorted_paths = sorted(docs.keys())
        cached: dict[str, tuple[str, int, bytes]] = {}
        if cache_path is not None:
            try:
                cache = VectorCache(cache_path, model_id=mid)
                cached = cache.lookup(sorted_paths)
            except Exception:
                cache = None
                cached = {}

        hits = 0
        misses_paths: list[str] = []
        misses_texts: list[str] = []
        vec_by_path: dict[str, object] = {}
        expected_dim: int | None = None

        for p in sorted_paths:
            sig, text = docs[p]
            row = cached.get(p)
            if row is not None and row[0] == sig and len(row[2]) == row[1] * 4:
                if expected_dim is None:
                    expected_dim = row[1]
                if row[1] == expected_dim:
                    vec_by_path[p] = np.frombuffer(row[2], dtype=np.float32)
                    hits += 1
                    continue
            misses_paths.append(p)
            misses_texts.append(text)

        if misses_paths:
            encoded = _l2_normalize(encode_fn(misses_texts))
            if encoded.ndim != 2 or encoded.shape[0] != len(misses_paths):
                raise ValueError(f"unexpected embedding matrix shape: {encoded.shape}")
            dim = int(encoded.shape[1])
            if expected_dim is not None and dim != expected_dim:
                # Dimension changed (e.g. model changed under same id): re-encode all cleanly.
                all_texts = [docs[p][1] for p in sorted_paths]
                encoded = _l2_normalize(encode_fn(all_texts))
                dim = int(encoded.shape[1])
                misses_paths = sorted_paths
                vec_by_path.clear()
                hits = 0
            to_store = []
            for idx, p in enumerate(misses_paths):
                v = np.ascontiguousarray(encoded[idx], dtype=np.float32)
                vec_by_path[p] = v
                to_store.append((p, docs[p][0], dim, v.tobytes()))
            if cache is not None:
                try:
                    cache.put_many(to_store)
                except Exception:
                    pass

        if cache is not None and prune_cache:
            try:
                cache.prune(set(sorted_paths))
            except Exception:
                pass

        mat = np.stack([vec_by_path[p] for p in sorted_paths], axis=0)
        q_raw = encode_fn([question])
        qv = _l2_normalize(np.asarray(q_raw, dtype=np.float32)[0])
        if qv.shape[0] != mat.shape[1]:
            raise ValueError(f"query dim {qv.shape[0]} != doc dim {mat.shape[1]}")
        vec_paths = _rank_matrix(sorted_paths, mat, qv, top_k=top_k, min_cosine=min_cosine)
        return vec_paths, {
            "used": True,
            "model": mid,
            "docs": len(sorted_paths),
            "cache_hits": hits,
            "cache_misses": len(misses_paths),
            "min_cosine": min_cosine,
            "top_k": len(vec_paths),
        }
    except Exception as e:
        return [], {"used": False, "reason": f"{type(e).__name__}: {str(e)[:120]}"}
    finally:
        if cache is not None:
            cache.close()


def _load_meta_from_index(
    db: sqlite3.Connection,
    paths: list[str],
    *,
    home: Path | None = None,
) -> dict[str, str]:
    """Read witems + toc + tocpage for `paths` from index.sqlite and build `meta_terms` strings."""
    witems: dict[str, dict] = {}
    tocs: dict[str, str] = {}
    tocpages: dict[str, tuple[str, list[str]]] = {}
    for i in range(0, len(paths), 500):
        chunk = paths[i:i + 500]
        q = ",".join("?" * len(chunk))
        for p, rj in db.execute(f"SELECT path, json FROM witems WHERE path IN ({q})", chunk):
            try:
                witems[p] = json.loads(rj)
            except Exception:
                pass
        for p, rj in db.execute(f"SELECT path, json FROM toc WHERE path IN ({q})", chunk):
            try:
                tocs[p] = json.loads(rj).get("description", "") or ""
            except Exception:
                pass
        for p, rj in db.execute(f"SELECT path, json FROM tocpage WHERE path IN ({q})", chunk):
            try:
                tp = json.loads(rj).get("toc") or {}
                purpose = tp.get("purpose") or ""
                parts = [
                    str(x.get("name", "")).strip()
                    for x in (tp.get("parts") or [])[:15]
                    if str(x.get("name", "")).strip() and str(x.get("name", "")).strip() != "<intro>"
                ]
                tocpages[p] = (purpose, parts)
            except Exception:
                pass

    out: dict[str, str] = {}
    for p in paths:
        item = witems.get(p)
        if not item or item.get("secret"):
            continue
        purpose, parts = tocpages.get(p, ("", []))
        out[p] = build_meta_terms_text(
            p,
            heading=item.get("heading") or "",
            toc_desc=tocs.get(p, ""),
            purpose=purpose,
            parts=parts,
            whole=item.get("whole") or {},
            home=home,
        )
    return out


def search_index_sqlite(
    question: str,
    db: sqlite3.Connection,
    pointers: list[str],
    who: tuple[str, ...] | list[str] = (),
    *,
    skip: set[str] | frozenset[str] = frozenset(),
    out_of_scope_fn: Callable[[str], bool] | None = None,
    test_material_fn: Callable[[str, str], bool] | None = None,
    extra_docs: dict[str, tuple[str, str, str]] | None = None,
    cache_path: Path | None = None,
    model_id: str | None = None,
    top_k: int = VEC_TOP_K,
    min_cosine: float = VEC_MIN_COSINE,
    encoder: Callable[[list[str]], object] | None = None,
    home: Path | None = None,
    env=None,
) -> tuple[list[str], dict[str, str], dict]:
    """Run the frozen blink-8M vector branch directly over `index.sqlite`'s scoped corpus.

    Cache-first: reads `fts_map` + `toc`/`tocpage` signatures first and only parses `witems`
    for cache misses (new or changed files). Secret-held files are excluded (`witems.secret`).
    `extra_docs`: optional `{path: (pointer, doc_sig, meta_terms_text or a function making it)}` for edited docs
    outside `fts_map`; their vectors are stored by signature like the indexed ones.

    Returns `(vec_paths, ptr_by_path, trace_info)`. Fails open cleanly on any error.
    """
    if not question.strip() or (not pointers and not extra_docs):
        return [], {}, {"used": False, "reason": "empty input"}
    if not is_enabled(env, has_custom_encoder=encoder is not None):
        why = "disabled via SUPERJEV_HYBRID_VEC" if env_disabled(env) else "model2vec unavailable"
        return [], {}, {"used": False, "reason": why}

    mid = model_id or resolved_model_id(env)
    cache: VectorCache | None = None
    try:
        import numpy as np
        ptr_by_path: dict[str, str] = {}
        sig_by_path: dict[str, str] = {}
        index_paths: list[str] = []

        if pointers:
            sql = (
                "SELECT m.path, m.pointer, m.sha, m.lab "
                "FROM fts_map m JOIN files f ON f.path = m.path AND f.pointer = m.pointer AND f.sha256 = m.sha "
                f"WHERE m.pointer IN ({','.join('?' * len(pointers))})"
            )
            args: list[str] = list(pointers)
            if who:
                sql += f" AND (m.person='' OR m.person IN ({','.join('?' * len(who))}))"
                args.extend(list(who))
            for path, ptr, sha, lab in db.execute(sql, args):
                if path in skip:
                    continue
                if out_of_scope_fn is not None and out_of_scope_fn(path):
                    continue
                ptr_by_path[path] = ptr
                # Signature combines file content sha + stored label blob so label edits also invalidate cache.
                sig_by_path[path] = hashlib.sha256(f"{sha}\n{lab or ''}".encode("utf-8", "replace")).hexdigest()[:32]
                index_paths.append(path)

        extra_meta: dict[str, str] = {}
        for path, (ptr, sig, text) in (extra_docs or {}).items():
            if path in skip:
                continue
            if out_of_scope_fn is not None and out_of_scope_fn(path):
                continue
            if test_material_fn is not None and test_material_fn(path, ptr):
                continue
            ptr_by_path[path] = ptr
            sig_by_path[path] = sig
            extra_meta[path] = text

        def text_of(path):
            text = extra_meta[path]
            return text() if callable(text) else text

        all_paths = sorted(ptr_by_path.keys())
        if not all_paths:
            return [], {}, {"used": False, "reason": "no eligible docs"}

        encode_fn = encoder if encoder is not None else _load_model_encoder(mid)
        cached: dict[str, tuple[str, int, bytes]] = {}
        if cache_path is not None:
            try:
                cache = VectorCache(cache_path, model_id=mid)
                cached = cache.lookup(all_paths)
            except Exception:
                cache = None
                cached = {}

        hits = 0
        vec_by_path: dict[str, object] = {}
        miss_index_paths: list[str] = []
        miss_extra_paths: list[str] = []
        expected_dim: int | None = None

        for p in all_paths:
            sig = sig_by_path[p]
            row = cached.get(p)
            if row is not None and row[0] == sig and len(row[2]) == row[1] * 4:
                if expected_dim is None:
                    expected_dim = row[1]
                if row[1] == expected_dim:
                    vec_by_path[p] = np.frombuffer(row[2], dtype=np.float32)
                    hits += 1
                    continue
            if p in extra_meta:
                miss_extra_paths.append(p)
            else:
                miss_index_paths.append(p)

        # Parse witems/toc/tocpage ONLY for index cache misses!
        miss_texts_map: dict[str, str] = {}
        if miss_index_paths:
            miss_texts_map.update(_load_meta_from_index(db, miss_index_paths, home=home))
        for p in miss_extra_paths:
            miss_texts_map[p] = text_of(p)

        # Drop any index path whose witem was missing or marked secret.
        miss_paths_valid = [p for p in (miss_index_paths + miss_extra_paths) if p in miss_texts_map]
        if miss_paths_valid:
            encoded = _l2_normalize(encode_fn([miss_texts_map[p] for p in miss_paths_valid]))
            if encoded.ndim != 2 or encoded.shape[0] != len(miss_paths_valid):
                raise ValueError(f"unexpected embedding matrix shape: {encoded.shape}")
            dim = int(encoded.shape[1])
            if expected_dim is not None and dim != expected_dim:
                # Re-encode everything cleanly if embedding dimension changed.
                full_texts = _load_meta_from_index(db, [p for p in all_paths if p not in extra_meta], home=home)
                full_texts.update({p: text_of(p) for p in extra_meta})
                valid_all = [p for p in all_paths if p in full_texts]
                encoded = _l2_normalize(encode_fn([full_texts[p] for p in valid_all]))
                dim = int(encoded.shape[1])
                vec_by_path.clear()
                hits = 0
                miss_paths_valid = valid_all
            to_store = []
            for idx, p in enumerate(miss_paths_valid):
                v = np.ascontiguousarray(encoded[idx], dtype=np.float32)
                vec_by_path[p] = v
                to_store.append((p, sig_by_path[p], dim, v.tobytes()))
            if cache is not None and to_store:
                try:
                    cache.put_many(to_store)
                except Exception:
                    pass

        eligible_paths = [p for p in all_paths if p in vec_by_path]
        if not eligible_paths:
            return [], {}, {"used": False, "reason": "no embeddable docs"}

        mat = np.stack([vec_by_path[p] for p in eligible_paths], axis=0)
        q_raw = encode_fn([question])
        qv = _l2_normalize(np.asarray(q_raw, dtype=np.float32)[0])
        if qv.shape[0] != mat.shape[1]:
            raise ValueError(f"query dim {qv.shape[0]} != doc dim {mat.shape[1]}")
        vec_paths = _rank_matrix(eligible_paths, mat, qv, top_k=top_k, min_cosine=min_cosine,
                                 keep=(lambda p: not test_material_fn(p, ptr_by_path[p])) if test_material_fn else None)
        return vec_paths, ptr_by_path, {
            "used": True,
            "model": mid,
            "docs": len(eligible_paths),
            "cache_hits": hits,
            "cache_misses": len(miss_paths_valid),
            "min_cosine": min_cosine,
            "top_k": len(vec_paths),
        }
    except Exception as e:
        return [], {}, {"used": False, "reason": f"{type(e).__name__}: {str(e)[:120]}"}
    finally:
        if cache is not None:
            cache.close()
