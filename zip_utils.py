import logging
import shutil
import os
from pathlib import Path
import zipfile
import tempfile
import re
import sys
import subprocess
from datetime import datetime

from fs_utils import copy_file, is_macos_metadata
from subprocess_env import clean_subprocess_env
import video_utils

# Windows-specific subprocess flag to prevent command windows from popping up
CREATE_NO_WINDOW = 0x08000000 if sys.platform == 'win32' else 0

# Pillow detection
HAS_PIL = False
try:
    from PIL import Image as PILImage, ImageOps as PILImageOps
    HAS_PIL = True
except Exception:
    HAS_PIL = False


def extract_media_from_zip(zip_path, output_path):
    temp_dir = None
    try:
        logging.info(f"Extracting media from ZIP: {zip_path}")
        with zipfile.ZipFile(zip_path, 'r') as zip_ref:
            file_list = [n for n in zip_ref.namelist() if not is_macos_metadata(n)]
            media_extensions = ('.jpg', '.jpeg', '.png', '.mp4', '.mov', '.m4v', '.heic')
            media_files = [f for f in file_list if f.lower().endswith(media_extensions)]
            if not media_files:
                logging.warning(f"No media files found in ZIP archive")
                return False
            media_file = media_files[0]
            logging.info(f"Extracting: {media_file}")
            temp_dir = Path(output_path).parent / "temp_extract"
            temp_dir.mkdir(exist_ok=True)
            extracted_path = zip_ref.extract(media_file, temp_dir)
            shutil.move(extracted_path, output_path)
            logging.info(f"Successfully extracted media to: {output_path}")
            return True
    except zipfile.BadZipFile as e:
        logging.warning(f"Invalid ZIP file: {zip_path} - {e}")
        return False
    except Exception as e:
        logging.warning(f"Error extracting ZIP: {e}")
        return False
    finally:
        if temp_dir and temp_dir.exists():
            try:
                shutil.rmtree(temp_dir)
            except Exception as cleanup_error:
                logging.debug(f"Could not clean up temp directory: {cleanup_error}")


def extract_original_from_zip(zip_path, output_path):
    """Extract the original (-main) media file from a ZIP, ignoring overlay files.

    When a ZIP contains -main/-overlay pairs, this extracts only the -main file
    (the original photo/video without overlay). Used in 'both' mode to save the
    unmodified version alongside the merged overlay version.

    Args:
        zip_path: Path to the ZIP file
        output_path: Path to save the extracted original media

    Returns:
        True on success, False on failure.
    """
    temp_dir = None
    try:
        logging.info(f"Extracting original (-main) media from ZIP: {zip_path}")
        main_pattern = re.compile(r'-main\.[^.]+$', re.IGNORECASE)
        media_extensions = ('.jpg', '.jpeg', '.png', '.mp4', '.mov', '.m4v', '.heic')

        with zipfile.ZipFile(zip_path, 'r') as zip_ref:
            file_list = [n for n in zip_ref.namelist()
                         if not n.endswith('/') and not is_macos_metadata(n)]

            # Prefer -main files (the original without overlay)
            main_files = [f for f in file_list if main_pattern.search(f)
                          and f.lower().endswith(media_extensions)]
            if main_files:
                media_file = main_files[0]
            else:
                # Fallback: first non-overlay media file
                overlay_pattern = re.compile(r'-overlay\.[^.]+$', re.IGNORECASE)
                media_files = [f for f in file_list
                               if f.lower().endswith(media_extensions)
                               and not overlay_pattern.search(f)]
                if not media_files:
                    logging.warning("No original media files found in ZIP archive")
                    return False
                media_file = media_files[0]

            logging.info(f"Extracting original: {media_file}")
            temp_dir = Path(output_path).parent / "temp_extract_original"
            temp_dir.mkdir(exist_ok=True)
            extracted_path = zip_ref.extract(media_file, temp_dir)
            shutil.move(extracted_path, output_path)
            logging.info(f"Successfully extracted original media to: {output_path}")
            return True

    except zipfile.BadZipFile as e:
        logging.warning(f"Invalid ZIP file: {zip_path} - {e}")
        return False
    except Exception as e:
        logging.warning(f"Error extracting original from ZIP: {e}")
        return False
    finally:
        if temp_dir and temp_dir.exists():
            try:
                shutil.rmtree(temp_dir)
            except Exception as cleanup_error:
                logging.debug(f"Could not clean up temp directory: {cleanup_error}")


