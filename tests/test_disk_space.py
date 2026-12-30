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


def test_finished_files_are_not_counted_again(tmp_path, monkeypatch):
    source, out = tmp_path / "memories", tmp_path / "out"
    source.mkdir()
    (source / "a.jpg").write_bytes(b"x" * 1000)
    day = out / "2024" / "01 - January" / "2024-01-15"
    day.mkdir(parents=True)
    (day / "20240115_120000_1.jpg").write_bytes(b"x" * 600)
    _free(monkeypatch, 400)
    assert ez.find_space_shortfalls(str(source), str(out)) == []
    # They say nothing about a chat media run into the same folder.
    assert ez.find_space_shortfalls(str(source), str(out), chat_media=True)


def test_finished_chat_media_is_not_counted_again(tmp_path, monkeypatch):
    source, out = tmp_path / "chat_media", tmp_path / "out"
    source.mkdir()
    (source / "a.jpg").write_bytes(b"x" * 1000)
    (out / "friend").mkdir(parents=True)
    (out / "friend" / "20240115_120000_1.jpg").write_bytes(b"x" * 600)
    _free(monkeypatch, 400)
    assert ez.find_space_shortfalls(str(source), str(out), chat_media=True) == []


def test_unrelated_files_in_the_save_folder_do_not_hide_a_shortfall(tmp_path, monkeypatch):
    source, out = tmp_path / "memories", tmp_path / "out"
    source.mkdir()
    (source / "a.jpg").write_bytes(b"x" * 1000)
    (out / "2024").mkdir(parents=True)
    (out / "2024" / "holiday.jpg").write_bytes(b"x" * 5000)
    _free(monkeypatch, 999)
    assert ez.find_space_shortfalls(str(source), str(out))
