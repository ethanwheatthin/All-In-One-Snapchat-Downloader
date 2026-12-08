import logging
import os
from pathlib import Path

# piexif/Pillow imports handled lazily, but log failures so we know why HAS_PIEXIF is False
HAS_PIEXIF = False
_PIEXIF_IMPORT_ERROR = None
try:
    from PIL import Image
    import piexif
    HAS_PIEXIF = True
except Exception as e:
    HAS_PIEXIF = False
    _PIEXIF_IMPORT_ERROR = e
    logging.debug("piexif/Pillow import failed: %s", e, exc_info=True)


_EXIF_HEADER = b"Exif\x00\x00"
# A JPEG segment length is 16 bits and includes its own 2 bytes
_MAX_SEGMENT_PAYLOAD = 0xFFFF - 2


def _dump_exif(exif_dict):
    """piexif.dump, dropping the thumbnail and then the known-bad SceneType
    tag if needed. Returns bytes that fit in one APP1 segment, or None."""
    attempts = [
        lambda d: d,
        lambda d: dict(d, thumbnail=None, **{"1st": {}}),
        lambda d: dict(d, thumbnail=None, **{"1st": {}},
                       Exif={k: v for k, v in d.get("Exif", {}).items()
                             if k != piexif.ExifIFD.SceneType}),
    ]
    for fix in attempts:
        try:
            exif_bytes = piexif.dump(fix(exif_dict))
        except Exception as e:
            logging.debug("piexif.dump failed: %s", e)
            continue
        if len(exif_bytes) <= _MAX_SEGMENT_PAYLOAD:
            return exif_bytes
    return None


class TruncatedJPEGError(ValueError):
    """The JPEG is cut off or has no image data."""


def _splice_exif(data, exif_bytes):
    """Return JPEG `data` with its Exif APP1 segment(s) replaced by `exif_bytes`.

    Every other byte is kept: the JFIF APP0 header, quantization/Huffman
    tables, frame header, other APPn segments (XMP, ICC, ...) and the entropy-
    coded scan data from SOS onward. No pixel is decoded or re-encoded.
    """
    if not exif_bytes.startswith(_EXIF_HEADER):
        raise ValueError("not Exif data")
    if len(exif_bytes) > _MAX_SEGMENT_PAYLOAD:
        raise ValueError("Exif data too large for one APP1 segment")
    if data[:2] != b"\xff\xd8":
        raise ValueError("not a JPEG file")

    pos = 2
    kept = []
    while True:
        if pos + 4 > len(data) or data[pos] != 0xFF:
            raise ValueError("malformed JPEG header at byte %d" % pos)
        marker = data[pos + 1]
        if marker == 0xFF:  # fill byte before a marker
            pos += 1
            continue
        if marker == 0xDA:  # SOS: the rest is image data
            break
        if marker == 0xD9:  # EOI before any scan: there is no image
            raise TruncatedJPEGError("JPEG has no image data")
        if marker == 0x01 or 0xD0 <= marker <= 0xD7:  # standalone markers
            kept.append(data[pos:pos + 2])
            pos += 2
            continue
        length = int.from_bytes(data[pos + 2:pos + 4], "big")
        end = pos + 2 + length
        if length < 2 or end > len(data):
            raise ValueError("malformed JPEG segment at byte %d" % pos)
        segment = data[pos:end]
        if not (marker == 0xE1 and segment[4:10] == _EXIF_HEADER):
            kept.append(segment)
        pos = end

    # Inside scan data every 0xFF byte is followed by 0x00 or a restart
    # marker, so FF D9 can only be the real end-of-image marker. If it is
    # missing, the file was cut off (e.g. an interrupted download). Checking
    # for it catches truncation without decoding the image.
    if b"\xff\xd9" not in data[pos + 2:]:
        raise TruncatedJPEGError("JPEG is truncated (no end-of-image marker)")

    app1 =b"\xff\xe1" + (len(exif_bytes) + 2).to_bytes(2, "big") + exif_bytes
    # Exif goes right after SOI, or after the JFIF APP0 when there is one
    insert_at = 1 if kept and kept[0][:2] == b"\xff\xe0" else 0
    kept.insert(insert_at, app1)
    return b"\xff\xd8" + b"".join(kept) + data[pos:]


def decimal_to_dms(decimal):
    """Local helper used by EXIF writer (keeps same format)."""
    decimal = float(decimal)
    decimal = abs(decimal)
    degrees = int(decimal)
    minutes = int((decimal - degrees) * 60)
    seconds = ((decimal - degrees) * 60 - minutes) * 60
    return ((degrees, 1), (minutes, 1), (int(seconds * 100), 100))