OVERLAY_FPS = 25
_VIDEO_OVERLAY_EXTS = ('.mp4', '.mov', '.m4v', '.webm', '.mkv', '.avi')
# Photos with an animated overlay become a looping video; keep it at least this long
_MIN_ANIMATED_PHOTO_SECONDS = 3.0
_MAX_OVERLAY_CYCLE_FRAMES = OVERLAY_FPS * 20


_MERGE_TIMEOUT_MIN_SECONDS = 300
UNSUPPORTED_OVERLAY_DIR = "unsupported_overlays"


def is_scof_overlay(overlay_path):
    """True for a 1st-gen Spectacles 'SCOF' overlay ('SCOF' at bytes 4-7)."""
    try:
        with open(overlay_path, 'rb') as f:
            return f.read(8)[4:8] == b'SCOF'
    except OSError:
        return False


def set_aside_overlay(overlay_path, output_root):
    """Copy an overlay we can't merge into <output_root>/unsupported_overlays/.

    The source export is left untouched; the copy keeps the overlay around
    in case support is added later. Returns the copy's path, or None.
    """
    try:
        dest_dir = Path(output_root) / UNSUPPORTED_OVERLAY_DIR
        dest_dir.mkdir(parents=True, exist_ok=True)
        src = Path(overlay_path)
        dest = dest_dir / src.name
        n = 1
        while dest.exists():
            if dest.stat().st_size == src.stat().st_size:
                return dest  # already set aside on an earlier run
            dest = dest_dir / f"{src.stem}_{n}{src.suffix}"
            n += 1
        copy_file(src, dest)
        return dest
    except Exception as e:
        logging.warning(f"Could not set aside overlay {overlay_path}: {e}")
        return None


def unsupported_overlay_reason(overlay_path):
    """Return why an overlay can't be merged, or None if it looks usable.

    1st-gen Spectacles memories ship a '-overlay.png' that is really a
    proprietary 'SCOF' blob (issue #17). Handing it, or any other file that
    isn't a decodable image, to ffmpeg's looping image input makes ffmpeg
    stall instead of failing, so such overlays are skipped up front and the
    caller keeps the original media.
    """
    if str(overlay_path).lower().endswith(_VIDEO_OVERLAY_EXTS):
        return None  # video overlays are decoded by ffmpeg, not Pillow
    if not os.path.isfile(overlay_path):
        return "overlay file missing"
    if is_scof_overlay(overlay_path):
        return "unsupported Spectacles SCOF overlay (not an image)"
    if not HAS_PIL:
        return None
    try:
        with PILImage.open(overlay_path) as img:
            img.verify()
    except Exception as e:
        return f"overlay is not a readable image: {e}"
    return None


def is_animated_overlay(overlay_path):
    """True if the overlay is an animated image (GIF/WebP/APNG) or a video."""
    if str(overlay_path).lower().endswith(_VIDEO_OVERLAY_EXTS):
        return True
    if not HAS_PIL:
        return False
    try:
        with PILImage.open(overlay_path) as img:
            return bool(getattr(img, 'is_animated', False)) and getattr(img, 'n_frames', 1) > 1
    except Exception:
        return False


def _export_overlay_cycle(overlay_path, dest_dir, fps=OVERLAY_FPS):
    """Render one loop of an animated image overlay to numbered PNGs at a constant fps.

    Pillow yields fully composited frames (disposal handled) with per-frame
    durations, so variable-delay GIF/WebP/APNG become a constant-rate sequence
    ffmpeg can loop. Returns (ffmpeg_pattern, cycle_seconds).
    """
    with PILImage.open(overlay_path) as img:
        durations = []
        for i in range(img.n_frames):
            img.seek(i)
            durations.append(max(int(img.info.get('duration') or 100), 20) / 1000.0)
        total = sum(durations)
        n_out = min(max(int(round(total * fps)), 1), _MAX_OVERLAY_CYCLE_FRAMES)

        idx, frame_end, cache_idx, cache = 0, durations[0], -1, None
        for k in range(n_out):
            t = k / fps
            while t >= frame_end and idx < len(durations) - 1:
                idx += 1
                frame_end += durations[idx]
            if idx != cache_idx:
                img.seek(idx)
                cache = img.convert('RGBA')
                cache_idx = idx
            cache.save(Path(dest_dir) / f"ov_{k:05d}.png", format='PNG')
    return str(Path(dest_dir) / "ov_%05d.png"), n_out / fps


