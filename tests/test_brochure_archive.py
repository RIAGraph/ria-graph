import gzip
import json
import sys
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import brochure_archive as ba

MAPPING = (
    'FirmName,SECNumber,CRDNumber,FilingID,BrochureName,BrochureID,BrochureVersion,DateFiled,PDFFileName\n'
    '"LOWELL BLAKE & ASSOCIATES INC.","801-9892",105127,285696,"LBA FORM ADV PART II",4,1,"04/24/2007",'
    '"105127_4_1_20070424.pdf"\n'
)


def test_parse_pdf_name():
    assert ba.parse_pdf_name("105127_4_1_20070424.pdf") == {
        "crd": "105127", "brochure_id": "4", "version": "1", "date": "2007-04-24"}
    assert ba.parse_pdf_name("dir/105127_4_1_20070424.PDF")["crd"] == "105127"
    assert ba.parse_pdf_name("ADV_Brochure_Mapping_2007.csv") is None
    assert ba.parse_pdf_name("junk.pdf") is None


def test_read_mapping():
    m = ba.read_mapping(MAPPING.encode("latin-1"))
    assert m["105127_4_1_20070424.pdf"] == {"firm_name": "LOWELL BLAKE & ASSOCIATES INC.", "sec_number": "801-9892",
                                             "brochure_name": "LBA FORM ADV PART II", "filing_id": "285696"}


def test_read_mapping_tolerates_bom_and_other_columns():
    m = ba.read_mapping(("﻿" + MAPPING).encode("utf-8"))
    assert "105127_4_1_20070424.pdf" in m


def test_load_manifest(tmp_path):
    p = tmp_path / "m.txt"
    p.write_text("# comment\n/files/a.zip\n\n/b-2011-1-of-5.zip\n")
    assert ba.load_manifest(p) == ["https://www.sec.gov/files/a.zip", "https://www.sec.gov/b-2011-1-of-5.zip"]


def test_process_zip_writes_jsonl_and_skips_bad_pdfs(tmp_path):
    zpath = tmp_path / "adv-brochures-2007.zip"
    with zipfile.ZipFile(zpath, "w") as zf:
        zf.writestr("ADV_Brochure_Mapping_2007.csv", MAPPING)
        zf.writestr("105127_4_1_20070424.pdf", b"good")
        zf.writestr("999_1_1_20070101.pdf", b"bad")
        zf.writestr("notes.txt", b"x")

    def fake_extract(data):
        if data == b"bad":
            raise ValueError("corrupt")
        return "Our custodian is Charles Schwab."

    out = tmp_path / "out.jsonl.gz"
    stats = ba.process_zip(zpath, out, extract=fake_extract, workers=1)
    assert stats == {"pdfs": 2, "ok": 1, "failed": 1}
    rows = [json.loads(line) for line in gzip.open(out, "rt")]
    assert rows == [{"crd": "105127", "brochure_id": "4", "version": "1", "date": "2007-04-24",
                     "file": "105127_4_1_20070424.pdf", "firm_name": "LOWELL BLAKE & ASSOCIATES INC.",
                     "sec_number": "801-9892", "brochure_name": "LBA FORM ADV PART II", "filing_id": "285696",
                     "text": "Our custodian is Charles Schwab."}]


def test_run_skips_done_and_deletes_zip(tmp_path, monkeypatch):
    calls = []

    def fake_download(url, dest):
        calls.append(url)
        with zipfile.ZipFile(dest, "w") as zf:
            zf.writestr("1_1_1_20100101.pdf", b"x")

    monkeypatch.setattr(ba, "download", fake_download)
    urls = ["https://www.sec.gov/files/a.zip", "https://www.sec.gov/files/b.zip"]
    (tmp_path / "a.jsonl.gz").write_bytes(gzip.compress(b""))
    (tmp_path / "a.done.json").write_text("{}")
    ba.run(urls, tmp_path, extract=lambda d: "t", workers=1, keep_zips=False)
    assert calls == ["https://www.sec.gov/files/b.zip"]
    assert not (tmp_path / "b.zip").exists()
    assert json.loads((tmp_path / "b.done.json").read_text())["ok"] == 1


def test_run_does_not_mark_done_on_failure(tmp_path, monkeypatch):
    def boom(url, dest):
        raise OSError("network")

    monkeypatch.setattr(ba, "download", boom)
    monkeypatch.setattr(ba.time, "sleep", lambda s: None)
    ba.run(["https://www.sec.gov/files/c.zip"], tmp_path, extract=lambda d: "t", workers=1)
    assert not (tmp_path / "c.done.json").exists()


def test_run_retries_download(tmp_path, monkeypatch):
    calls = []

    def flaky(url, dest):
        calls.append(url)
        if len(calls) < 3:
            raise BrokenPipeError(32, "Broken pipe")
        with zipfile.ZipFile(dest, "w") as zf:
            zf.writestr("1_1_1_20200101.pdf", b"x")

    monkeypatch.setattr(ba, "download", flaky)
    monkeypatch.setattr(ba.time, "sleep", lambda s: None)
    ba.run(["https://www.sec.gov/files/d.zip"], tmp_path, extract=lambda d: "t", workers=1)
    assert len(calls) == 3
    assert (tmp_path / "d.done.json").exists()


def test_manifests_are_distinct_and_complete():
    old = ba.load_manifest(ba.MANIFESTS["2007-2019"])
    new = ba.load_manifest(ba.MANIFESTS["2020-2024"])
    assert len(old) == 82 and len(new) == 90
    stems = [u.rsplit("/", 1)[-1] for u in old + new]
    assert len(stems) == len(set(stems))


def test_process_zip_reads_nested_zip(tmp_path):
    inner = tmp_path / "inner.zip"
    with zipfile.ZipFile(inner, "w") as zf:
        zf.writestr("105127_4_1_20070424.pdf", b"good")
    outer = tmp_path / "adv_brochures_2021_may.zip"
    with zipfile.ZipFile(outer, "w") as zf:
        zf.writestr("ADV_Brochure_Mapping_20210501_20210531.csv", MAPPING)
        zf.write(inner, "ADV_Brochures_2021_May.zip")
    out = tmp_path / "o.jsonl.gz"
    assert ba.process_zip(outer, out, extract=lambda d: "t", workers=1) == {"pdfs": 1, "ok": 1, "failed": 0}
    row = json.loads(gzip.open(out, "rt").readline())
    assert row["firm_name"] == "LOWELL BLAKE & ASSOCIATES INC."
