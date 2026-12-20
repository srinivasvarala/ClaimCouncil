import json
import re
from pathlib import Path

from data import corpus_gen
from data.clauses import CLAUSES

CORPUS = Path(corpus_gen.OUT)
QUERIES = [
    json.loads(line) for line in Path("evals/datasets/retrieval.jsonl").read_text().splitlines()
]


def _markers() -> dict[str, int]:
    counts: dict[str, int] = {}
    for md in CORPUS.rglob("*.md"):
        for m in re.findall(r"^## \[([A-Z0-9-]+)\]", md.read_text(), flags=re.MULTILINE):
            counts[m] = counts.get(m, 0) + 1
    return counts


def test_every_catalog_clause_is_defined_exactly_once():
    markers = _markers()
    for cid in CLAUSES:
        assert markers.get(cid) == 1, cid


def test_all_markers_unique():
    assert all(n == 1 for n in _markers().values())


def test_corpus_matches_generator_output():
    # fails if someone edits corpus files by hand or forgets to regenerate
    before = {p: p.read_text() for p in CORPUS.rglob("*") if p.is_file()}
    corpus_gen.build()
    after = {p: p.read_text() for p in CORPUS.rglob("*") if p.is_file()}
    assert before == after


def test_metadata_sidecars_valid_for_bedrock():
    docs = list(CORPUS.rglob("*.md"))
    assert len(docs) == 12
    for md in docs:
        meta = json.loads(Path(str(md) + ".metadata.json").read_text())["metadataAttributes"]
        assert {"doc_type", "form", "state"} <= meta.keys()
        assert all(isinstance(v, str) for v in meta.values())  # filterable string attributes


def test_query_set_shape_and_labels():
    assert len(QUERIES) == 30
    assert sum(q["type"] == "exact" for q in QUERIES) == 15
    markers = _markers()
    assert len({q["id"] for q in QUERIES}) == 30
    for q in QUERIES:
        assert q["expected_ids"] and all(e in markers for e in q["expected_ids"]), q["id"]


def test_exact_queries_contain_their_code_verbatim():
    for q in (x for x in QUERIES if x["type"] == "exact"):
        assert any(e in q["query"] for e in q["expected_ids"]), q["id"]


def test_semantic_queries_do_not_leak_the_code():
    for q in (x for x in QUERIES if x["type"] == "semantic"):
        assert not any(e in q["query"] for e in q["expected_ids"]), q["id"]


def test_state_docs_cover_scenario_states():
    for st in ("fl", "tx", "ca", "ny", "oh"):
        assert (CORPUS / "regulations" / f"{st}.md").exists()
