"""同靶点给页面的样子：内部编号（每步的 ref、version_id，build_id）和内部用语（owner、waiting_for）一律不出；
公开库编号留着并标明页面不显示；原件链接照给。不连库、不连网。"""
import json

from test_object_page import client  # noqa: F401

from bioradar import object_page_api
from bioradar.adapters.atlas import Atlas

RAW = {
    "graph": {"build_id": 3, "built_at": "2026-12-02T15:23:53+00:00", "skeleton": "OptimusKG 3.2", "skeleton_license": "CC BY-NC-SA 4.0"},
    "not_connected": [{"name": "骨架外药的靶点线（drug.target.*）", "owner": "M24", "waiting_for": "说法 drug.target.% 还没有"}],
    "drug": [{"key": "CHEMBL2108724", "name": "SEMAGLUTIDE"}],
    "own_targets": [{"gene": "GLP1R", "steps": [{"rel": "TARGETS", "ref": "skel:1:35932", "version_id": None, "version_label": "版本未知",
                                                 "source_urls": ["https://europepmc.org/abstract/MED/1"], "gene_key": "ENSG00000112164"}]}],
    "peers": [{"nature": "线索", "gene": "GLP1R", "gene_keys": ["ENSG00000112164"], "peer": "AVEXITIDE", "peer_keys": ["CHEMBL4297949"],
               "sponsors": ["个人申办（姓名不显示）"],
               "target_steps": [{"node": "CHEMBL4297949", "rel": "TARGETS", "ref": "skel:1:22781", "version_id": None, "source_urls": ["http://x/a.pdf"]}],
               "own_target_steps": [],
               "trials": [{"nct": "NCT01234567", "sponsor": "Mayo Clinic", "steps": [
                   {"rel": "TESTS", "ref": "claim:2650204", "version_id": "035196f7d6582fa90ccf32ea831f94af48f75a3ee2cfd524c4ab146c55441194", "version_label": "2026-11-30"},
                   {"rel": "SPONSORED_BY", "ref": "claim:2650203", "version_id": None, "version_label": "版本未知"}]}]}],
    "ledger": [{"gene": "GLP1R", "peer": "AVEXITIDE", "peer_keys": ["CHEMBL4297949"]}],
    "peer_count": 1, "version_unknown": 2,
}


def test_internal_numbers_go_and_links_stay():
    got = object_page_api.peers_shown(json.loads(json.dumps(RAW)))
    text = json.dumps(got, ensure_ascii=False)
    for bad in ("claim:", "skel:", "version_id", "035196f7", "build_id", "M24", "waiting_for", "owner", "drug.target"):
        assert bad not in text, bad
    assert got["graph"]["skeleton"] == "OptimusKG 3.2" and got["not_connected"] == [{"name": "骨架外药的靶点线"}]
    t = got["peers"][0]["trials"][0]["steps"]
    assert t[0]["basis"] == "我们采到的原件" and t[0]["has_version"] is True and t[0]["original_url"] == "https://clinicaltrials.gov/study/NCT01234567"
    assert t[1]["has_version"] is False and t[0]["version_label"] == "2026-11-30"
    s = got["peers"][0]["target_steps"][0]
    assert s["basis"] == "底图的线" and s["source_urls"] == ["http://x/a.pdf"] and s["node"] == "CHEMBL4297949"  # 公开库编号留着
    assert got["own_targets"][0]["steps"][0]["source_urls"] and got["drug"][0]["key"] == "CHEMBL2108724"
    assert "页面不显示" in got["public_ids"]["note"] and "peers[].peer_keys" in got["public_ids"]["fields"]
    assert RAW["peers"][0]["trials"][0]["steps"][0]["ref"] == "claim:2650204"  # 原来的不改


def test_the_route_serves_the_shown_form(monkeypatch):
    monkeypatch.setattr(Atlas, "_call", lambda self, method, path, **kw: json.loads(json.dumps(RAW)))
    object_page_api.CACHE.clear()
    got = client().get("/api/object-page/peers", params={"ref": "drug:name:semaglutide"})
    assert got.status_code == 200 and "claim:" not in got.text and "build_id" not in got.text and "M24" not in got.text
    assert got.json()["peers"][0]["trials"][0]["steps"][0]["original_url"].endswith("NCT01234567")
