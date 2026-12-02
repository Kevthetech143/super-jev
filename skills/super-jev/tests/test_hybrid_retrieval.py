#!/usr/bin/env python3
"""Offline unit tests for widened lexical file retrieval (`lexical_wide.py`),
optional fail-open dense vector + RRF fusion (`hybrid_vec.py`), and their integration
with `ask.py` and `file_index.py` (no network, no model2vec download required).

    python3 -m pytest skills/super-jev/tests/test_hybrid_retrieval.py -q
"""
import hashlib
import importlib.util
import json
import sys
from pathlib import Path

try:
    import numpy as np
except ImportError:  # pragma: no cover - stdlib-only environments (e.g. CI)
    np = None
import pytest

NEEDS_NP = pytest.mark.skipif(np is None, reason="optional numpy not installed")

SKILL = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SKILL))

import file_index  # noqa: E402
import hybrid_vec  # noqa: E402
import lexical_wide  # noqa: E402

spec = importlib.util.spec_from_file_location("ask_hybrid_test", SKILL / "ask.py")
ask = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ask)


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    monkeypatch.setattr(ask, "_STAGE", {})
    monkeypatch.setitem(ask._CLAIM, "text", None)
    hybrid_vec.reset_runtime_caches()
    yield
    hybrid_vec.reset_runtime_caches()


def _cache(files):
    return {
        str(p): {"sha256": hashlib.sha256(p.read_bytes()).hexdigest(), "pass": True, "description": "", "question": ""}
        for p in files
    }


def _bow_encoder(vocab_axes: list[str]):
    """Deterministic lightweight bag-of-words fake encoder (mimics StaticModel.encode)."""
    calls = []

    def encode(texts: list[str]):
        calls.append(list(texts))
        mat = np.zeros((len(texts), len(vocab_axes)), dtype=np.float32)
        for i, txt in enumerate(texts):
            low = txt.lower()
            for j, tok in enumerate(vocab_axes):
                if tok in low:
                    mat[i, j] += 1.0
            if float(np.linalg.norm(mat[i])) == 0.0:
                mat[i, -1] = 1e-3
        return mat

    return encode, calls


# ---------------------------------------------------------------- lexical_wide.py

def test_stem_word_and_discounted_synonyms():
    assert lexical_wide.stem_word("policies") == "policy"
    assert lexical_wide.stem_word("running") == "run"
    assert lexical_wide.stem_word("stopped") == "stop"
    assert lexical_wide.stem_word("taxes") == "tax"
    assert lexical_wide.stem_word("glass") == "glass"
    assert lexical_wide.stem_word("status") == "status"

    vocab = ["renal", "kidney", "frozen", "stuck", "policy", "run"]
    exact, syns = lexical_wide.wide_term_variants(["kidney", "policies", "running", "stuck"], vocab)
    assert "kidney" in exact["kidney"] and "renal" in syns["kidney"] and "renal" not in exact["kidney"]
    assert "policy" in exact["policies"]
    assert "run" in exact["running"]
    assert "stuck" in exact["stuck"] and "frozen" in syns["stuck"]


def test_exact_match_outranks_synonym_only_match(tmp_path, monkeypatch):
    exact_f = tmp_path / "kidney-labs.md"
    syn_f = tmp_path / "renal-panel.md"
    pad = [tmp_path / f"pad{i}.md" for i in range(6)]
    exact_f.write_text("# Kidney labs\nKidney filtration rate checked in June.\n")
    syn_f.write_text("# Renal panel\nRenal filtration rate checked in June.\n")
    for i, f in enumerate(pad):
        f.write_text(f"# Pad {i}\nUnrelated grocery list item {i}.\n")
    monkeypatch.setattr(ask, "load_cache_files", lambda ptr: _cache([exact_f, syn_f, *pad]))
    monkeypatch.setenv("SUPERJEV_HYBRID_VEC", "0")

    res = ask.word_search("what was the kidney filtration rate", ["p1"], limit=5)
    paths = [p for _, p, _ in res]
    assert paths[:2] == [str(exact_f), str(syn_f)]


def test_widened_lexical_rescues_partial_coverage_and_stemming(tmp_path, monkeypatch):
    target = tmp_path / "caregiver-shifts.md"
    noise = [tmp_path / f"noise{i}.md" for i in range(6)]
    target.write_text("# Time4Care backfill\nLogging missing caregiver shift hours rule: max 8 per day.\n")
    for i, f in enumerate(noise):
        f.write_text(f"# Misc {i}\nGarden schedule and watering notes {i}.\n")
    monkeypatch.setattr(ask, "load_cache_files", lambda ptr: _cache([target, *noise]))
    monkeypatch.setenv("SUPERJEV_HYBRID_VEC", "0")

    # Long conversational query where only a fraction of terms appear in the file (coverage ~0.3-0.45)
    res = ask.word_search(
        "hey what hours rule did we actually set for logging missing caregiver shifts in Time4Care",
        ["p1"],
        limit=5,
    )
    assert res and res[0][1] == str(target)


def test_diversity_cap_limits_series_and_folder_flooding_and_defers_not_drops(tmp_path):
    pr_dir = tmp_path / "superjev-pr-history"
    pr_dir.mkdir()
    dated_dir = tmp_path / "ideas"
    dated_dir.mkdir()
    other_dir = tmp_path / "plans"
    other_dir.mkdir()

    ranked = [
        (10.0, str(pr_dir / "pr-101-alpha.md"), "p1"),
        (9.9, str(pr_dir / "pr-102-beta.md"), "p1"),
        (9.8, str(pr_dir / "pr-103-gamma.md"), "p1"),
        (9.7, str(pr_dir / "pr-104-delta.md"), "p1"),
        (9.6, str(dated_dir / "2026-11-01-topics.md"), "p1"),
        (9.5, str(dated_dir / "2026-11-02-topics.md"), "p1"),
        (9.4, str(dated_dir / "2026-11-03-topics.md"), "p1"),
        (8.5, str(other_dir / "real-plan.md"), "p1"),
    ]
    capped = lexical_wide.apply_diversity_cap(ranked, max_per_folder=4, max_per_series=2, top_window=25)
    # Nothing dropped: all 8 preserved, deferred items appended at the end.
    assert len(capped) == len(ranked)
    top5 = [Path(p).name for _, p, _ in capped[:5]]
    assert top5 == [
        "pr-101-alpha.md",
        "pr-102-beta.md",
        "2026-11-01-topics.md",
        "2026-11-02-topics.md",
        "real-plan.md",
    ]


# ---------------------------------------------------------------- hybrid_vec.py

def test_rrf_fuse_exact_k40_50_50_and_no_post_rrf_diversity_cap():
    # Verify exact frozen RRF formula: w_lex/(40+rank_lex) + w_vec/(40+rank_vec)
    lex = ["/a/1.md", "/a/2.md", "/a/3.md", "/a/4.md", "/a/5.md"]
    vec = ["/b/gold.md", "/a/3.md", "/a/4.md", "/a/5.md", "/a/2.md"]
    fused = hybrid_vec.rrf_fuse(lex, vec)
    by_p = {p: sc for sc, p in fused}

    assert abs(by_p["/a/3.md"] - (0.5 / 43 + 0.5 / 42)) < 1e-6
    assert abs(by_p["/a/2.md"] - (0.5 / 42 + 0.5 / 45)) < 1e-6
    assert abs(by_p["/b/gold.md"] - (0.5 / 41)) < 1e-6
    # /a/3.md (rank 3 lex + rank 2 vec) beats /a/1.md (rank 1 lex only)
    assert fused[0][1] == "/a/3.md"
    # Confirm NO post-RRF diversity cap: all /a/N.md files stay in their pure RRF order
    same_folder_top4 = [p for _, p in fused[:4] if p.startswith("/a/")]
    assert len(same_folder_top4) == 4