def set_image_exif_metadata(file_path, date_obj, latitude, longitude, timezone_offset=None):
    """Set EXIF metadata for JPEG image files using piexif (if available).
    
    Args:
        file_path: Path to the JPEG file
        date_obj: datetime object with timezone info (local time)
        latitude: GPS latitude (or None)
        longitude: GPS longitude (or None)
        timezone_offset: Timezone offset string like '-05:00' (EXIF 2.31 standard)
    """
    if not HAS_PIEXIF:
        logging.debug("Skipping EXIF metadata: piexif/Pillow not available: %s", _PIEXIF_IMPORT_ERROR)
        return False

    file_path = str(file_path)
    try:
        img = Image.open(file_path)
        img_format = img.format
        img.close()
    except Exception as e:
        logging.exception("Failed to open image for EXIF write: %s", file_path)
        return False

    if img_format not in ['JPEG', 'JPG']:
        logging.debug("Image is not JPEG, skipping EXIF write: %s (%s)", file_path, img_format)
        return False

    try:
        try:
            exif_dict = piexif.load(file_path)
        except Exception:
            exif_dict = {"0th": {}, "Exif": {}, "GPS": {}, "1st": {}, "thumbnail": None}

        date_str = date_obj.strftime("%Y:%m:%d %H:%M:%S").encode('ascii')
        exif_dict["Exif"][piexif.ExifIFD.DateTimeOriginal] = date_str
        exif_dict["Exif"][piexif.ExifIFD.DateTimeDigitized] = date_str
        exif_dict["0th"][piexif.ImageIFD.DateTime] = date_str
        
        # Orientation is left exactly as the source had it: the pixel data is
        # never touched (see _splice_exif), so viewers still need the tag.

        # Add timezone offset tags (EXIF 2.31 standard)
        if timezone_offset:
            offset_bytes = timezone_offset.encode('ascii')
            try:
                exif_dict["Exif"][piexif.ExifIFD.OffsetTimeOriginal] = offset_bytes
                exif_dict["Exif"][piexif.ExifIFD.OffsetTimeDigitized] = offset_bytes
                # Note: OffsetTime is only valid in Exif IFD, not ImageIFD, so we skip 0th dictionary
                logging.debug("Added timezone offset to EXIF: %s", timezone_offset)
            except Exception as e:
                logging.debug("Could not add timezone offset tags to EXIF: %s", e)

        if latitude is not None and longitude is not None:
            lat_dms = decimal_to_dms(latitude)
            lon_dms = decimal_to_dms(longitude)

            exif_dict["GPS"][piexif.GPSIFD.GPSLatitude] = lat_dms
            exif_dict["GPS"][piexif.GPSIFD.GPSLatitudeRef] = b"N" if latitude >= 0 else b"S"
            exif_dict["GPS"][piexif.GPSIFD.GPSLongitude] = lon_dms
            exif_dict["GPS"][piexif.GPSIFD.GPSLongitudeRef] = b"E" if longitude >= 0 else b"W"

        exif_bytes = _dump_exif(exif_dict)
        if exif_bytes is None:
            logging.warning("EXIF metadata too large or invalid, file left untouched: %s", file_path)
            return False

        # Splice the new Exif segment into the JPEG without decoding it, so the
        # compressed image data stays bit-identical (issue #19). Temp file +
        # atomic replace avoids problems with in-place saves on shared filesystems.
        src_path = Path(file_path)
        temp_path = src_path.with_suffix(src_path.suffix + ".exif.tmp")

        try:
            temp_path.write_bytes(_splice_exif(src_path.read_bytes(), exif_bytes))
            # atomic replace (works across OS where os.replace is supported)
            os.replace(str(temp_path), file_path)
            logging.info("Wrote EXIF metadata to %s", file_path)
            return True
        except TruncatedJPEGError as e:
            # Nothing was written yet, so the file is left exactly as it was
            logging.warning("Not writing EXIF metadata, file left untouched: %s: %s", file_path, e)
            return False
        except Exception:
            # cleanup temp file if something went wrong
            if temp_path.exists():
                try:
                    temp_path.unlink()
                except Exception:
                    pass
            logging.exception("Failed to save EXIF metadata to temporary file for %s", file_path)
            return False

    except Exception:
        logging.exception("Failed to set EXIF metadata for %s", file_path)
        return False
