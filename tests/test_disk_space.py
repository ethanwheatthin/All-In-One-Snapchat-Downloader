"""The low disk space warning shown before a run."""

import collections
import zipfile

import export_zip_utils as ez

Usage = collections.namedtuple("Usage", "total used free")


def _export(folder, size=100_000):
    folder.mkdir()
    with zipfile.ZipFile(folder / "mydata~1.zip", "w") as z:
        z.writestr("memories/a.jpg", b"x" * size)
    return ez.total_zip_size([str(folder / "mydata~1.zip")])


def _free(monkeypatch, free):
    monkeypatch.setattr(ez.shutil, "disk_usage", lambda _p: Usage(0, 0, free))


def test_zips_need_room_for_extracting_and_for_the_results(tmp_path, monkeypatch):
    size = _export(tmp_path / "in")
    output = str(tmp_path / "not" / "created" / "yet")
    _free(monkeypatch, 2 * size)
    assert ez.find_space_shortfalls(str(tmp_path / "in"), output) == []
    _free(monkeypatch, 2 * size - 1)
    [(_label, needed, free)] = ez.find_space_shortfalls(str(tmp_path / "in"), output)
    assert (needed, free) == (2 * size, 2 * size - 1)


def test_already_extracted_part_is_not_counted_again(tmp_path, monkeypatch):
    size = _export(tmp_path / "in")
    ez.extract_export_zips([str(tmp_path / "in" / "mydata~1.zip")],
                           ez.default_extract_root(str(tmp_path / "in")))
    _free(monkeypatch, size)
    assert ez.find_space_shortfalls(str(tmp_path / "in"), str(tmp_path / "out")) == []


def test_unzipped_export_needs_room_for_the_results_only(tmp_path, monkeypatch):
    (tmp_path / "memories").mkdir()
    (tmp_path / "memories" / "a.jpg").write_bytes(b"x" * 1000)
    _free(monkeypatch, 999)
    [(_label, needed, _f)] = ez.find_space_shortfalls(str(tmp_path / "memories"), str(tmp_path))
    assert needed == 1000