def test_build_meta_terms_text_scrubs_secrets_and_filters_hex_and_stopwords():
    raw_secret = "api_" + "key: " + "sk-" + "live-" + "AbCdEf" + "1234567890"
    text = hybrid_vec.build_meta_terms_text(
        "/home/alice/notes/plans/sample-plan.md",
        heading=f"Plan {raw_secret}",
        toc_desc="Quarterly roadmap overview",
        parts=["<intro>", "Milestones", "Risks"],
        whole={"roadmap": 9, "really": 20, "deadbeefcafe01234567": 50, "milestone": 4, "12345": 30},
        home=Path("/home/alice"),
    )
    assert ("sk-" + "live-") not in text and "[REDACTED]" in text
    assert "deadbeefcafe01234567" not in text
    assert "really" not in text.split("|")[-1].split()
    assert "roadmap" in text and "milestone" in text
    assert "<intro>" not in text and "Milestones ; Risks" in text


@NEEDS_NP
def test_vector_cache_incremental_hit_miss_invalidation_and_pruning(tmp_path):
    cache_path = tmp_path / hybrid_vec.CACHE_FILENAME
    enc, calls = _bow_encoder(["alpha", "beta", "gamma", "other"])

    docs_v1 = {
        "/d/a.md": (hybrid_vec.doc_signature("sha1", "alpha notes"), "alpha notes"),
        "/d/b.md": (hybrid_vec.doc_signature("sha2", "beta notes"), "beta notes"),
    }
    res1, tr1 = hybrid_vec.search_vector_docs("alpha query", docs_v1, cache_path=cache_path, encoder=enc)
    assert tr1["used"] is True and tr1["cache_hits"] == 0 and tr1["cache_misses"] == 2
    assert res1[0] == "/d/a.md"
    assert len(calls) == 2  # 1 doc batch + 1 query

    # Second query with unchanged docs: 100% cache hit, only query is encoded!
    res2, tr2 = hybrid_vec.search_vector_docs("beta query", docs_v1, cache_path=cache_path, encoder=enc)
    assert tr2["used"] is True and tr2["cache_hits"] == 2 and tr2["cache_misses"] == 0
    assert res2[0] == "/d/b.md"
    assert len(calls) == 3  # +1 query only

    # Edit /d/b.md (new sha/content) + add /d/c.md -> ONLY changed/new docs re-encoded!
    docs_v2 = {
        "/d/a.md": docs_v1["/d/a.md"],
        "/d/b.md": (hybrid_vec.doc_signature("sha2-new", "gamma notes"), "gamma notes"),
        "/d/c.md": (hybrid_vec.doc_signature("sha3", "beta updated"), "beta updated"),
    }
    res3, tr3 = hybrid_vec.search_vector_docs("gamma query", docs_v2, cache_path=cache_path, encoder=enc)
    assert tr3["used"] is True and tr3["cache_hits"] == 1 and tr3["cache_misses"] == 2
    assert res3[0] == "/d/b.md"

    # Model change auto-invalidates entire cache cleanly (zero stale vectors)
    res4, tr4 = hybrid_vec.search_vector_docs(
        "beta query", docs_v2, cache_path=cache_path, model_id="other/model-v2", encoder=enc
    )
    assert tr4["used"] is True and tr4["cache_hits"] == 0 and tr4["cache_misses"] == 3
    assert res4[0] == "/d/c.md"

    # Prune removes deleted paths
    docs_v3 = {"/d/a.md": docs_v2["/d/a.md"]}
    _, tr5 = hybrid_vec.search_vector_docs(
        "alpha query", docs_v3, cache_path=cache_path, model_id="other/model-v2", encoder=enc, prune_cache=True
    )
    assert tr5["used"] is True and tr5["cache_hits"] == 1 and tr5["cache_misses"] == 0
    vc = hybrid_vec.VectorCache(cache_path, model_id="other/model-v2")
    assert set(vc.lookup(["/d/a.md", "/d/b.md", "/d/c.md"]).keys()) == {"/d/a.md"}
    vc.close()


def test_fail_open_when_disabled_or_model2vec_missing_or_encoder_crashes(tmp_path, monkeypatch):
    f1 = tmp_path / "alpha.md"
    f2 = tmp_path / "beta.md"
    f1.write_text("# Alpha\nalpha signal details.\n")
    f2.write_text("# Beta\nbeta unrelated note.\n")
    monkeypatch.setattr(ask, "load_cache_files", lambda ptr: _cache([f1, f2]))

    # 1. Explicit env disable -> zero crash, lexical-only result
    monkeypatch.setenv("SUPERJEV_HYBRID_VEC", "0")
    calls = []

    def _noop_enc(texts):
        calls.append(list(texts))
        return []

    res_off = ask.word_search("alpha signal", ["p1"], vec_encoder=_noop_enc)
    assert res_off and res_off[0][1] == str(f1)
    assert calls == []  # encoder never invoked when disabled
    assert ask._STAGE["hybrid_vec"]["used"] is False

    # 2. model2vec unavailable (default env without custom encoder) -> clean fail-open
    monkeypatch.delenv("SUPERJEV_HYBRID_VEC", raising=False)
    monkeypatch.setattr(hybrid_vec, "_DEPS_AVAILABLE", False)
    res_nodep = ask.word_search("alpha signal", ["p1"])
    assert res_nodep and res_nodep[0][1] == str(f1)
    assert ask._STAGE["hybrid_vec"]["used"] is False

    # 3. Encoder raises at runtime -> clean fail-open to widened_lexical_full
    def boom(_texts):
        raise RuntimeError("simulated model load failure")

    res_err = ask.word_search("alpha signal", ["p1"], vec_encoder=boom)
    assert res_err and res_err[0][1] == str(f1)
    assert ask._STAGE["hybrid_vec"]["used"] is False
    if np is not None:
        assert "RuntimeError" in ask._STAGE["hybrid_vec"]["reason"]
    else:
        assert ask._STAGE["hybrid_vec"]["reason"]


@NEEDS_NP
def test_hybrid_rrf_rescues_semantic_file_and_respects_code_only_gate_and_secrets(tmp_path, monkeypatch):
    # File 1: exact lexical decoy; File 2: semantic rescue via vector branch; File 3: held secret (never ranked)
    decoy = tmp_path / "heartbeat-log.md"
    gold = tmp_path / "put-desk-false-alarm.md"
    secret = tmp_path / "vault-secret.md"
    decoy.write_text("# Heartbeat\nMorning heartbeat feed warning check.\n")
    gold.write_text("# Premarket blind alarm\nBogus pre-open watcher alert before exchange opens.\n")
    secret.write_text("# Secret\nMorning heartbeat " + "api_" + "key = " + "sk-" + "live-" + "9fQ2xZ" + "7pL0aBcD3eF4\n")
    monkeypatch.setattr(ask, "load_cache_files", lambda ptr: _cache([decoy, gold, secret]))
    monkeypatch.delenv("SUPERJEV_HYBRID_VEC", raising=False)

    # Custom encoder maps "bogus"/"premarket"/"alarm"/"before" to axis 0 so `gold` ranks #1 in vector space
    def semantic_enc(texts: list[str]):
        out = np.zeros((len(texts), 3), dtype=np.float32)
        for i, t in enumerate(texts):
            low = t.lower()
            if any(w in low for w in ("bogus", "alarm", "premarket", "opened")):
                out[i, 0] = 1.0
            if "heartbeat" in low:
                out[i, 1] = 0.6
            out[i, 2] = 0.05
        return out

    held = []
    res = ask.word_search(
        "why was the morning heartbeat throwing bogus warnings before market opened",
        ["p1"],
        limit=5,
        held=held,
        vec_cache_path=tmp_path / hybrid_vec.CACHE_FILENAME,
        vec_encoder=semantic_enc,
    )
    paths = [p for _, p, _ in res]
    assert str(secret) in held
    assert str(secret) not in paths
    assert str(gold) in paths and str(decoy) in paths
    assert ask._STAGE["hybrid_vec"]["used"] is True
    assert ask._STAGE["hybrid_vec"]["docs"] == 2  # secret excluded from vector index too

    # Verify code_only_gate + ask.lookup exit contract remain intact in harness-only mode
    monkeypatch.setenv("SUPERJEV_HARNESS_ONLY", "1")
    monkeypatch.setenv("SUPERJEV_HYBRID_VEC", "0")
    monkeypatch.setattr(ask, "memory", lambda r: {"status": "miss"} if r["action"] == "cached"
                        else {"pointers": ["p1"]} if r["action"] == "panel"
                        else {"status": "no-candidates"})
    monkeypatch.setattr(ask, "judge_listwise", lambda q, pool: (None, None))
    sdir = tmp_path / "state"
    sdir.mkdir()
    ask._RESULT.clear()
    # Unrelated question -> not-found, exit 1
    rc = ask.lookup("zebra quantum telescope orbit calibration", "me", sdir)
    assert rc == 1 and ask._RESULT["outcome"] == "not-found"


