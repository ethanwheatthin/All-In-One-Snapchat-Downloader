"""
Writing EXIF metadata must never re-encode the JPEG (issue #19).

The compressed image data (everything from the first SOS marker on) has to
come out byte-identical; only the Exif APP1 segment may change.
"""
import io
import os
import struct
import sys
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pytest

piexif = pytest.importorskip("piexif")
from PIL import Image

import exif_utils


def _segments(data):
    """Return ([(marker, payload)...] before SOS, scan bytes from SOS on)."""
    assert data[:2] == b"\xff\xd8"
    pos, segs = 2, []
    while data[pos:pos + 2] != b"\xff\xda":
        marker = data[pos + 1]
        length = struct.unpack(">H", data[pos + 2:pos + 4])[0]
        segs.append((marker, data[pos + 4:pos + 2 + length]))
        pos += 2 + length
    return segs, data[pos:]


def _make_jpeg(path, progressive=True, exif=None, size=(64, 96)):
    img = Image.new("RGB", size)
    # Non-flat content so the encoder produces real coefficients
    img.putdata([((x * 7) % 256, (y * 5) % 256, (x * y) % 256)
                 for y in range(size[1]) for x in range(size[0])])
    kwargs = {"quality": 83, "progressive": progressive}
    if exif is not None:
        kwargs["exif"] = exif
    img.save(path, "JPEG", **kwargs)


DATE = datetime(2016, 7, 10, 13, 20, 10, tzinfo=timezone(timedelta(hours=-5)))


def test_scan_data_and_frame_preserved(tmp_path):
    path = tmp_path / "progressive.jpg"
    _make_jpeg(path, progressive=True)
    before = path.read_bytes()

    assert exif_utils.set_image_exif_metadata(path, DATE, 40.5, -74.25, "-05:00")

    after = path.read_bytes()
    segs_b, scan_b = _segments(before)
    segs_a, scan_a = _segments(after)
    assert scan_a == scan_b, "compressed image data changed (file was re-encoded)"
    # Quantization tables, frame header (still progressive SOF2) and Huffman
    # tables are carried over unchanged
    non_exif = lambda segs: [s for s in segs
                             if not (s[0] == 0xE1 and s[1].startswith(b"Exif\x00\x00"))]
    assert non_exif(segs_a) == non_exif(segs_b)
    assert any(m == 0xC2 for m, _ in segs_a)


def test_metadata_written(tmp_path):
    path = tmp_path / "a.jpg"
    _make_jpeg(path)
    assert exif_utils.set_image_exif_metadata(path, DATE, 40.5, -74.25, "-05:00")

    exif = piexif.load(str(path))
    assert exif["Exif"][piexif.ExifIFD.DateTimeOriginal] == b"2016:07:10 13:20:10"
    assert exif["Exif"][piexif.ExifIFD.OffsetTimeOriginal] == b"-05:00"
    assert exif["GPS"][piexif.GPSIFD.GPSLatitudeRef] == b"N"
    assert exif["GPS"][piexif.GPSIFD.GPSLongitudeRef] == b"W"


def test_existing_exif_replaced_not_duplicated_and_orientation_kept(tmp_path):
    path = tmp_path / "rotated.jpg"
    original_exif = piexif.dump({
        "0th": {piexif.ImageIFD.Orientation: 6, piexif.ImageIFD.Make: b"Snap"},
        "Exif": {}, "GPS": {}, "1st": {}, "thumbnail": None,
    })
    _make_jpeg(path, exif=original_exif)
    _, scan_before = _segments(path.read_bytes())

    assert exif_utils.set_image_exif_metadata(path, DATE, None, None)

    segs, scan_after = _segments(path.read_bytes())
    assert scan_after == scan_before
    exif_segs = [p for m, p in segs if m == 0xE1 and p.startswith(b"Exif\x00\x00")]
    assert len(exif_segs) == 1
    exif = piexif.load(str(path))
    # Pixels were not rotated, so the Orientation tag must be left as it was
    assert exif["0th"][piexif.ImageIFD.Orientation] == 6
    assert exif["0th"][piexif.ImageIFD.Make] == b"Snap"
    with Image.open(path) as im:
        assert im.size == (64, 96)


def test_jfif_header_kept(tmp_path):
    path = tmp_path / "jfif.jpg"
    _make_jpeg(path, progressive=False)
    segs_before, _ = _segments(path.read_bytes())
    assert segs_before[0][0] == 0xE0  # Pillow writes a JFIF APP0

    assert exif_utils.set_image_exif_metadata(path, DATE, None, None)

    segs_after, _ = _segments(path.read_bytes())
    assert segs_after[0] == segs_before[0]
    assert segs_after[1][0] == 0xE1


@pytest.mark.parametrize("progressive", [False, True])
@pytest.mark.parametrize("cut", [2, 128, 1024])
def test_truncated_input_untouched(tmp_path, progressive, cut):
    """A cut-off JPEG (e.g. an interrupted download) must be reported as a
    failure and left exactly as it is, not quietly given new metadata."""
    path = tmp_path / "cut.jpg"
    _make_jpeg(path, progressive=progressive)
    before = path.read_bytes()[:-cut]
    path.write_bytes(before)

    assert exif_utils.set_image_exif_metadata(path, DATE, None, None) is False
    assert path.read_bytes() == before


def test_data_after_end_marker_is_kept(tmp_path):
    """Bytes after EOI (phone makers append extra data there) are not
    truncation and must be carried over unchanged."""
    path = tmp_path / "trailer.jpg"
    _make_jpeg(path)
    trailer = b"TRAILER\x00\xff\xd8 extra"
    path.write_bytes(path.read_bytes() + trailer)

    assert exif_utils.set_image_exif_metadata(path, DATE, None, None)
    assert path.read_bytes().endswith(b"\xff\xd9" + trailer)


def test_non_jpeg_untouched(tmp_path):
    path = tmp_path / "x.png"
    Image.new("RGB", (8, 8)).save(path)
    before = path.read_bytes()
    assert exif_utils.set_image_exif_metadata(path, DATE, None, None) is False
    assert path.read_bytes() == before
