#!/usr/bin/env python3
"""Speed work on the ask's hot path: each faster helper gives exactly the answer of the code it replaced, edge cases
included (doubled, dot and trailing slashes, relative paths, empty names). Made-up data, no network, no spend.

    python3 -m pytest skills/super-jev/tests/test_hotpath_equivalence.py -q
"""
import importlib.util
import json
import random
import sys
from pathlib import Path

SKILL = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SKILL))
spec = importlib.util.spec_from_file_location("ask_hotpath", SKILL / "ask.py")
ask = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ask)
import hybrid_vec  # noqa: E402
import prepare_bulk  # noqa: E402
from file_index import FileIndex  # noqa: E402

PATHS = ["/a/b", "/a//b", "//a/b", "/a/./b", "/a/b/", "/", "/a/b/.", "/a/../b", "rel/x", "./x", "", "/a/b/c.md",
         "/a/b.d/c", "/.hidden", "/a/..x", "/a/b/..", "/tests/x.md", "/docs/fixtures/y.md", "/home/u/proj/test-data/z.json",
         "/home/u/notes/__fixtures__/q.md", "/x/evidence/sources/s.md", "/x/docs/evidence/sources/s.md", "/Users/u/.local/retrieval-datasets/d.md"]


def _old_person_of(path, homes):
    for d in Path(path).parents:
        if str(d) in homes:
            return homes[str(d)][0]
    return None


def test_person_of_matches_path_parents():
    homes = {"/a/b": ("bea", set()), "/a": ("al", set()), "/c/d/e": ("cy", set()), "/": ("root", set()), "x": ("rel", set()), ".": ("dot", set())}
    for p in PATHS + ["/c/d/e/f/g", "/c/d", "/c/d/e", "/a", "x/y", "x"]:
        assert ask.person_of(p, homes) == _old_person_of(p, homes), p
    assert ask.person_of("/a/b/c", {}) is None


def test_posix_and_file_name_match_path():
    for p in PATHS:
        assert prepare_bulk._posix(p) == Path(p).as_posix(), p
        assert prepare_bulk.file_name(p) == Path(p).name, p


def _old_is_test_material(path, named=False):
    p = Path(path).as_posix()
    if named:
        p = p.rpartition("/")[0] + "/"
    return bool(prepare_bulk.TEST_MATERIAL_RE.search(p) or prepare_bulk.FIXTURE_RE.search(p))


def test_is_test_material_matches_path_form():
    for p in PATHS:
        for named in (False, True):
            assert prepare_bulk.is_test_material(p, named) == _old_is_test_material(p, named), (p, named)


def _old_meta_terms(path, heading="", toc_desc="", purpose="", parts=(), whole=None, home=None):
    """build_meta_terms_text as it was before the top-terms pick stopped sorting the whole word list."""
    home_str = str(home if home is not None else Path.home()) + "/"
    rel = path[len(home_str):] if path.startswith(home_str) else path
    meta_pieces = [hybrid_vec._PATH_SEP_RE.sub(" ", rel)]
    h, t, pu = hybrid_vec.scrub_text(heading), hybrid_vec.scrub_text(toc_desc), hybrid_vec.scrub_text(purpose)
    pa = hybrid_vec.scrub_text(" ; ".join(str(x).strip() for x in list(parts)[:15] if str(x).strip() and str(x).strip() != "<intro>"))
    if h:
        meta_pieces.append(h)
    if t:
        meta_pieces.append(t)
    elif pu:
        meta_pieces.append(pu)
    if pa:
        meta_pieces.append(pa)
    meta_text = " | ".join(x for x in meta_pieces if x)[:1200]
    if whole:
        top = [w for w, _c in sorted(whole.items(), key=lambda kv: (-kv[1], kv[0]))
               if len(w) > 2 and not w.isdigit() and w not in hybrid_vec.CONVERSATIONAL_STOPWORDS
               and not (len(w) >= 10 and all(ch in hybrid_vec._HEX_CHARS for ch in w))][:45]
        if top:
            return (meta_text + " | " + " ".join(top))[:1600]
    return meta_text


def test_meta_terms_text_unchanged_by_the_top_pick():
    rng = random.Random(11)
    vocab = ["alpha", "beta", "gamma", "the", "and", "12345", "deadbeefdeadbeef", "ab", "ledger", "river", "stone", "lamp"] + \
        [f"word{i}" for i in range(120)]
    for n in range(60):
        whole = {w: rng.randint(1, 6) for w in rng.sample(vocab, rng.randint(0, 100))}  # many ties on purpose
        kw = dict(heading=f"Heading {n}", toc_desc="" if n % 3 else "about stone", whole=whole or None)
        assert hybrid_vec.build_meta_terms_text(f"/Users/u/notes/f{n}.md", **kw) == _old_meta_terms(f"/Users/u/notes/f{n}.md", **kw)
    assert hybrid_vec.build_meta_terms_text("/x/y.md", whole={}) == _old_meta_terms("/x/y.md", whole={})


def test_fts_rows_without_entry_gives_the_same_item_and_page(tmp_path):
    idx = FileIndex("p", tmp_path / "index.sqlite")
    item, page, toc = {"sha": "s1", "heading": "H", "whole": {"cedar": 2}, "passages": [[{"cedar": 2}, 2, []]], "secret": False}, {"sha256": "s1", "x": 1}, {"purpose": "p"}
    idx.db.execute("INSERT INTO files(path,pointer,size,mtime_ns,sha256,pass,reviewed_sha) VALUES('/n/a.md','ptr',1,1,'s1',1,'s1')")
    idx.db.execute("INSERT INTO toc VALUES('/n/a.md','s1',?)", (json.dumps(toc),))
    idx.db.execute("INSERT INTO witems VALUES('/n/a.md','s1',?)", (json.dumps(item),))
    idx.db.execute("INSERT INTO tocpage VALUES('/n/a.md','s1',?)", (json.dumps(page),))
    idx.db.commit()
    full, lean = idx.fts_rows(["/n/a.md"]), idx.fts_rows(["/n/a.md"], entry=False)
    assert full[0][3:] == lean[0][3:] == (item, page)
    assert full[0][2] == {"purpose": "p", "pass": True, "sha256": "s1"}
    assert lean[0][2] == {"pass": True, "sha256": "s1"}
    idx.close()