def test_fts_wide_variants_matches_full_vocab_scan(tmp_path, monkeypatch):
    # Verify FileIndex.fts_wide_variants matches lexical_wide.wide_term_variants on a real SQLite FTS index.
    idx = file_index.FileIndex("me", tmp_path / "index.sqlite")
    docs = {
        str(tmp_path / "a.md"): ("kidney renal filtration policies running stopped", "kidney"),
        str(tmp_path / "b.md"): ("frozen stuck unresponsive policy run stop taxes tax", "stuck"),
    }
    for path, (body, toc) in docs.items():
        idx.fts_put(path, "p1", "", "sha1", "", body, toc, 1, 10, json.dumps({"sha": "sha1", "heading": "", "whole": {}, "passages": [[{}, 10, []]], "secret": False}), None)
    idx.fts_finish(ask.FTS_VERSION)
    vocab = idx.fts_vocab()
    terms = ["kidney", "policies", "running", "stuck", "taxes"]
    got_v, got_sv = idx.fts_wide_variants(terms, lexical_wide.GENERAL_SYNONYMS, lexical_wide.stem_word, ask.singular_of)
    want_v, want_sv = lexical_wide.wide_term_variants(terms, vocab)
    assert got_v == want_v
    assert got_sv == want_sv
    idx.close()


@NEEDS_NP
def test_vector_branch_on_keeps_not_found_on_nonsense_and_drops_unrelated_notes(tmp_path, monkeypatch):
    """Regression for Opus review Finding #1: turning on the vector branch must NEVER turn
    a nonsense question into matches or leak unrelated notes alongside a single real hit."""
    notes = [
        tmp_path / "n0.md",
        tmp_path / "n1.md",
        tmp_path / "n2.md",
        tmp_path / "n3.md",
        tmp_path / "n4.md",
    ]
    notes[0].write_text("# Kidney labs\nKidney filtration rate checked in June.\n")
    notes[1].write_text("# Groceries\nMilk eggs bread apples bananas.\n")
    notes[2].write_text("# Garden\nTomatoes planted in May watering schedule.\n")
    notes[3].write_text("# Car\nOil change brake pads tire rotation.\n")
    notes[4].write_text("# Music\nGuitar strings tuning practice.\n")
    monkeypatch.setattr(ask, "load_cache_files", lambda ptr: _cache(notes))
    monkeypatch.delenv("SUPERJEV_HYBRID_VEC", raising=False)

    # Encoder with orthogonal axes per topic and zero vector for unknown/nonsense words.
    axes = ["kidney", "filtration", "groceries", "tomatoes", "oil", "guitar"]

    def ortho_enc(texts: list[str]):
        mat = np.zeros((len(texts), len(axes)), dtype=np.float32)
        for i, txt in enumerate(texts):
            low = txt.lower()
            for j, tok in enumerate(axes):
                if tok in low:
                    mat[i, j] = 1.0
        return mat

    # 1. Nonsense query WITH vector branch ON -> returns [] (never all 5 notes!)
    res_nonsense = ask.word_search(
        "zebra quantum telescope orbit calibration", ["p1"], limit=5, vec_encoder=ortho_enc
    )
    assert res_nonsense == []
    assert ask._STAGE["hybrid_vec"]["used"] is True
    assert ask._STAGE["hybrid_vec"]["top_k"] == 0

    # 2. Specific query WITH vector branch ON -> returns ONLY n0.md (never 4 unrelated notes!)
    res_real = ask.word_search("kidney filtration rate", ["p1"], limit=5, vec_encoder=ortho_enc)
    assert [p for _, p, _ in res_real] == [str(notes[0])]

    # 3. End-to-end ask.lookup in harness-only mode WITH vector branch ON -> OUTCOME: not-found, exit 1!
    monkeypatch.setenv("SUPERJEV_HARNESS_ONLY", "1")
    monkeypatch.setattr(ask, "memory", lambda r: {"status": "miss"} if r["action"] == "cached"
                        else {"pointers": ["p1"]} if r["action"] == "panel"
                        else {"status": "no-candidates"})
    monkeypatch.setattr(ask, "judge_listwise", lambda q, pool: (None, None))
    orig_ws = ask.word_search
    monkeypatch.setattr(ask, "word_search", lambda *a, **k: orig_ws(*a, vec_encoder=ortho_enc, **k))
    sdir = tmp_path / "state"
    sdir.mkdir()
    ask._RESULT.clear()
    rc = ask.lookup("zebra quantum telescope orbit calibration", "me", sdir)
    assert rc == 1 and ask._RESULT["outcome"] == "not-found" and not ask._RESULT["files"]


def test_offline_only_model_loader_never_hits_network_and_fails_open(tmp_path, monkeypatch):
    """Regression for Opus review Finding #3: an uncached model id fails open immediately
    without attempting any network download."""
    import types
    fake_hf = types.SimpleNamespace(try_to_load_from_cache=lambda model_id, filename: None)
    called_from_pretrained = []

    class FakeStaticModel:
        @staticmethod
        def from_pretrained(path):
            called_from_pretrained.append(path)
            raise AssertionError("from_pretrained must not be called for uncached models")

    monkeypatch.setitem(sys.modules, "huggingface_hub", fake_hf)
    monkeypatch.setitem(sys.modules, "model2vec", types.SimpleNamespace(StaticModel=FakeStaticModel))
    with pytest.raises(FileNotFoundError, match="offline-only"):
        hybrid_vec._resolve_local_model_dir("minishlab/not-cached-anywhere")

    # End-to-end search_vector_docs fails open cleanly when model is not cached locally
    monkeypatch.setattr(hybrid_vec, "_DEPS_AVAILABLE", True)
    docs = {"/d/a.md": ("sig1", "alpha note")}
    paths, tr = hybrid_vec.search_vector_docs("alpha", docs, model_id="minishlab/not-cached-anywhere")
    if np is not None:
        assert paths == [] and tr["used"] is False and "FileNotFoundError" in tr["reason"]
    else:
        assert paths == [] and tr["used"] is False and tr["reason"]
    assert called_from_pretrained == []