def _run_ffmpeg(cmd, timeout=300):
    proc = subprocess.run(
        cmd, capture_output=True, text=True, timeout=timeout,
        creationflags=CREATE_NO_WINDOW, env=clean_subprocess_env(),
    )
    return proc.returncode, proc.stderr


def _merge_animated_overlay_on_image(main_img_path, overlay_path, output_path):
    """Photo + animated overlay -> looping H.264 mp4 at output_path (.mp4)."""
    if shutil.which('ffmpeg') is None:
        return False, "ffmpeg not found"
    work = Path(tempfile.mkdtemp(prefix="anim_overlay_"))
    try:
        main_raw = PILImage.open(main_img_path)
        main = (PILImageOps.exif_transpose(main_raw) or main_raw).convert('RGB')
        main_png = work / "main.png"
        main.save(main_png, format='PNG')

        if str(overlay_path).lower().endswith(_VIDEO_OVERLAY_EXTS):
            cycle = 0.0
            ov_args = ['-stream_loop', '-1', '-i', str(overlay_path)]
            duration = _MIN_ANIMATED_PHOTO_SECONDS
        else:
            pattern, cycle = _export_overlay_cycle(overlay_path, work)
            ov_args = ['-stream_loop', '-1', '-framerate', str(OVERLAY_FPS), '-i', pattern]
            # whole number of loops so the clip loops seamlessly
            duration = cycle * max(1, int(-(-_MIN_ANIMATED_PHOTO_SECONDS // cycle)))

        cmd = ['ffmpeg', '-y',
               '-loop', '1', '-framerate', str(OVERLAY_FPS), '-i', str(main_png),
               *ov_args,
               '-filter_complex',
               '[1:v][0:v]scale2ref[ov][bg];[bg][ov]overlay=0:0:shortest=1,'
               'scale=trunc(iw/2)*2:trunc(ih/2)*2,format=yuv420p[outv]',
               '-map', '[outv]', '-t', f'{duration:.3f}',
               '-c:v', 'libx264', '-crf', '18', '-preset', 'veryfast',
               *video_utils.mp4_output_args(output_path), str(output_path)]
        rc, err = _run_ffmpeg(cmd)
        if rc != 0:
            logging.error(f"ffmpeg animated-overlay photo merge failed: {err[-500:]}")
            return False, err
        if not os.path.exists(output_path) or os.path.getsize(output_path) < 1000:
            return False, "ffmpeg produced no usable output"
        return True, str(output_path)
    except Exception as e:
        logging.error(f"Error merging animated overlay onto image: {e}", exc_info=True)
        return False, str(e)
    finally:
        shutil.rmtree(work, ignore_errors=True)


def merge_images(main_img_path, overlay_img_path, output_path):
    """Composite overlay onto a photo.

    Returns (True, actual_output_path). With an animated overlay the result is
    a looping .mp4, so the returned path's extension may differ from output_path.
    """
    if not HAS_PIL:
        logging.error("Pillow is not installed; cannot merge images")
        return False, "Pillow not installed"

    reason = unsupported_overlay_reason(overlay_img_path)
    if reason:
        logging.warning(f"Skipping overlay {overlay_img_path}: {reason}")
        return False, reason

    if is_animated_overlay(overlay_img_path):
        return _merge_animated_overlay_on_image(
            main_img_path, overlay_img_path, str(Path(output_path).with_suffix('.mp4')))

    try:
        # Apply EXIF orientation before compositing so both images
        # are in correct display orientation (prevents landscape/portrait mismatch)
        main_raw = PILImage.open(main_img_path)
        main_raw = PILImageOps.exif_transpose(main_raw) or main_raw
        main = main_raw.convert('RGBA')

        overlay_raw = PILImage.open(overlay_img_path)
        overlay_raw = PILImageOps.exif_transpose(overlay_raw) or overlay_raw
        overlay = overlay_raw.convert('RGBA')

        if overlay.size != main.size:
            overlay = overlay.resize(main.size, PILImage.LANCZOS)

        merged = PILImage.alpha_composite(main, overlay)
        ext = Path(output_path).suffix.lower()
        if ext in ['.jpg', '.jpeg']:
            bg = PILImage.new('RGB', merged.size, (255, 255, 255))
            bg.paste(merged, mask=merged.split()[3])
            bg.save(output_path, quality=95)
        else:
            merged.save(output_path)

        return True, output_path
    except Exception as e:
        logging.error(f"Error merging images: {e}", exc_info=True)
        return False, str(e)


def merge_video_overlay(main_video_path, overlay_image_path, output_path):
    """Overlay an image (caption) on top of a video using ffmpeg.
    
    CRITICAL FIX: Uses loop filter to repeat the overlay image for the entire video duration.
    Without this, ffmpeg takes the duration of the shortest input (1 second for a static image),
    resulting in a 1-second output video.
    
    Returns (True, output_path) on success or (False, error_message).
    """
    normalized_overlay = None
    anim_dir = None
    try:
        if shutil.which('ffmpeg') is None:
            logging.warning("ffmpeg not found; cannot merge video overlay")
            return False, "ffmpeg not found"

        reason = unsupported_overlay_reason(overlay_image_path)
        if reason:
            logging.warning(f"Skipping overlay {overlay_image_path}: {reason}")
            return False, reason

        # Normalize overlay image to proper PNG format using Pillow
        # This handles WebP, JPEG, and other formats that may have wrong extensions
        # or cause issues with ffmpeg's -loop flag
        # input args that feed the overlay into ffmpeg; animated overlays loop
        # as a frame sequence / video instead of being flattened to one frame
        overlay_input_args = None
        if is_animated_overlay(overlay_image_path):
            if str(overlay_image_path).lower().endswith(_VIDEO_OVERLAY_EXTS):
                overlay_to_use = str(overlay_image_path)
                overlay_input_args = ['-stream_loop', '-1', '-i', overlay_to_use]
            else:
                try:
                    anim_dir = Path(tempfile.mkdtemp(prefix="anim_overlay_"))
                    pattern, _cycle = _export_overlay_cycle(overlay_image_path, anim_dir)
                    overlay_to_use = pattern
                    overlay_input_args = ['-stream_loop', '-1', '-framerate',
                                          str(OVERLAY_FPS), '-i', pattern]
                except Exception as anim_error:
                    logging.warning(f"Could not expand animated overlay, using first frame: {anim_error}")
                    if anim_dir:
                        shutil.rmtree(anim_dir, ignore_errors=True)
                        anim_dir = None

        if overlay_input_args is not None:
            pass
        elif HAS_PIL:
            try:
                logging.debug(f"Normalizing overlay image format: {overlay_image_path}")
                img = PILImage.open(overlay_image_path)
                # Create a temporary PNG file in the same directory
                temp_dir = Path(overlay_image_path).parent
                normalized_overlay = temp_dir / f"{Path(overlay_image_path).stem}_normalized.png"
                img.save(normalized_overlay, format='PNG')
                logging.debug(f"Normalized overlay saved to: {normalized_overlay}")
                # Use the normalized image for ffmpeg
                overlay_to_use = str(normalized_overlay)
            except Exception as normalize_error:
                logging.warning(f"Could not normalize overlay image, using original: {normalize_error}")
                overlay_to_use = str(overlay_image_path)
        else:
            logging.debug("Pillow not available, using original overlay image")
            overlay_to_use = str(overlay_image_path)

        # First, get the duration of the main video to know how long to loop the overlay
        try:
            probe_cmd = [
                'ffprobe', '-v', 'error',
                '-show_entries', 'format=duration',
                '-of', 'default=noprint_wrappers=1:nokey=1',
                str(main_video_path)
            ]
            probe_result = subprocess.run(
                probe_cmd, capture_output=True, text=True, 
                timeout=10, creationflags=CREATE_NO_WINDOW, env=clean_subprocess_env()
            )
            video_duration = float(probe_result.stdout.strip())
            logging.info(f"Main video duration: {video_duration} seconds")
        except Exception as probe_error:
            logging.warning(f"Could not determine video duration, using default loop: {probe_error}")
            video_duration = None

        # Build ffmpeg command with proper overlay scaling
        # ffmpeg auto-rotates videos based on metadata by default (-autorotate is on),
        # so the video frames entering the filter graph are already in correct orientation.
        # We only need to scale the overlay image to match the (auto-rotated) video dimensions,
        # then overlay it on top.
        # Using -loop 1 on the image input to loop it, and shortest=1 to end with video.
        cmd = [
            'ffmpeg', '-y',
            *(overlay_input_args or ['-loop', '1', '-i', overlay_to_use]),
            '-i', str(main_video_path),
            '-filter_complex', 
            '[0:v][1:v]scale2ref[overlay_scaled][video];[video][overlay_scaled]overlay=0:0:shortest=1[outv]',
            '-map', '[outv]',
            '-map', '1:a?',  # Copy audio from main video if it exists
            '-c:a', 'copy',
            '-c:v', 'libx264', '-crf', '18', '-preset', 'veryfast',
            *video_utils.mp4_output_args(output_path),
            str(output_path)
        ]

        logging.info(f"Running ffmpeg to merge video overlay: {' '.join(cmd)}")
        logging.info(f"Input video: {main_video_path}")
        logging.info(f"Overlay image: {overlay_image_path} (normalized: {overlay_to_use})")
        logging.info(f"Output path: {output_path}")
        
        # The timeout must cover the whole run: a stalled ffmpeg (e.g. an
        # undecodable looping overlay, issue #17) never closes stderr, so a
        # blocking read loop would hang the whole job forever.
        timeout = _MERGE_TIMEOUT_MIN_SECONDS
        if video_duration:
            timeout = max(timeout, int(video_duration * 10))
        try:
            returncode, stderr_text = _run_ffmpeg(cmd, timeout=timeout)
        except subprocess.TimeoutExpired:
            logging.error(f"ffmpeg overlay merge timed out after {timeout} seconds")
            if os.path.exists(output_path):
                try:
                    os.remove(output_path)
                except OSError:
                    pass
            return False, "ffmpeg timeout"

        if returncode != 0:
            logging.error(f"ffmpeg overlay merge failed with return code {returncode}")
            logging.error(f"ffmpeg stderr: {stderr_text}")
            return False, stderr_text

        # Verify output exists and has reasonable size
        if os.path.exists(output_path):
            output_size = os.path.getsize(output_path)
            logging.info(f"Merged video created: {output_path} ({output_size} bytes)")
            
            if output_size > 1000:
                # Additional verification: check duration of output video
                try:
                    verify_cmd = [
                        'ffprobe', '-v', 'error',
                        '-show_entries', 'format=duration',
                        '-of', 'default=noprint_wrappers=1:nokey=1',
                        str(output_path)
                    ]
                    verify_result = subprocess.run(
                        verify_cmd, capture_output=True, text=True,
                        timeout=10, creationflags=CREATE_NO_WINDOW, env=clean_subprocess_env()
                    )
                    output_duration = float(verify_result.stdout.strip())
                    logging.info(f"Output video duration: {output_duration} seconds")
                    
                    if video_duration and output_duration < (video_duration * 0.9):
                        logging.warning(
                            f"Output duration ({output_duration}s) is significantly shorter "
                            f"than input ({video_duration}s) - possible merge issue"
                        )
                except Exception as verify_error:
                    logging.debug(f"Could not verify output duration: {verify_error}")
                
                return True, str(output_path)
            else:
                logging.error(f"Output file too small: {output_size} bytes")
                return False, f"ffmpeg produced file that is too small ({output_size} bytes)"
        else:
            logging.error("ffmpeg did not produce output file")
            return False, "ffmpeg did not produce output file"
            
    except Exception as e:
        logging.error(f"Error merging video overlay: {e}", exc_info=True)
        return False, str(e)
    finally:
        if anim_dir:
            shutil.rmtree(anim_dir, ignore_errors=True)
        # Clean up normalized overlay file if it was created
        if normalized_overlay and os.path.exists(normalized_overlay):
            try:
                os.remove(normalized_overlay)
                logging.debug(f"Cleaned up normalized overlay: {normalized_overlay}")
            except Exception as cleanup_error:
                logging.debug(f"Could not remove normalized overlay: {cleanup_error}")


def probe_duration(path):
    """Container duration in seconds via ffprobe, or None if unknown."""
    if shutil.which('ffprobe') is None:
        return None
    try:
        probe = subprocess.run(
            ['ffprobe', '-v', 'error', '-show_entries', 'format=duration',
             '-of', 'default=nw=1:nk=1', str(path)],
            capture_output=True, text=True, timeout=15,
            creationflags=CREATE_NO_WINDOW, env=clean_subprocess_env(),
        )
        return float(probe.stdout.strip())
    except Exception:
        return None


_CONCAT_KEYS = ('video_codec', 'profile', 'pix_fmt', 'width', 'height',
                'audio_codec', 'sample_rate', 'channels')


def _video_timescale(path):
    """Video track timescale (time_base denominator), or None if unknown."""
    try:
        probe = subprocess.run(
            ['ffprobe', '-v', 'error', '-select_streams', 'v:0',
             '-show_entries', 'stream=time_base', '-of', 'default=nw=1:nk=1', str(path)],
            capture_output=True, text=True, timeout=15,
            creationflags=CREATE_NO_WINDOW, env=clean_subprocess_env(),
        )
        return int(probe.stdout.strip().split('/')[1])
    except Exception:
        return None


# Joined length may differ from the sum of its segments by container padding
# and audio priming, but never by more than this.
_CONCAT_DURATION_SLACK = 1.0


def _concat_stream_copy(input_paths, output_path):
    """Join segments with the concat demuxer (-c copy) when params match.

    The concat demuxer keeps the first segment's video timescale and does not
    rescale the others. Segments re-encoded separately (e.g. one had an
    overlay burned in) can carry different timescales (1/15360 vs 1/30000),
    which stretched the joined video to ~2x with the audio out of sync. Such
    segments are remuxed to a common timescale first, and the result's length
    is checked against the segments' so a bad join falls back to re-encoding.
    """
    infos = [video_utils.probe_video_codecs(p) for p in input_paths]
    first = tuple(infos[0].get(k) for k in _CONCAT_KEYS)
    if not first[0]:
        return False, "could not probe segments"
    if any(tuple(i.get(k) for k in _CONCAT_KEYS) != first for i in infos[1:]):
        return False, "segment codec parameters differ"

    durations = [probe_duration(p) for p in input_paths]
    if any(d is None for d in durations):
        return False, "could not probe segment durations"

    temp_dir = tempfile.mkdtemp(prefix='concat_')
    try:
        timescales = [_video_timescale(p) for p in input_paths]
        if None in timescales:
            return False, "could not probe segment timescales"
        target_ts = timescales[0]
        sources = []
        for i, (p, ts) in enumerate(zip(input_paths, timescales)):
            if ts == target_ts:
                sources.append(str(p))
                continue
            fixed = os.path.join(temp_dir, f"seg{i}.mp4")
            rc, err = _run_ffmpeg(['ffmpeg', '-y', '-i', str(p), '-map', '0', '-c', 'copy',
                                   '-video_track_timescale', str(target_ts), fixed])
            if rc != 0:
                return False, "could not align segment timescales"
            sources.append(fixed)

        list_path = os.path.join(temp_dir, 'list.txt')
        with open(list_path, 'w', encoding='utf-8') as fh:
            for p in sources:
                safe = os.path.abspath(p).replace('\\', '/').replace("'", "'\\''")
                fh.write(f"file '{safe}'\n")
        cmd = ['ffmpeg', '-y', '-f', 'concat', '-safe', '0', '-i', list_path,
               '-map', '0:v:0', '-map', '0:a?', '-c', 'copy',
               *video_utils.mp4_output_args(output_path), str(output_path)]
        rc, err = _run_ffmpeg(cmd, timeout=max(300, 60 * len(input_paths)))
        if rc != 0:
            lines = (err or '').strip().splitlines()
            return False, lines[-1] if lines else 'ffmpeg failed'
        if not os.path.exists(output_path) or os.path.getsize(output_path) < 1000:
            return False, "output too small"
        joined = probe_duration(output_path)
        expected = sum(durations)
        if joined is None or abs(joined - expected) > _CONCAT_DURATION_SLACK:
            try:
                os.remove(output_path)
            except OSError:
                pass
            return False, f"joined length {joined}s does not match segments' {expected:.1f}s"
        return True, str(output_path)
    except Exception as e:
        return False, str(e)
    finally:
        shutil.rmtree(temp_dir, ignore_errors=True)


def concat_video_segments(input_paths, output_path):
    """Concatenate multiple video files into one using ffmpeg.

    Snapchat caps a single snap at ~10s; longer recordings land in the export
    as a sequence of contiguous segments (issues #47, #53). After per-segment
    overlay merging, this joins the segments back into the original recording.

    When every segment shares the same codec parameters the concat demuxer
    joins them with stream copy - no re-encode (issue #14). Otherwise it
    falls back to the filter_complex concat filter, which tolerates mismatched
    params or a segment missing audio but has to re-encode.
    Returns (True, output_path) on success, (False, error_message) otherwise.
    """
    if shutil.which('ffmpeg') is None or shutil.which('ffprobe') is None:
        return False, "ffmpeg/ffprobe not found"
    if len(input_paths) < 2:
        return False, "need at least two segments to concat"

    ok, result = _concat_stream_copy(input_paths, output_path)
    if ok:
        return ok, result
    logging.info(f"Lossless concat not possible ({result}); re-encoding segments")

    try:
        segments_have_audio = []
        for p in input_paths:
            try:
                probe = subprocess.run(
                    ['ffprobe', '-v', 'error', '-select_streams', 'a',
                     '-show_entries', 'stream=codec_type',
                     '-of', 'default=nw=1:nk=1', str(p)],
                    capture_output=True, text=True, timeout=10,
                    creationflags=CREATE_NO_WINDOW, env=clean_subprocess_env(),
                )
                segments_have_audio.append('audio' in probe.stdout)
            except Exception:
                segments_have_audio.append(False)

        all_have_audio = all(segments_have_audio)

        cmd = ['ffmpeg', '-y']
        for p in input_paths:
            cmd.extend(['-i', str(p)])

        n = len(input_paths)
        if all_have_audio:
            filter_parts = ''.join(f'[{i}:v:0][{i}:a:0]' for i in range(n))
            filter_complex = f'{filter_parts}concat=n={n}:v=1:a=1[outv][outa]'
            cmd.extend([
                '-filter_complex', filter_complex,
                '-map', '[outv]', '-map', '[outa]',
                '-c:v', 'libx264', '-crf', '18', '-preset', 'veryfast',
                '-c:a', 'aac', '-b:a', '192k',
                *video_utils.mp4_output_args(output_path),
                str(output_path),
            ])
        else:
            filter_parts = ''.join(f'[{i}:v:0]' for i in range(n))
            filter_complex = f'{filter_parts}concat=n={n}:v=1:a=0[outv]'
            cmd.extend([
                '-filter_complex', filter_complex,
                '-map', '[outv]',
                '-c:v', 'libx264', '-crf', '18', '-preset', 'veryfast',
                *video_utils.mp4_output_args(output_path),
                str(output_path),
            ])

        timeout = max(300, 60 * n)
        proc = subprocess.run(
            cmd, capture_output=True, text=True, timeout=timeout,
            creationflags=CREATE_NO_WINDOW, env=clean_subprocess_env(),
        )
        if proc.returncode != 0:
            logging.error(f"ffmpeg concat failed: {proc.stderr[-500:]}")
            return False, proc.stderr.splitlines()[-1] if proc.stderr else 'ffmpeg failed'

        if not os.path.exists(output_path) or os.path.getsize(output_path) < 1000:
            return False, "output too small"
        return True, str(output_path)

    except subprocess.TimeoutExpired:
        return False, "ffmpeg concat timed out"
    except Exception as e:
        logging.error(f"concat_video_segments error: {e}", exc_info=True)
        return False, str(e)


def process_zip_overlay(zip_path, output_dir, date_obj=None):
    """Process ZIP files containing main and overlay media pairs.
    
    Snapchat exports videos with caption overlays as ZIP files containing:
    - A '-main' file (the original video/image)
    - An '-overlay' file (the caption/sticker overlay)
    
    This function merges these pairs into a single output file.
    
    Args:
        zip_path: Path to the ZIP file
        output_dir: Directory to save merged outputs
        date_obj: Optional datetime object for file naming and metadata
        
    Returns:
        List of merged file paths
    """
    merged_files = []
    temp_dir = None
    try:
        logging.info(f"Processing ZIP for overlays: {zip_path}")
        logging.info(f"Output directory: {output_dir}")
        temp_dir = Path(tempfile.mkdtemp(prefix="zip_extract_"))
        logging.info(f"Temporary extraction directory: {temp_dir}")

        with zipfile.ZipFile(zip_path, 'r') as z:
            namelist = [n for n in z.namelist()
                        if not n.endswith('/') and not is_macos_metadata(n)]
            logging.info(f"ZIP contains {len(namelist)} files: {namelist}")
            for member in namelist:
                z.extract(member, temp_dir)

            pattern_main = re.compile(r'(?P<base>.+)-main(?P<ext>\.[^.]+)$', re.IGNORECASE)
            pattern_overlay = re.compile(r'(?P<base>.+)-overlay(?P<ext>\.[^.]+)$', re.IGNORECASE)

            pairs = {}
            for member_name in namelist:
                m_main = pattern_main.search(member_name)
                m_overlay = pattern_overlay.search(member_name)
                if m_main:
                    base = m_main.group('base')
                    if base not in pairs:
                        pairs[base] = {}
                    pairs[base]['main'] = member_name
                elif m_overlay:
                    base = m_overlay.group('base')
                    if base not in pairs:
                        pairs[base] = {}
                    pairs[base]['overlay'] = member_name

        for base, files in pairs.items():
            main_file = files.get('main')
            overlay_file = files.get('overlay')
            if not main_file or not overlay_file:
                logging.warning(f"Incomplete pair for base '{base}': main={main_file}, overlay={overlay_file}")
                continue

            main_path = temp_dir / main_file
            overlay_path = temp_dir / overlay_file
            ext = Path(main_file).suffix.lower()
            is_video = ext in ['.mp4', '.mov', '.m4v', '.avi', '.mkv']
            output_name = Path(main_file).name.replace('-main', '-merged')
            output_path = Path(output_dir) / output_name

            logging.info(f"Processing pair '{base}': main={main_file}, overlay={overlay_file}")
            logging.info(f"Media type: {'video' if is_video else 'image'}")
            logging.info(f"Output will be: {output_path}")

            if is_video:
                logging.info(f"Starting video overlay merge for: {base}")
                success, result = merge_video_overlay(str(main_path), str(overlay_path), str(output_path))
                if success:
                    logging.info(f"Video overlay merge successful for: {base}")
                    try:
                        if date_obj:
                            ts = date_obj
                        else:
                            try:
                                ts = datetime.fromtimestamp(main_path.stat().st_mtime)
                            except Exception:
                                ts = datetime.now()
                        date_name = ts.strftime("%Y%m%d_%H%M%S")
                        new_name = f"{date_name}{output_path.suffix}"
                        new_path = Path(output_dir) / new_name

                        count = 1
                        while new_path.exists():
                            new_path = Path(output_dir) / f"{date_name}_{count}{output_path.suffix}"
                            count += 1

                        os.rename(output_path, new_path)
                        merged_files.append(str(new_path))

                        try:
                            if main_path.exists():
                                main_path.unlink()
                            if overlay_path.exists():
                                overlay_path.unlink()
                        except Exception:
                            pass

                    except Exception as rename_err:
                        logging.warning(f"Merged but could not rename video {base}: {rename_err}")
                        merged_files.append(str(output_path))
                else:
                    logging.warning(f"Failed to merge video {base}: {result}")
            else:
                success, result = merge_images(str(main_path), str(overlay_path), str(output_path))
                if success:
                    # animated overlay turns the photo into an .mp4
                    output_path = Path(result)
                    try:
                        if date_obj:
                            ts = date_obj
                        else:
                            try:
                                ts = datetime.fromtimestamp(main_path.stat().st_mtime)
                            except Exception:
                                ts = datetime.now()
                        date_name = ts.strftime("%Y%m%d_%H%M%S")
                        new_name = f"{date_name}{output_path.suffix}"
                        new_path = Path(output_dir) / new_name

                        count = 1
                        while new_path.exists():
                            new_path = Path(output_dir) / f"{date_name}_{count}{output_path.suffix}"
                            count += 1

                        os.rename(output_path, new_path)
                        merged_files.append(str(new_path))

                        try:
                            if main_path.exists():
                                main_path.unlink()
                            if overlay_path.exists():
                                overlay_path.unlink()
                        except Exception:
                            pass

                    except Exception as rename_err:
                        logging.warning(f"Merged but could not rename image {base}: {rename_err}")
                        merged_files.append(str(output_path))
                else:
                    logging.warning(f"Failed to merge image {base}: {result}")

        return merged_files

    except Exception as e:
        logging.error(f"Error processing ZIP overlays: {e}", exc_info=True)
        return []
    finally:
        if temp_dir and temp_dir.exists():
            try:
                shutil.rmtree(temp_dir)
            except Exception as cleanup_error:
                logging.debug(f"Could not clean up temp directory: {cleanup_error}")