@pytest.mark.real_toc
def test_zoom_folder_scoring_handles_hybrid_rrf_scores_cleanly(tmp_path, monkeypatch):
    """Regression for Opus review Finding #1 (zoom.py:317): RRF scores (~0.01-0.02) normalize
    cleanly inside zoom.run and rank the matching folder first without breaking hit_paths."""
    import zoom
    folders = ["kidney", "garden"] + [f"topic{i:02d}" for i in range(zoom.KEEP_FOLDERS + 1)]
    files = {}
    corpus = {}
    for name in folders:
        d = tmp_path / name
        d.mkdir()
        for j in range(zoom.FOLDER_MIN_FILES):
            p = d / f"note{j}.md"
            p.write_text(f"# {name} {j}\nNotes about {name} entry {j}.\n")
            corpus[str(p)] = ("p1", {"pass": True, "sha256": hashlib.sha256(p.read_bytes()).hexdigest()})
            if j == 0:
                files[name] = p

    read_text = lambda p: Path(p).read_text()  # noqa: E731
    store = zoom.MemoryStore(corpus, read_text)
    # Stubbed judge gives equal score 0.5 to every folder so zoom.py:317's normalized word score decides #1!
    monkeypatch.setattr(zoom.toc_search, "score_items", lambda q, pages, *a, **k: {k_: 0.5 for k_ in pages})
    hooks = {"read": read_text, "has_secret": lambda _t: False, "query_terms": ask.query_terms, "term_hits": ask.term_hits}
    fa, fb = files["kidney"], files["garden"]
    hits = [(0.02439, str(fa), "p1")]
    word = {str(fa): 0.02439, str(fb): 0.005}
    tfiles, _tparts, ttrace = zoom.run("kidney filtration rate", store, hits, hooks, word=word)
    assert str(fa) in tfiles
    top_folders = ttrace["folders"]["top"]
    # Normalized word score: kidney gets 1.0, garden gets ~0.205, others 0.0 -> kidney ranks #1!
    assert top_folders[0][0].endswith("kidney")
    assert top_folders[0][3] == 1.0
    assert top_folders[1][0].endswith("garden") and 0.15 < top_folders[1][3] < 0.25


@NEEDS_NP
def test_vector_search_excludes_stale_untrusted_pointers_and_unreviewed_files(tmp_path, monkeypatch):
    """Regression for Opus review Round 2 Finding #1: vector index search must ONLY query
    trusted pointers (`ix_ptrs`) and must join `files` so stale/removed rows in `fts_map`
    from untrusted sets can never leak into results."""
    idx = file_index.FileIndex("me", tmp_path / "index.sqlite")
    p1_file = tmp_path / "p1" / "kidney.md"
    p2_stale = tmp_path / "p2" / "old-renal.md"
    p1_unreviewed = tmp_path / "p1" / "orphan-renal.md"
    for p in (p1_file, p2_stale, p1_unreviewed):
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(f"# {p.stem}\nKidney renal filtration details.\n")

    def put_row(path: Path, ptr: str, in_files_table: bool):
        sha = hashlib.sha256(path.read_bytes()).hexdigest()
        item = {"sha": sha, "heading": path.stem, "whole": {"kidney": 2, "renal": 2, "filtration": 2},
                "passages": [[{"kidney": 2, "renal": 2, "filtration": 2}, 6, []]], "secret": False}
        if in_files_table:
            st = path.stat()
            idx.db.execute("INSERT INTO files VALUES(?,?,?,?,?,1,?)",
                           (str(path), ptr, st.st_size, st.st_mtime_ns, sha, sha))
        idx.fts_put(str(path), ptr, "", sha, "", "kidney renal filtration", path.stem, 1, 6, json.dumps(item), None)

    put_row(p1_file, "p1", in_files_table=True)
    put_row(p2_stale, "p2", in_files_table=True)        # stale/untrusted pointer p2 (NOT in ix_ptrs)
    put_row(p1_unreviewed, "p1", in_files_table=False)  # orphaned fts_map row missing from `files`
    idx.fts_finish(ask.FTS_VERSION)

    enc, _ = _bow_encoder(["kidney", "renal", "filtration", "other"])
    # Trusted pointer list is ONLY ["p1"], even though search_pointers includes ["p1", "p2"].
    vec_paths, ptr_map, tr = hybrid_vec.search_index_sqlite(
        "kidney renal filtration", idx.db, ["p1"], [], encoder=enc
    )
    assert tr["used"] is True
    assert vec_paths == [str(p1_file)]
    assert str(p2_stale) not in vec_paths and str(p1_unreviewed) not in vec_paths
    assert set(ptr_map.keys()) == {str(p1_file)}

    # Also verify through ask.word_search with vec_pointers=["p1"] while pointers=["p1", "p2"]
    monkeypatch.delenv("SUPERJEV_HYBRID_VEC", raising=False)
    p1_sha = hashlib.sha256(p1_file.read_bytes()).hexdigest()
    cands = [("p1", str(p1_file), {"pass": True, "sha256": p1_sha})]
    items = {str(p1_file): {"sha": p1_sha, "heading": "kidney", "whole": {"kidney": 2, "renal": 2, "filtration": 2},
                            "passages": [[{"kidney": 2, "renal": 2, "filtration": 2}, 6, []]], "secret": False}}
    fts = {"n": 1, "passages": 1, "size": 6, "df": {"kidney": 1, "renal": 1, "filtration": 1},
           "variants": {"kidney": {"kidney"}, "renal": {"renal"}, "filtration": {"filtration"}},
           "syn_variants": {"kidney": set(), "renal": set(), "filtration": set()},
           "terms": ["kidney", "renal", "filtration"], "local": set()}
    res = ask.word_search(
        "kidney renal filtration", ["p1", "p2"], limit=5,
        candidates=cands, items=items, fts=fts,
        vec_db=idx.db, vec_pointers=["p1"], vec_encoder=enc,
    )
    assert [p for _, p, _ in res] == [str(p1_file)]
    idx.close()


def test_distinguishing_qualifiers_not_dropped_as_stopwords(tmp_path, monkeypatch):
    """Regression for Opus review Round 3 Finding #1: qualifiers like old/new/work/first/last
    must stay searchable so they tell notes apart instead of ranking the wrong file first."""
    notes = {
        "old-phone.md": "# Old phone\nMy old phone number was 555-0101.\n",
        "new-phone.md": "# New phone\nMy new phone number is 555-0199.\n",
        "work-address.md": "# Work address\nMy work address is 100 Pine Street.\n",
        "home-address.md": "# Home address\nMy home address is 42 Maple Avenue.\n",
        "first-car.md": "# First car\nMy first car was a blue sedan.\n",
        "last-car.md": "# Last car\nMy last car was a silver wagon.\n",
        "other-a.md": "# Groceries\nMilk eggs bread.\n",
        "other-b.md": "# Garden\nTomatoes and basil.\n",
    }
    paths = {}
    for name, text in notes.items():
        p = tmp_path / name
        p.write_text(text)
        paths[name] = p
    monkeypatch.setattr(ask, "load_cache_files", lambda ptr: _cache(list(paths.values())))
    monkeypatch.setenv("SUPERJEV_HYBRID_VEC", "0")

    for qualifier in (
        "old", "new", "first", "second", "third", "last", "next", "work", "today", "back",
        "left", "right", "up", "down", "in", "out", "on", "off", "before", "after",
        "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten",
        "no", "not", "never", "without", "top", "bottom", "front", "high", "low",
        "all", "both", "each", "only", "same", "other",
        "real", "best", "good", "better", "big", "small",
    ):
        assert qualifier not in lexical_wide.BASE_STOPWORDS
        assert qualifier not in lexical_wide.CONVERSATIONAL_STOPWORDS

    left_knee = tmp_path / "left-knee.md"
    left_knee.write_text("# Left knee MRI\nLeft knee MRI result: intact meniscus, no tear.\n")
    right_knee = tmp_path / "right-knee.md"
    right_knee.write_text("# Right knee MRI\nRight knee MRI result: mild sprain.\n")
    paths["left-knee.md"] = left_knee
    paths["right-knee.md"] = right_knee
    monkeypatch.setattr(ask, "load_cache_files", lambda ptr: _cache(list(paths.values())))

    for q, want_name, unwanted_name in [
        ("what was my old phone number", "old-phone.md", "new-phone.md"),
        ("what is my work address", "work-address.md", "home-address.md"),
        ("what was my first car", "first-car.md", "last-car.md"),
        ("what was my last car", "last-car.md", "first-car.md"),
        ("what was my left knee result", "left-knee.md", "right-knee.md"),
    ]:
        got = [Path(p).name for _, p, _ in ask.word_search(q, ["p1"])]
        assert got and got[0] == want_name, (q, got)
        assert unwanted_name not in got, (q, got)


@NEEDS_NP
def test_hybrid_pre_rrf_lexical_floor_drops_weak_single_term_noise_while_keeping_semantic_rescue(tmp_path, monkeypatch):
    """A weak lexical tail match (< 25% of top lexical score) with cosine=0 must NOT borrow
    lexical rank 2 in RRF and leak past HYBRID_REL_FLOOR; true semantic rescues still enter via vec_paths."""
    kidney = tmp_path / "kidney.md"
    kidney.write_text("# Kidney labs\nEstimated kidney filtration rate eGFR 92 mL/min.\n")
    mortgage = tmp_path / "mortgage.md"
    mortgage.write_text("# Home loan\nFixed 30-year mortgage interest rate is 6.25 percent.\n")
    renal_panel = tmp_path / "renal_panel.md"
    renal_panel.write_text("# Nephrology checkup\nCreatinine clearance 1.0 mg/dL, normal urine albumin.\n")
    filler_a = tmp_path / "groceries.md"
    filler_a.write_text("# Groceries\nApples bananas oats.\n")
    filler_b = tmp_path / "garden.md"
    filler_b.write_text("# Garden\nWater tomatoes every morning.\n")

    docs = [kidney, mortgage, renal_panel, filler_a, filler_b]
    monkeypatch.setattr(ask, "load_cache_files", lambda ptr: _cache(docs))
    monkeypatch.delenv("SUPERJEV_HYBRID_VEC", raising=False)

    # First prove mortgage.md IS a weak lexical-only match (dropped by FALLBACK_REL_FLOOR=0.55)
    # when vector search is off, and check its relative score ratio is far below HYBRID_LEX_REL_FLOOR (0.25).
    monkeypatch.setenv("SUPERJEV_HYBRID_VEC", "0")
    lex_only = ask.word_search("what is my kidney filtration rate", ["p1"])
    assert [Path(p).name for _, p, _ in lex_only] == ["kidney.md"]
    all_lex = {Path(p).name: sc for sc, p, _ in ask._STAGE["word"]["all"]}
    assert "mortgage.md" in all_lex
    assert all_lex["mortgage.md"] < all_lex["kidney.md"] * hybrid_vec.HYBRID_LEX_REL_FLOOR

    # Now enable hybrid with an encoder where:
    # - kidney.md has high cosine (~0.95) with query
    # - renal_panel.md has high cosine (~0.85) with query (true semantic rescue, zero lexical match)
    # - mortgage.md has cosine 0.0 (orthogonal, incidental "rate" match only)
    monkeypatch.delenv("SUPERJEV_HYBRID_VEC", raising=False)

    def _enc(texts):
        rows = []
        for t in texts:
            tl = t.lower()
            if "kidney" in tl or "filtration" in tl:
                rows.append([1.0, 0.0, 0.0, 0.0])
            elif "nephrology" in tl or "creatinine" in tl:
                rows.append([0.85, 0.5268, 0.0, 0.0])
            elif "mortgage" in tl:
                rows.append([0.0, 0.0, 1.0, 0.0])
            else:
                rows.append([0.0, 0.0, 0.0, 1.0])
        return np.array(rows, dtype=np.float32)

    # Case A: without renal_panel (only kidney + mortgage + fillers): mortgage MUST NOT leak!
    monkeypatch.setattr(ask, "load_cache_files", lambda ptr: _cache([kidney, mortgage, filler_a, filler_b]))
    got_a = ask.word_search(
        "what is my kidney filtration rate", ["p1"],
        vec_cache_path=tmp_path / "vec_a.sqlite",
        vec_encoder=_enc,
    )
    assert [Path(p).name for _, p, _ in got_a] == ["kidney.md"]

    # Case B: with renal_panel present: kidney ranks #1, renal_panel IS rescued semantically, mortgage stays excluded!
    monkeypatch.setattr(ask, "load_cache_files", lambda ptr: _cache(docs))
    got_b = ask.word_search(
        "what is my kidney filtration rate", ["p1"],
        vec_cache_path=tmp_path / "vec_b.sqlite",
        vec_encoder=_enc,
    )
    names_b = [Path(p).name for _, p, _ in got_b]
    assert names_b[0] == "kidney.md"
    assert "renal_panel.md" in names_b
    assert "mortgage.md" not in names_b


@NEEDS_NP
def test_hybrid_25_to_55_band_blocks_cosine_zero_and_keeps_vector_corroborated(tmp_path, monkeypatch):
    """A document in the 25%-55% lexical band with cosine=0 must NOT leak past FALLBACK_REL_FLOOR (0.55)
    when hybrid is on; a document in the same 25%-55% band that IS corroborated by the vector model
    (cosine >= VEC_MIN_COSINE) DOES stay in hybrid results."""
    wifi = tmp_path / "wifi.md"
    wifi.write_text("# Third floor setup\nThe home office sits on the third floor beside the router.\n")
    # Note: `layout.md` (no "floor" filename subword) and `address.md` BOTH sit strictly in the
    # 25%-55% lexical band under plateaued soft_coverage_factor (>= 0.50 -> 1.0), whereas a file
    # named `floorplan.md` matching "home", "office", and the filename subword "floor" legitimately
    # clears the 0.55 lexical-only cut on its own.
    address = tmp_path / "address.md"
    address.write_text("# Mailing address\nOur home office mailing address is 42 Oak Lane.\n")
    layout = tmp_path / "layout.md"
    layout.write_text("# House layout\nThe home office room upstairs has two windows.\n")
    filler_a = tmp_path / "groceries.md"
    filler_a.write_text("# Groceries\nApples bananas oats.\n")
    filler_b = tmp_path / "garden.md"
    filler_b.write_text("# Garden\nWater tomatoes every morning.\n")
    filler_c = tmp_path / "taxes.md"
    filler_c.write_text("# Taxes\nQuarterly estimated filing notes.\n")

    docs = [wifi, address, layout, filler_a, filler_b, filler_c]
    monkeypatch.setattr(ask, "load_cache_files", lambda ptr: _cache(docs))

    # Prove address.md and layout.md BOTH sit strictly in the 25%-55% lexical band (dropped by lexical-only 0.55).
    monkeypatch.setenv("SUPERJEV_HYBRID_VEC", "0")
    lex_only = ask.word_search("what floor is my home office on", ["p1"])
    assert [Path(p).name for _, p, _ in lex_only] == ["wifi.md"]
    all_lex = {Path(p).name: sc for sc, p, _ in ask._STAGE["word"]["all"]}
    top_sc = all_lex["wifi.md"]
    assert top_sc * hybrid_vec.HYBRID_LEX_REL_FLOOR <= all_lex["address.md"] < top_sc * ask.FALLBACK_REL_FLOOR
    assert top_sc * hybrid_vec.HYBRID_LEX_REL_FLOOR <= all_lex["layout.md"] < top_sc * ask.FALLBACK_REL_FLOOR

    # Enable hybrid: wifi=1.0, layout=0.80 (corroborated!), address=0.0 (uncorroborated!)
    monkeypatch.delenv("SUPERJEV_HYBRID_VEC", raising=False)

    def _enc(texts):
        rows = []
        for t in texts:
            tl = t.lower()
            if "router" in tl or "what floor is my home office" in tl:
                rows.append([1.0, 0.0, 0.0, 0.0])
            elif "house layout" in tl or "study room" in tl:
                rows.append([0.80, 0.60, 0.0, 0.0])
            elif "mailing address" in tl or "oak lane" in tl:
                rows.append([0.0, 0.0, 1.0, 0.0])
            else:
                rows.append([0.0, 0.0, 0.0, 1.0])
        return np.array(rows, dtype=np.float32)

    got = ask.word_search(
        "what floor is my home office on", ["p1"],
        vec_cache_path=tmp_path / "vec_band.sqlite",
        vec_encoder=_enc,
    )
    names = [Path(p).name for _, p, _ in got]
    assert names[0] == "wifi.md"
    assert "layout.md" in names
    assert "address.md" not in names


@NEEDS_NP
def test_vector_index_drops_deleted_secret_edited_and_stale_modified_files(tmp_path, monkeypatch):
    """Regression for Opus review Round 6 Findings #1 & #2:
    Index-sourced vector hits must be verified on disk before RRF fusion:
      1) Deleted files are dropped (never returned as hits).
      2) Files edited to contain a secret are dropped AND appended to `held`.
      3) Non-secret edited files are dropped (never ranked on stale indexed text) AND marked in `word_changed`."""
    idx = file_index.FileIndex("me", tmp_path / "index.sqlite")
    kidney = tmp_path / "p1" / "kidney.md"
    nephro = tmp_path / "p1" / "nephro.md"
    kidney.parent.mkdir(parents=True, exist_ok=True)
    kidney.write_text("# Kidney labs\nEstimated kidney filtration rate eGFR 92.\n")
    nephro.write_text("# Nephrology notes\nCreatinine clearance panel looks normal.\n")

    def index_file(path: Path, body_words: dict, body_str: str):
        sha = hashlib.sha256(path.read_bytes()).hexdigest()
        st = path.stat()
        item = {"sha": sha, "heading": path.stem, "whole": body_words,
                "passages": [[body_words, sum(body_words.values()), []]], "secret": False}
        idx.db.execute("INSERT OR REPLACE INTO files VALUES(?,?,?,?,?,1,?)",
                       (str(path), "p1", st.st_size, st.st_mtime_ns, sha, sha))
        idx.fts_put(str(path), "p1", "", sha, "", body_str, path.stem, 1, sum(body_words.values()), json.dumps(item), None)
        return sha, item

    k_sha, k_item = index_file(kidney, {"kidney": 2, "filtration": 2, "rate": 2}, "kidney filtration rate")
    index_file(nephro, {"nephrology": 2, "creatinine": 2, "clearance": 2}, "nephrology creatinine clearance")
    idx.fts_finish(ask.FTS_VERSION)

    # Encoder gives BOTH kidney and nephro strong similarity with the query so nephro is a vector-only hit.
    def _enc(texts):
        rows = []
        for t in texts:
            tl = t.lower()
            if "kidney" in tl or "filtration" in tl:
                rows.append([1.0, 0.0, 0.0])
            elif "nephro" in tl or "creatinine" in tl:
                rows.append([0.9, 0.4359, 0.0])
            else:
                rows.append([0.0, 0.0, 1.0])
        return np.array(rows, dtype=np.float32)

    monkeypatch.delenv("SUPERJEV_HYBRID_VEC", raising=False)
    cands = [("p1", str(kidney), {"pass": True, "sha256": k_sha})]
    items = {str(kidney): k_item}
    fts = {
        "n": 2, "passages": 2, "size": 12,
        "df": {"kidney": 1, "filtration": 1, "rate": 1},
        "variants": {"kidney": {"kidney"}, "filtration": {"filtration"}, "rate": {"rate"}},
        "syn_variants": {"kidney": set(), "filtration": set(), "rate": set()},
        "terms": ["kidney", "filtration", "rate"],
        "local": set(),
    }

    # Baseline: both files exist and match indexed sha -> nephro IS semantically rescued.
    base_res = ask.word_search(
        "kidney filtration rate", ["p1"], limit=5,
        candidates=cands, items=items, fts=fts,
        vec_db=idx.db, vec_pointers=["p1"],
        vec_cache_path=tmp_path / "vec_guard.sqlite", vec_encoder=_enc,
    )
    assert [Path(p).name for _, p, _ in base_res] == ["kidney.md", "nephro.md"]

    # Case 1: Delete nephro.md on disk -> MUST be dropped.
    nephro.unlink()
    held_del = []
    del_res = ask.word_search(
        "kidney filtration rate", ["p1"], limit=5,
        candidates=cands, items=items, fts=fts, held=held_del,
        vec_db=idx.db, vec_pointers=["p1"],
        vec_cache_path=tmp_path / "vec_guard.sqlite", vec_encoder=_enc,
    )
    assert [Path(p).name for _, p, _ in del_res] == ["kidney.md"]
    assert held_del == []

    # Case 2: Rewrite nephro.md with a secret -> MUST be dropped AND appended to `held`.
    fake_tok = "api_" + "key = " + "sk-" + "live-" + "sec123" + "4567890abcdef"
    nephro.write_text(f"# Nephrology notes\n{fake_tok}\n")
    held_sec = []
    sec_res = ask.word_search(
        "kidney filtration rate", ["p1"], limit=5,
        candidates=cands, items=items, fts=fts, held=held_sec,
        vec_db=idx.db, vec_pointers=["p1"],
        vec_cache_path=tmp_path / "vec_guard.sqlite", vec_encoder=_enc,
    )
    assert [Path(p).name for _, p, _ in sec_res] == ["kidney.md"]
    assert str(nephro) in held_sec

    # Case 3: Rewrite nephro.md with benign modified content -> MUST be dropped (stale index text)
    # AND recorded in _STAGE["word_changed"] without being marked held.
    nephro.write_text("# Groceries\nMilk eggs bread.\n")
    held_edit = []
    edit_res = ask.word_search(
        "kidney filtration rate", ["p1"], limit=5,
        candidates=cands, items=items, fts=fts, held=held_edit,
        vec_db=idx.db, vec_pointers=["p1"],
        vec_cache_path=tmp_path / "vec_guard.sqlite", vec_encoder=_enc,
    )
    assert [Path(p).name for _, p, _ in edit_res] == ["kidney.md"]
    assert held_edit == []
    assert str(nephro) in ask._STAGE["word_changed"]
    idx.close()


@NEEDS_NP
def test_harness_only_code_only_gate_blocks_zero_word_vector_only_hit(tmp_path, monkeypatch, capsys):
    """Regression for Opus review Round 7 Finding #1 & #2:
    In harness-only (no-judge) mode, when lexical search finds zero files (pcover == {}) and
    hybrid vector search returns a vector-only hit, code_only_gate MUST still fire and return
    not-found (exit 1) rather than falsely claiming '(word match, no judge check)'."""
    kidney = tmp_path / "kidney.md"
    kidney.write_text("# Kidney labs\nEstimated eGFR 92 mL/min.\n")
    garden = tmp_path / "garden.md"
    garden.write_text("# Garden\nWater tomatoes every morning.\n")
    groceries = tmp_path / "groceries.md"
    groceries.write_text("# Groceries\nApples bananas oats.\n")
    files = [kidney, garden, groceries]

    monkeypatch.setenv("SUPERJEV_HARNESS_ONLY", "1")
    monkeypatch.delenv("SUPERJEV_HYBRID_VEC", raising=False)
    monkeypatch.setenv("SUPERJEV_INDEX", "0")
    monkeypatch.setattr(ask, "load_cache_files", lambda ptr: _cache(files))
    monkeypatch.setattr(
        ask, "memory",
        lambda r: {"status": "miss"} if r["action"] == "cached" else
                  {"pointers": ["p1"]} if r["action"] == "panel" else
                  {"status": "no-candidates"},
    )
    monkeypatch.setattr(ask, "judge_listwise", lambda q, pool: (None, None))
    monkeypatch.setattr(hybrid_vec, "is_enabled", lambda *a, **k: True)

    def _stub_enc(texts):
        rows = []
        for t in texts:
            tl = t.lower()
            if "nephron" in tl or "kidney" in tl or "egfr" in tl:
                rows.append([1.0, 0.0])
            else:
                rows.append([0.0, 1.0])
        return np.array(rows, dtype=np.float32)

    monkeypatch.setattr(hybrid_vec, "_load_model_encoder", lambda model_id=None: _stub_enc)

    sdir = tmp_path / "state"
    sdir.mkdir(exist_ok=True)
    ask._RESULT.clear()
    rc = ask.lookup("how are my nephrons doing", "me", sdir)
    assert rc == 1
    assert ask._RESULT["outcome"] == "not-found"
    assert not ask._RESULT["files"]
    assert ask._STAGE["hybrid_vec"]["used"] is True
    assert ask._STAGE["word"]["passed_coverage"] == 0
    assert ask._STAGE["word"]["pcover"] == {}
    assert str(kidney) in (ask._STAGE.get("code_only_gate") or [])

    # Also confirm trace_show prints the live FALLBACK_MIN_COVERAGE percentage (15%), not stale 50%.
    capsys.readouterr()
    assert ask.trace_show(sdir, "last") == 0
    trace_out = capsys.readouterr().out
    assert "covering>=15%=" in trace_out
    assert "covering>=50%=" not in trace_out


@NEEDS_NP
def test_rrf_tiebreak_and_no_judge_promotion_preserve_word_match_and_semantic_rescues(tmp_path, monkeypatch):
    """Regression for Opus review Round 8:
      1) Equal RRF scores break ties by lexical rank first (kidney-labs.md beats alphabetically-earlier a-nephro.md).
      2) Even when a vector-only hit strictly outranks a word-corroborated file in RRF (vector #1 vs lexical #2),
         no-judge mode promotes the corroborated word match to #1 while keeping the semantic rescue right behind it
         (never wiping out the real match).
      3) Pure zero-word-overlap vector-only results (no corroborated file anywhere in top) still trigger code_only_gate."""
    # Direct rrf_fuse tie-break check: lexical #1 vs alphabetically earlier vector #1
    fused_tie = hybrid_vec.rrf_fuse(["/notes/kidney-labs.md"], ["/notes/a-nephro.md"])
    assert [p for _, p in fused_tie] == ["/notes/kidney-labs.md", "/notes/a-nephro.md"]
    assert fused_tie[0][0] == fused_tie[1][0]

    # End-to-end harness-only (no-judge) checks:
    kidney = tmp_path / "kidney-labs.md"
    kidney.write_text("# Kidney labs\nEstimated kidney filtration rate eGFR 92 mL/min.\n")
    a_nephro = tmp_path / "a-nephro.md"
    a_nephro.write_text("# Nephrology checkup\nCreatinine clearance panel looks normal.\n")
    filler1 = tmp_path / "groceries.md"
    filler1.write_text("# Groceries\nApples bananas oats.\n")
    filler2 = tmp_path / "garden.md"
    filler2.write_text("# Garden\nWater tomatoes every morning.\n")
    filler3 = tmp_path / "taxes.md"
    filler3.write_text("# Taxes\nQuarterly estimated filing.\n")
    filler4 = tmp_path / "travel.md"
    filler4.write_text("# Travel\nFlight confirmation itinerary.\n")
    files = [kidney, a_nephro, filler1, filler2, filler3, filler4]

    monkeypatch.setenv("SUPERJEV_HARNESS_ONLY", "1")
    monkeypatch.delenv("SUPERJEV_HYBRID_VEC", raising=False)
    monkeypatch.setenv("SUPERJEV_INDEX", "0")
    monkeypatch.setattr(ask, "load_cache_files", lambda ptr: _cache(files))
    monkeypatch.setattr(
        ask, "memory",
        lambda r: {"status": "miss"} if r["action"] == "cached" else
                  {"pointers": ["p1"]} if r["action"] == "panel" else
                  {"status": "no-candidates"},
    )
    monkeypatch.setattr(ask, "judge_listwise", lambda q, pool: (None, None))
    monkeypatch.setattr(hybrid_vec, "is_enabled", lambda *a, **k: True)

    # Case 1 (Opus R8 probe): a-nephro is vector-only #1, kidney-labs is lexical-only #1 (exact RRF tie 0.012195).
    def _enc_tie(texts):
        rows = []
        for t in texts:
            tl = t.lower()
            if "what is my kidney filtration rate" in tl or "nephrology" in tl or "creatinine" in tl:
                rows.append([1.0, 0.0])
            else:
                rows.append([0.0, 1.0])
        return np.array(rows, dtype=np.float32)

    monkeypatch.setattr(hybrid_vec, "_load_model_encoder", lambda model_id=None: _enc_tie)
    sdir1 = tmp_path / "s1"
    sdir1.mkdir(exist_ok=True)
    ask._RESULT.clear()
    rc1 = ask.lookup("what is my kidney filtration rate", "me", sdir1)
    assert rc1 == 0
    assert ask._RESULT["outcome"] == "found"
    names1 = [Path(f["path"]).name for f in ask._RESULT["files"]]
    assert names1[0] == "kidney-labs.md"
    assert "a-nephro.md" in names1

    # Case 2: a-nephro is vector-only #1 AND strictly outranks kidney-labs in RRF (simulate via a second
    # lexical-only note at #1 with lower coverage so kidney-labs sits at lexical #2 behind a-nephro's vector #1).
    # Here we wrap word_search to return [(0.012195, a-nephro), (0.011905, kidney-labs)] while preserving real _STAGE.
    orig_ws = ask.word_search

    def _ws_vec_ahead(*a, **k):
        res = orig_ws(*a, **k)
        # Put a-nephro strictly ahead of kidney-labs in score to exercise the no-judge promotion branch.
        by_name = {Path(p).name: (sc, p, ptr) for sc, p, ptr in res}
        return [
            (0.012195, by_name["a-nephro.md"][1], by_name["a-nephro.md"][2]),
            (0.011905, by_name["kidney-labs.md"][1], by_name["kidney-labs.md"][2]),
        ]

    monkeypatch.setattr(ask, "word_search", _ws_vec_ahead)
    sdir2 = tmp_path / "s2"
    sdir2.mkdir(exist_ok=True)
    ask._RESULT.clear()
    rc2 = ask.lookup("what is my kidney filtration rate", "me", sdir2)
    assert rc2 == 0
    assert ask._RESULT["outcome"] == "found"
    names2 = [Path(f["path"]).name for f in ask._RESULT["files"]]
    assert names2 == ["kidney-labs.md", "a-nephro.md"]
    assert ask._STAGE["cover_gate"]["lead"] == str(kidney)


def test_fused_compound_bigram_bridges_parent_terms_without_inflating_idf(tmp_path, monkeypatch):
    """Fused compound bigrams (e.g. 'webpages', 'superjev') must bridge to their parent query
    terms without being appended to `terms` or inflating `total` IDF denominator (which would
    penalize docs that use the separate words 'web' and 'pages')."""
    tools_dir = tmp_path / "tools"
    tools_dir.mkdir()
    index_f = tools_dir / "TOOLS-INDEX.md"
    index_f.write_text("# Tool Index\nThis tool reads web pages and returns clean markdown.\n")
    noisy_f = tmp_path / "random-notes.md"
    noisy_f.write_text("# Misc notes\nSometimes a tool reads webpages quickly.\n")
    fused_only_f = tmp_path / "superjev-guide.md"
    fused_only_f.write_text("# Superjev release guide\nFollow the superjev release checklist step by step.\n")
    pad = [tmp_path / f"pad{i}.md" for i in range(12)]
    for i, f in enumerate(pad):
        f.write_text(f"# Pad {i}\nUnrelated gardening and cooking notes {i}.\n")

    docs = [index_f, noisy_f, fused_only_f, *pad]
    monkeypatch.setattr(ask, "load_cache_files", lambda ptr: _cache(docs))
    monkeypatch.setenv("SUPERJEV_HYBRID_VEC", "0")

    # 1. Split words ("web" + "pages") must NOT be penalized by a rare "webpages" token in another doc.
    res = ask.word_search("what tool reads web pages", ["p1"], limit=5)
    assert "webpages" not in ask._STAGE["word"]["terms"]
    assert ask._STAGE["word"]["cover"][str(index_f)] == pytest.approx(1.0)
    assert res and res[0][1] == str(index_f)

    # 2. A doc containing only the fused spelling ("superjev") must STILL cover "super" and "jev".
    ask._STAGE.clear()
    res_fused = ask.word_search("how to ship a super jev release", ["p1"], limit=5)
    assert "superjev" not in ask._STAGE["word"]["terms"]
    assert res_fused and res_fused[0][1] == str(fused_only_f)
    assert ask._STAGE["word"]["cover"][str(fused_only_f)] > 0.70

    # 3. Conversational-stopword parent ("show" filtered out, "case" kept) still bridges "showcase"
    # to the kept parent "case" without adding "showcase" or "show" to `terms`.
    showcase_f = tmp_path / "demo.md"
    showcase_f.write_text("# Product showcase\nAnnual product showcase schedule.\n")
    docs_sc = [*docs, showcase_f]
    monkeypatch.setattr(ask, "load_cache_files", lambda ptr: _cache(docs_sc))
    ask._STAGE.clear()
    res_sc = ask.word_search("please show case schedule", ["p1"], limit=5)
    assert "showcase" not in ask._STAGE["word"]["terms"]
    assert "show" not in ask._STAGE["word"]["terms"]
    assert res_sc and res_sc[0][1] == str(showcase_f)
    assert ask._STAGE["word"]["cover"][str(showcase_f)] == pytest.approx(1.0)
    monkeypatch.setattr(ask, "load_cache_files", lambda ptr: _cache(docs))

    # 4. Same parity on the FTS (_index_word_search -> fts_pick) path.
    db_path = tmp_path / "index.sqlite"
    idx = file_index.FileIndex("me", db_path)
    try:
        cache_map = _cache(docs)
        for p in docs:
            text = p.read_text()
            sha = cache_map[str(p)]["sha256"]
            item = ask._index_item(text, sha, True)
            st = p.stat()
            idx.db.execute(
                "INSERT INTO files VALUES(?,?,?,?,?,1,?)",
                (str(p), "p1", st.st_size, st.st_mtime_ns, sha, sha),
            )
            body_toks = " ".join(set(item["whole"]) | set(ask.words(str(p).replace("/", " ").replace("-", " "))))
            ser_item = {
                "sha": item["sha"],
                "heading": item["heading"],
                "whole": dict(item["whole"]),
                "passages": [[dict(c), n, sorted(ps)] for c, n, ps in item["passages"]],
                "secret": bool(item.get("secret")),
            }
            idx.fts_put(
                str(p), "p1", "", sha, "", body_toks, p.stem,
                len(item["passages"]), sum(n for _, n, _ in item["passages"]),
                json.dumps(ser_item), None,
            )
        idx.fts_finish(ask.FTS_VERSION)
        got, why = ask.fts_pick(
            idx, "what tool reads web pages", ["p1"], {""}, lambda _: False
        )
        assert why is None and got is not None
        cands, items, _trows, fts, _trace = got
        assert "webpages" not in fts["terms"]
        assert "webpages" in fts["variants"]["web"] and "webpages" in fts["variants"]["pages"]
        ask._STAGE.clear()
        res_fts = ask.word_search(
            "what tool reads web pages", ["p1"], limit=5,
            candidates=cands, items=items, fts=fts,
        )
        assert res_fts and res_fts[0][1] == str(index_f)
        assert ask._STAGE["word"]["cover"][str(index_f)] == pytest.approx(1.0)
    finally:
        idx.close()


def test_soft_coverage_factor_plateaus_at_half_and_preserves_focused_docs(tmp_path, monkeypatch):
    """soft_coverage_factor ramps partial matches in [0.15, 0.50) continuously up to 1.0
    (scaling by cov/0.50, so 0.15 -> ~0.584 and 0.25 -> ~0.716) and plateaus at 1.0 for
    >= 0.50 so focused docs are not penalized vs verbose catch-all docs."""
    assert lexical_wide.soft_coverage_factor(0.0) == pytest.approx(lexical_wide.SOFT_COV_BASE)
    assert lexical_wide.soft_coverage_factor(0.15) == pytest.approx(0.30 + 0.70 * ((0.15 / 0.50) ** 0.75))
    assert lexical_wide.soft_coverage_factor(0.25) == pytest.approx(0.30 + 0.70 * (0.50 ** 0.75))
    assert lexical_wide.soft_coverage_factor(0.15) < lexical_wide.soft_coverage_factor(0.25) < lexical_wide.soft_coverage_factor(0.35) < 1.0
    assert lexical_wide.soft_coverage_factor(0.50) == pytest.approx(1.0)
    assert lexical_wide.soft_coverage_factor(0.65) == pytest.approx(1.0)
    assert lexical_wide.soft_coverage_factor(1.0) == pytest.approx(1.0)

    docs_dir = tmp_path / "docs"
    docs_dir.mkdir()
    focused = docs_dir / "provider-contract.md"
    focused.write_text(
        "# Provider Score Contract\n"
        "Read the score number returned by the provider judge: 0.90+ is strong, 0.70-0.89 is partial.\n"
        "Every score number uses the same 0..1 scale.\n"
    )
    verbose = docs_dir / "playbook.md"
    verbose.write_text(
        "# Release Playbook\n"
        "This playbook explains how to ship a release and sends a status update back after each step.\n"
        "See the score check once and read the number in the log.\n"
    )
    partial = docs_dir / "partial-hint.md"
    partial.write_text("# Quick note\nScore threshold reminder.\n")
    pad = [tmp_path / f"pad{i}.md" for i in range(10)]
    for i, f in enumerate(pad):
        f.write_text(f"# Pad {i}\nUnrelated bicycle maintenance notes {i}.\n")

    docs = [focused, verbose, partial, *pad]
    monkeypatch.setattr(ask, "load_cache_files", lambda ptr: _cache(docs))
    monkeypatch.setenv("SUPERJEV_HYBRID_VEC", "0")

    res = ask.word_search("which doc explains how to read the score number provider sends back", ["p1"], limit=5)
    assert res and res[0][1] == str(focused)
    assert ask._STAGE["word"]["cover"][str(focused)] >= 0.50
    assert ask._STAGE["word"]["cover"][str(focused)] < ask._STAGE["word"]["cover"][str(verbose)]
    # Low-coverage partial (~0.25) still passes the 0.15 gate and sits strictly below the focused doc.
    assert 0.15 <= ask._STAGE["word"]["cover"][str(partial)] < 0.50
    by_path = {p: sc for sc, p, _ in ask._STAGE["word"]["all"]}
    assert by_path[str(partial)] < by_path[str(focused)]
