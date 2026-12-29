import logging
import os
import shutil
import subprocess
import time
import sys
from pathlib import Path
from datetime import datetime
from fractions import Fraction

from fs_utils import copy_file
from subprocess_env import clean_subprocess_env

# Windows-specific subprocess flag to prevent command windows from popping up
CREATE_NO_WINDOW = 0x08000000 if sys.platform == 'win32' else 0

# Optional libs
HAS_MUTAGEN = False
try:
    from mutagen.mp4 import MP4
    HAS_MUTAGEN = True
except Exception:
    HAS_MUTAGEN = False

HAS_PYAV = False
try:
    import av
    HAS_PYAV = True
except Exception:
    HAS_PYAV = False

HAS_VLC = False
try:
    import vlc
    HAS_VLC = True
except Exception:
    HAS_VLC = False

# PIL for frame rotation during video conversion
HAS_PIL = False
try:
    from PIL import Image as PILImage
    HAS_PIL = True
except Exception:
    HAS_PIL = False


def _apply_icloud_compatible_profile(codec_context):
    """Force H.264 output to iCloud/Apple Photos-compatible tagging.

    Snapchat memory exports are sometimes tagged with a High profile plus
    full-range ("pc") color and non-standard color primaries/transfer
    (e.g. bt470bg). Re-encoding without normalizing these leaves the same
    tags on the output, and the iCloud Photos web uploader rejects such
    files with "The file type of this item is not supported" even though
    the codec itself is H.264. Forcing Main profile, level 4.0, and
    standard bt709/tv-range tagging matches what iPhone-captured video
    looks like and is accepted by iCloud. This does not alter pixel data,
    only the color metadata written into the bitstream/container.
    """
    try:
        codec_context.profile = 'Main'
    except Exception:
        pass
    try:
        codec_context.options = dict(codec_context.options or {}, level='40')
    except Exception:
        pass
    try:
        codec_context.color_range = 1       # MPEG / "tv" range
        codec_context.color_primaries = 1   # bt709
        codec_context.color_trc = 1         # bt709
        codec_context.colorspace = 1        # bt709
    except Exception:
        pass


def sanitize_path(path):
    """Sanitize file path by stripping trailing invalid characters and normalizing.
    
    Fixes issues where paths may have trailing braces, spaces, or other invalid chars.
    
    Args:
        path: Input path (str or Path)
        
    Returns:
        Path object with sanitized absolute path
    """
    if path is None:
        return None
    
    path_str = str(path).strip()
    # Strip common trailing invalid characters
    path_str = path_str.rstrip('{}\t ')
    
    # Convert to Path and resolve to absolute
    return Path(path_str).resolve()


def _get_video_rotation(file_path):
    """Detect rotation metadata from a video file.
    
    Snapchat videos are often stored in landscape resolution with a rotation
    metadata tag that tells players to display them in portrait. When re-encoding,
    this rotation must be applied to the frames to preserve correct orientation.
    
    Returns:
        int: Clockwise rotation in degrees (0, 90, 180, 270) needed to display
             the video frames correctly. 0 means no rotation needed.
    """
    rotation = 0
    
    # Try ffprobe first (most reliable)
    if check_ffmpeg():
        try:
            import json as _json
            cmd = [
                'ffprobe', '-v', 'error', '-select_streams', 'v:0',
                '-show_entries', 'stream_tags=rotate:stream_side_data_list',
                '-of', 'json', str(file_path)
            ]
            result = subprocess.run(cmd, capture_output=True, text=True, timeout=10, creationflags=CREATE_NO_WINDOW, env=clean_subprocess_env())
            if result.returncode == 0 and result.stdout.strip():
                data = _json.loads(result.stdout)
                streams = data.get('streams', [])
                if streams:
                    tags = streams[0].get('tags', {})
                    if 'rotate' in tags:
                        # The 'rotate' tag directly gives the CW rotation needed
                        rotation = int(tags['rotate'])
                    
                    # Only fall back to Display Matrix if 'rotate' tag was not found.
                    # IMPORTANT: The Display Matrix 'rotation' value has the OPPOSITE
                    # sign convention from the 'rotate' tag.  rotate=90 (CW) corresponds
                    # to Display Matrix rotation=-90.  We negate the display matrix value
                    # to obtain the clockwise rotation needed.
                    # (Newer ffmpeg versions drop the 'rotate' tag entirely, so this
                    # fallback is essential for those builds.)
                    if rotation == 0:
                        side_data = streams[0].get('side_data_list', [])
                        for sd in side_data:
                            if sd.get('side_data_type') == 'Display Matrix' and 'rotation' in sd:
                                rotation = -int(float(sd['rotation']))
                                logging.debug(f"Using Display Matrix rotation (negated): {rotation}° for {file_path}")
        except Exception as e:
            logging.debug(f"Could not detect rotation via ffprobe: {e}")
    
    # Try PyAV metadata fallback
    if rotation == 0 and HAS_PYAV:
        try:
            container = av.open(str(file_path))
            vstream = container.streams.video[0]
            # Check stream metadata for rotate tag
            if hasattr(vstream, 'metadata') and vstream.metadata:
                rotate_val = vstream.metadata.get('rotate', '0')
                rotation = int(rotate_val)
            container.close()
        except Exception as e:
            logging.debug(f"Could not detect rotation via PyAV: {e}")
    
    # Normalize to 0-359 range, handle negative values
    rotation = rotation % 360
    if rotation < 0:
        rotation += 360
    
    logging.debug(f"Detected rotation for {file_path}: {rotation}°")
    return rotation


def check_ffmpeg():
    import shutil
    # A portable build previously fetched by the "Download for me" button
    # lives in a per-user app dir that is not on PATH — add it back first.
    try:
        import tool_installer
        tool_installer.ensure_on_path()
    except Exception:
        pass
    if shutil.which('ffmpeg'):
        return True
    # GUI apps on macOS are launched by LaunchServices/Finder, not a login shell,
    # so they get a minimal default PATH that excludes Homebrew's install dirs
    # (/opt/homebrew/bin on Apple Silicon, /usr/local/bin on Intel). ffmpeg can
    # be installed and working fine in Terminal yet invisible to shutil.which
    # here. Check the common install locations directly and, if found, patch
    # this process's PATH so the bare 'ffmpeg'/'ffprobe' calls below resolve.
    if sys.platform == 'darwin':
        candidate_dirs = ['/opt/homebrew/bin', '/usr/local/bin', '/opt/local/bin']
    elif sys.platform.startswith('linux'):
        candidate_dirs = ['/usr/local/bin', '/snap/bin', '/var/lib/flatpak/exports/bin']
    else:
        candidate_dirs = []
    for d in candidate_dirs:
        if os.path.exists(os.path.join(d, 'ffmpeg')):
            os.environ['PATH'] = d + os.pathsep + os.environ.get('PATH', '')
            return True
    return False


def check_vlc():
    return HAS_VLC


# ---------------------------------------------------------------------------
# Non-destructive video policy (issue #14)
#
# Re-encoding a lossy video is a permanent generational loss, so the pipeline
# only transcodes when it has to:
#   * HEVC (and any non-H.264 codec) -> transcode to H.264 (HEVC can be kept
#     as-is when transcode_hevc is off).
#   * H.264 -> lossless remux (stream copy), unless the user opted into the
#     iCloud-compatible re-encode and the stream is High profile / full range.
#   * Audio is always stream-copied when the source is AAC/MP3/ALAC.
# ---------------------------------------------------------------------------

VIDEO_POLICY = {
    # Re-encode H.264 that iCloud Photos' web uploader rejects (High profile,
    # full-range colour). Off by default: it costs one lossy generation.
    "icloud_compatible": False,
    # Transcode HEVC/H.265 to H.264 for wider player support.
    "transcode_hevc": True,
}

_MP4_COPYABLE_AUDIO = {"aac", "mp3", "alac"}
_ICLOUD_OK_PROFILES = {"baseline", "constrained baseline", "main"}


def set_video_policy(icloud_compatible=None, transcode_hevc=None):
    """Update the module-wide transcode policy (called from the GUI)."""
    if icloud_compatible is not None:
        VIDEO_POLICY["icloud_compatible"] = bool(icloud_compatible)
    if transcode_hevc is not None:
        VIDEO_POLICY["transcode_hevc"] = bool(transcode_hevc)


def mp4_output_args(output_path):
    """Container flags every MP4/MOV output should carry.

    +faststart moves the moov atom to the front so files stream / preview
    immediately. -f mp4 is only forced for .mp4/.m4v so a .mov keeps its
    QuickTime muxer.
    """
    args = ['-movflags', '+faststart']
    if Path(str(output_path)).suffix.lower() in ('.mp4', '.m4v'):
        args += ['-f', 'mp4']
    return args


def audio_codec_args(audio_codec):
    """Copy audio when the MP4 container can hold it, otherwise AAC."""
    if not audio_codec or (audio_codec or '').lower() in _MP4_COPYABLE_AUDIO:
        return ['-c:a', 'copy']
    return ['-c:a', 'aac', '-b:a', '192k']


def probe_video_codecs(file_path):
    """Return codec details for the first video/audio streams.

    Keys: video_codec, audio_codec, profile, pix_fmt, color_range, width,
    height. Values are lowercase strings (or None). Uses ffprobe, falling
    back to PyAV.
    """
    info = {'video_codec': None, 'audio_codec': None, 'profile': None,
            'pix_fmt': None, 'color_range': None, 'width': None, 'height': None,
            'sample_rate': None, 'channels': None}

    def _low(v):
        return str(v).lower() if v not in (None, '', 'unknown') else None

    if check_ffmpeg() and shutil.which('ffprobe'):
        try:
            import json
            proc = subprocess.run(
                ['ffprobe', '-v', 'error', '-show_entries',
                 'stream=codec_type,codec_name,profile,pix_fmt,color_range,'
                 'width,height,sample_rate,channels',
                 '-of', 'json', str(file_path)],
                capture_output=True, text=True, timeout=15,
                creationflags=CREATE_NO_WINDOW, env=clean_subprocess_env())
            if proc.returncode == 0:
                for s in json.loads(proc.stdout or '{}').get('streams', []):
                    if s.get('codec_type') == 'video' and info['video_codec'] is None:
                        info['video_codec'] = _low(s.get('codec_name'))
                        info['profile'] = _low(s.get('profile'))
                        info['pix_fmt'] = _low(s.get('pix_fmt'))
                        info['color_range'] = _low(s.get('color_range'))
                        info['width'] = s.get('width')
                        info['height'] = s.get('height')
                    elif s.get('codec_type') == 'audio' and info['audio_codec'] is None:
                        info['audio_codec'] = _low(s.get('codec_name'))
                        info['sample_rate'] = s.get('sample_rate')
                        info['channels'] = s.get('channels')
                if info['video_codec']:
                    return info
        except Exception as e:
            logging.debug(f"ffprobe codec probe failed for {file_path}: {e}")

    if HAS_PYAV:
        try:
            with av.open(str(file_path)) as c:
                if c.streams.video:
                    vs = c.streams.video[0]
                    cc = vs.codec_context
                    info['video_codec'] = _low(cc.name)
                    info['profile'] = _low(getattr(cc, 'profile', None))
                    pf = getattr(cc, 'pix_fmt', None)
                    if not pf and getattr(vs, 'format', None) is not None:
                        pf = vs.format.name
                    info['pix_fmt'] = _low(pf)
                    cr = getattr(cc, 'color_range', None)
                    info['color_range'] = {1: 'tv', 2: 'pc'}.get(cr, _low(cr))
                    info['width'], info['height'] = vs.width, vs.height
                if c.streams.audio:
                    a = c.streams.audio[0]
                    info['audio_codec'] = _low(a.codec_context.name)
                    info['sample_rate'] = getattr(a, 'rate', None)
                    info['channels'] = getattr(a, 'channels', None)
        except Exception as e:
            logging.debug(f"PyAV codec probe failed for {file_path}: {e}")
    return info


def decide_video_action(info, icloud_compatible=None, transcode_hevc=None):
    """Return 'transcode', 'remux', or 'unknown' for probed codec info."""
    if icloud_compatible is None:
        icloud_compatible = VIDEO_POLICY["icloud_compatible"]
    if transcode_hevc is None:
        transcode_hevc = VIDEO_POLICY["transcode_hevc"]

    vcodec = (info or {}).get('video_codec')
    if not vcodec:
        return 'unknown'
    if vcodec in ('hevc', 'h265'):
        return 'transcode' if transcode_hevc else 'remux'
    if vcodec not in ('h264', 'avc', 'avc1'):
        return 'transcode'
    if icloud_compatible:
        profile = info.get('profile') or ''
        pix_fmt = info.get('pix_fmt') or ''
        full_range = info.get('color_range') == 'pc' or pix_fmt.startswith('yuvj')
        if profile not in _ICLOUD_OK_PROFILES or full_range or (pix_fmt and pix_fmt not in ('yuv420p', 'yuvj420p')):
            return 'transcode'
    return 'remux'


def remux_video(input_path, output_path):
    """Losslessly rewrite the container: stream copy, +faststart.

    Rotation (display matrix) and the original bitstreams are kept untouched.
    Without ffmpeg the file is copied byte-for-byte instead.
    Returns (success, output_path or error).
    """
    input_path = Path(str(input_path))
    output_path = Path(str(output_path))
    temp_output = output_path.parent / f"{output_path.stem}.remux_temp{output_path.suffix}"
    try:
        if check_ffmpeg():
            cmd = ['ffmpeg', '-y', '-i', str(input_path),
                   '-map', '0', '-c', 'copy', '-map_metadata', '0',
                   *mp4_output_args(output_path), str(temp_output)]
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=300,
                                  creationflags=CREATE_NO_WINDOW, env=clean_subprocess_env())
            if proc.returncode != 0 or not temp_output.exists() or temp_output.stat().st_size < 1000:
                # Some odd data streams can't go into MP4; retry with A/V only.
                cmd = ['ffmpeg', '-y', '-i', str(input_path),
                       '-map', '0:v:0', '-map', '0:a?', '-c', 'copy', '-map_metadata', '0',
                       *mp4_output_args(output_path), str(temp_output)]
                proc = subprocess.run(cmd, capture_output=True, text=True, timeout=300,
                                      creationflags=CREATE_NO_WINDOW, env=clean_subprocess_env())
            if proc.returncode != 0 or not temp_output.exists() or temp_output.stat().st_size < 1000:
                raise RuntimeError(f"ffmpeg remux failed: {(proc.stderr or '')[-300:]}")
            os.replace(str(temp_output), str(output_path))
        elif input_path.resolve() != output_path.resolve():
            copy_file(str(input_path), str(output_path))
        logging.info(f"Remuxed without re-encoding: {output_path}")
        return True, output_path
    except Exception as e:
        logging.warning(f"Remux failed for {input_path}: {e}")
        if temp_output.exists():
            try:
                temp_output.unlink()
            except Exception:
                pass
        # Fallback: a plain copy is still lossless.
        try:
            if input_path.resolve() != output_path.resolve():
                copy_file(str(input_path), str(output_path))
            return True, output_path
        except Exception as copy_err:
            return False, str(copy_err)


def find_vlc_executable():
    if sys.platform == 'win32':
        vlc_paths = [
            r"C:\Program Files\VideoLAN\VLC\vlc.exe",
            r"C:\Program Files (x86)\VideoLAN\VLC\vlc.exe",
        ]
    elif sys.platform == 'darwin':
        vlc_paths = [
            "/Applications/VLC.app/Contents/MacOS/VLC",
            os.path.expanduser("~/Applications/VLC.app/Contents/MacOS/VLC"),
        ]
    else:
        vlc_paths = [
            "/usr/bin/vlc",
            "/usr/local/bin/vlc",
            "/snap/bin/vlc",
            "/var/lib/flatpak/exports/bin/org.videolan.VLC",
        ]
    vlc_in_path = shutil.which('vlc')
    if vlc_in_path:
        return vlc_in_path
    for p in vlc_paths:
        if os.path.exists(p):
            return p
    return None


def validate_video_file(file_path, min_duration=0.1, min_size=1000):
    """Validate video file using ffprobe or fallback to size check.
    
    Args:
        file_path: Path to video file
        min_duration: Minimum duration in seconds (default 0.1)
        min_size: Minimum file size in bytes (default 1000)
        
    Returns:
        Tuple of (is_valid: bool, info: dict)
        info contains: duration, has_video, has_audio, codec, error
    """
    file_path = sanitize_path(file_path)
    info = {
        'duration': None,
        'has_video': False,
        'has_audio': False,
        'codec': None,
        'error': None
    }
    
    # Basic checks
    if not file_path.exists():
        info['error'] = 'File does not exist'
        return False, info
    
    file_size = file_path.stat().st_size
    if file_size < min_size:
        info['error'] = f'File too small: {file_size} bytes'
        return False, info
    
    # Try ffprobe validation if available
    if check_ffmpeg():
        try:
            # Get format info (duration)
            cmd_format = [
                'ffprobe', '-v', 'error',
                '-show_entries', 'format=duration',
                '-of', 'default=noprint_wrappers=1:nokey=1',
                str(file_path)
            ]
            result = subprocess.run(cmd_format, capture_output=True, text=True, timeout=10, creationflags=CREATE_NO_WINDOW, env=clean_subprocess_env())
            if result.returncode == 0 and result.stdout.strip():
                try:
                    info['duration'] = float(result.stdout.strip())
                except ValueError:
                    pass
            
            # Get stream info
            cmd_streams = [
                'ffprobe', '-v', 'error',
                '-show_entries', 'stream=codec_type,codec_name',
                '-of', 'json',
                str(file_path)
            ]
            result = subprocess.run(cmd_streams, capture_output=True, text=True, timeout=10, creationflags=CREATE_NO_WINDOW, env=clean_subprocess_env())
            if result.returncode == 0:
                import json
                data = json.loads(result.stdout)
                for stream in data.get('streams', []):
                    codec_type = stream.get('codec_type')
                    if codec_type == 'video':
                        info['has_video'] = True
                        info['codec'] = stream.get('codec_name')
                    elif codec_type == 'audio':
                        info['has_audio'] = True
            
            # Validation logic
            if not info['has_video']:
                info['error'] = 'No video stream found'
                return False, info
            
            if info['duration'] is not None and info['duration'] < min_duration:
                info['error'] = f"Duration too short: {info['duration']}s"
                return False, info
            
            logging.debug(f"Video validation passed: {file_path} - duration={info['duration']}s, codec={info['codec']}")
            return True, info
            
        except subprocess.TimeoutExpired:
            logging.warning(f"ffprobe validation timed out for {file_path}")
        except Exception as e:
            logging.debug(f"ffprobe validation error: {e}")
    
    # Fallback: if ffprobe not available or failed, just check size
    logging.debug(f"Video validation (size-only): {file_path} - {file_size} bytes")
    return True, info


def convert_with_vlc(input_path, output_path=None):
    """Convert video using VLC (Python bindings or subprocess).
    
    Returns:
        Tuple of (success: bool, result: Path or error_message: str)
    """
    input_path = sanitize_path(input_path)
    
    if output_path is None:
        base = input_path.stem
        ext = input_path.suffix
        output_path = input_path.parent / f"{base}_converted{ext}"
    else:
        output_path = sanitize_path(output_path)

    if HAS_VLC:
        try:
            return convert_with_vlc_python(input_path, output_path)
        except Exception as e:
            logging.warning(f"python-vlc failed: {e}. Trying subprocess method...")

    return convert_with_vlc_subprocess(input_path, output_path)


def convert_with_vlc_python(input_path, output_path):
    """Convert video using VLC Python bindings.
    
    Returns:
        Tuple of (success: bool, result: Path or error_message: str)
    """
    input_path = sanitize_path(input_path)
    output_path = sanitize_path(output_path)
    
    try:
        logging.info(f"Converting with VLC (Python bindings): {input_path}")
        instance = vlc.Instance('--no-xlib')
        player = instance.media_player_new()
        media = instance.media_new(str(input_path))

        # Use forward slashes for VLC compatibility
        output_str = str(output_path).replace('\\', '/')
        transcode_options = (
            f"#transcode{{"
            f"vcodec=h264,venc=x264{{preset=medium,profile=main}}}}:"
            f"standard{{access=file,mux=mp4,dst={output_str}}}"
        )
        media.add_option(f":sout={transcode_options}")
        media.add_option(":sout-keep")
        player.set_media(media)
        player.play()

        timeout = 300
        start_time = time.time()
        while time.time() - start_time < timeout:
            state = player.get_state()
            if state == vlc.State.Ended:
                break
            elif state == vlc.State.Error:
                player.stop()
                return False, "VLC conversion error"
            time.sleep(0.5)
        else:
            player.stop()
            if output_path.exists():
                output_path.unlink()
            return False, "VLC conversion timed out"

        player.stop()
        player.release()
        media.release()

        if output_path.exists() and output_path.stat().st_size > 1000:
            logging.info(f"VLC Python conversion successful: {output_path}")
            return True, output_path
        else:
            if output_path.exists():
                output_path.unlink()
            return False, "VLC conversion failed"

    except Exception as e:
        logging.error(f"VLC Python conversion error: {e}", exc_info=True)
        if output_path.exists():
            try:
                output_path.unlink()
            except Exception:
                pass
        raise


def convert_with_vlc_subprocess(input_path, output_path):
    """Convert video using VLC subprocess with proper path sanitization.
    
    Returns:
        Tuple of (success: bool, result: Path or error_message: str)
    """
    vlc_path = find_vlc_executable()
    if not vlc_path:
        logging.error("VLC executable not found on system")
        return False, "VLC not installed"
    
    # Sanitize paths to prevent trailing brace issues
    input_path = sanitize_path(input_path)
    output_path = sanitize_path(output_path)
    
    # CRITICAL: Use quotes around path in --sout to prevent issues with special chars
    # Also escape the braces in the transcode options properly
    output_str = str(output_path).replace('\\', '/')  # VLC prefers forward slashes
    
    cmd = [
        vlc_path, "-I", "dummy", "--no-repeat", "--no-loop",
        str(input_path),
        "--sout",
        (f"#transcode{{vcodec=h264,venc=x264{{preset=medium,profile=main}}}}:"
         f"standard{{access=file,mux=mp4,dst={output_str}}}"),
        "vlc://quit"
    ]

    logging.debug(f"VLC command: {' '.join(cmd)}")
    logging.info(f"Converting with VLC subprocess: {input_path} -> {output_path}")
    
    try:
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=300, creationflags=CREATE_NO_WINDOW, env=clean_subprocess_env())
        
        # Log stderr for debugging
        if result.stderr:
            logging.debug(f"VLC stderr: {result.stderr[:500]}")
        
        if output_path.exists() and output_path.stat().st_size > 1000:
            logging.info(f"VLC subprocess conversion successful: {output_path}")
            return True, output_path
        else:
            if output_path.exists():
                output_path.unlink()
            logging.error(f"VLC subprocess conversion failed - output not created or too small")
            return False, "VLC subprocess conversion failed"
    except subprocess.TimeoutExpired:
        logging.error("VLC subprocess conversion timed out")
        if output_path.exists():
            try:
                output_path.unlink()
            except Exception:
                pass
        return False, "VLC subprocess timeout"
    except Exception as e:
        logging.error(f"VLC subprocess conversion error: {e}", exc_info=True)
        if output_path.exists():
            try:
                output_path.unlink()
            except Exception:
                pass
        return False, str(e)


def set_video_metadata(file_path, date_obj, latitude, longitude, timezone_offset=None):
    """Set video metadata using mutagen (MP4).
    
    Args:
        file_path: Path to the MP4 video file
        date_obj: datetime object with timezone info (local time)
        latitude: GPS latitude (or None)
        longitude: GPS longitude (or None)
        timezone_offset: Timezone offset string like '-05:00'
    """
    if not HAS_MUTAGEN:
        logging.debug("Skipping video metadata: mutagen not available")
        return False

    backup_path = f"{file_path}.backup"
    try:
        # Quick sanity check: file must exist and be reasonably sized
        if not os.path.exists(file_path):
            logging.error("Video file does not exist: %s", file_path)
            return False

        copy_file(file_path, backup_path)
        try:
            video = MP4(file_path)
            # Format with timezone offset for better app compatibility
            if timezone_offset:
                creation_time = date_obj.strftime("%Y-%m-%dT%H:%M:%S") + timezone_offset
            else:
                creation_time = date_obj.strftime("%Y-%m-%dT%H:%M:%SZ")
            video["\xa9day"] = creation_time
            try:
                video["\xa9ART"] = date_obj.strftime("%Y")
            except Exception:
                pass

            # CRITICAL for iCloud/Apple Photos: Set Apple-specific creation date
            # iCloud reads 'com.apple.quicktime.creationdate' for the "date taken"
            # Without this, iCloud may show videos with wrong dates (e.g., 01/08/1970)
            try:
                from mutagen.mp4 import MP4FreeForm, AtomDataType
                video["----:com.apple.quicktime:creationdate"] = [
                    MP4FreeForm(creation_time.encode('utf-8'), dataformat=AtomDataType.UTF8)
                ]
                logging.debug(f"Set Apple QuickTime creationdate: {creation_time}")
            except (ImportError, AttributeError):
                # Fallback for older mutagen versions
                video["----:com.apple.quicktime:creationdate"] = [creation_time.encode('utf-8')]
                logging.debug(f"Set Apple QuickTime creationdate (fallback): {creation_time}")

            # Add GPS metadata if available
            if latitude is not None and longitude is not None:
                location_str = f"{latitude:+.6f}{longitude:+.6f}/"
                try:
                    from mutagen.mp4 import MP4FreeForm, AtomDataType
                    video["----:com.apple.quicktime:location-ISO6709"] = [
                        MP4FreeForm(location_str.encode('utf-8'), dataformat=AtomDataType.UTF8)
                    ]
                    video["----:com.apple.quicktime:latitude"] = [
                        MP4FreeForm(str(latitude).encode('utf-8'), dataformat=AtomDataType.UTF8)
                    ]
                    video["----:com.apple.quicktime:longitude"] = [
                        MP4FreeForm(str(longitude).encode('utf-8'), dataformat=AtomDataType.UTF8)
                    ]
                except (ImportError, AttributeError):
                    video["----:com.apple.quicktime:location-ISO6709"] = [location_str.encode('utf-8')]
                    video["----:com.apple.quicktime:latitude"] = [str(latitude).encode('utf-8')]
                    video["----:com.apple.quicktime:longitude"] = [str(longitude).encode('utf-8')]
                logging.info(f"Setting GPS metadata via mutagen: lat={latitude}, lon={longitude} for {file_path}")
                # Freeform '----' atoms are iTunes-style app-private tags: Apple
                # Photos/Finder/Spotlight only read GPS from mdta keys or udta
                # (C)xyz/loci atoms, which mutagen cannot write.
                logging.warning(
                    "GPS written as freeform ilst atoms only; Apple software will not "
                    "show a location for %s. Prefer the ffmpeg or PyAV writer.", file_path
                )
            else:
                logging.info(f"No GPS data available for video (mutagen): {file_path}")

            # write tags
            video.save()

            # verify by attempting to load the saved file with mutagen
            try:
                _ = MP4(file_path)
            except Exception as e:
                logging.error("Mutagen failed to re-open saved file, restoring backup: %s", e)
                copy_file(backup_path, file_path)
                os.remove(backup_path)
                return False

            os.remove(backup_path)
            logging.info("Successfully set video metadata using mutagen: %s", file_path)
            return True
        except Exception as e:
            logging.exception("Error writing mutagen metadata, restoring backup if any: %s", file_path)
            if os.path.exists(backup_path):
                try:
                    copy_file(backup_path, file_path)
                    os.remove(backup_path)
                except Exception:
                    pass
            return False

    except Exception:
        logging.exception("Unexpected error in set_video_metadata for %s", file_path)
        if os.path.exists(backup_path):
            try:
                os.remove(backup_path)
            except Exception:
                pass
        return False


def _iter_boxes(data, start, end):
    """Yield (name, box_start, box_end) for MP4 boxes in data[start:end]."""
    pos = start
    while pos + 8 <= end:
        size = int.from_bytes(data[pos:pos + 4], 'big')
        name = bytes(data[pos + 4:pos + 8])
        if size == 0:  # box extends to end of enclosing container
            size = end - pos
        elif size == 1:  # 64-bit extended size
            if pos + 16 > end:
                return
            size = int.from_bytes(data[pos + 8:pos + 16], 'big')
        if size < 8 or pos + size > end:
            return
        yield name, pos, pos + size
        pos += size


def _meta_children_offset(data, meta_start, meta_end):
    """Offset of a 'meta' box's first child, handling both layouts.

    ISO BMFF meta is a full box (4-byte version/flags before children);
    QTFF movie-level meta is a plain container (children start immediately).
    Detect by checking where the 'hdlr' fourcc lands. Returns None if neither.
    """
    if meta_end - meta_start >= 16 and bytes(data[meta_start + 12:meta_start + 16]) == b'hdlr':
        return 8   # QTFF: no version/flags
    if meta_end - meta_start >= 20 and bytes(data[meta_start + 16:meta_start + 20]) == b'hdlr':
        return 12  # ISO: 4-byte version/flags first
    return None


def _meta_has_mdta_handler(data, meta_start, meta_end):
    """True if a 'meta' box declares the mdta (QuickTime Keys) handler."""
    offset = _meta_children_offset(data, meta_start, meta_end)
    if offset is None:
        return False
    # hdlr handler type is at offset 16 within the hdlr box
    # (8 header + 4 version/flags + 4 predefined)
    for name, s, e in _iter_boxes(data, meta_start + offset, meta_end):
        if name == b'hdlr' and e - s >= 20:
            return bytes(data[s + 16:s + 20]) == b'mdta'
    return False


def relocate_apple_metadata(file_path, latitude=None, longitude=None):
    """Move the mdta Keys 'meta' box from moov/udta up to moov itself.

    ffmpeg's mov muxer (and therefore PyAV, which drives the same muxer) writes
    movflags=use_metadata_tags Keys metadata inside moov/udta/meta. ffprobe and
    exiftool read it there, but Apple Photos/Finder/Spotlight only read Keys
    from a 'meta' box that is a DIRECT child of 'moov' — the placement iPhones
    use and the QuickTime File Format spec defines. Without this relocation,
    GPS tags exist in the file but macOS shows no location.

    The moved box also has its ISO version/flags field stripped: QTFF defines
    movie-level meta as a plain container, and Apple parsers read the 4 zero
    bytes as a terminator atom, stopping before the GPS keys (confirmed via
    exiftool and mdls on v10.0.5 output). All rewriting happens within moov;
    when moov is not the final top-level box, any size change aborts the
    rewrite so chunk offsets in stco/co64 can never be invalidated. When
    coordinates are given and moov is last, an Android-style (C)xyz GPS atom
    is also appended to udta for broader player compatibility.

    Returns True if the file now has a moov-level meta box (moved or already
    there), False if the structure could not be safely rewritten.
    """
    file_path = str(file_path)
    try:
        with open(file_path, 'rb') as f:
            data = f.read()

        top = list(_iter_boxes(data, 0, len(data)))
        moov_list = [(s, e) for name, s, e in top if name == b'moov']
        if len(moov_list) != 1:
            logging.warning("relocate_apple_metadata: expected 1 moov, found %d in %s",
                            len(moov_list), file_path)
            return False
        moov_start, moov_end = moov_list[0]
        # Only handle plain 32-bit moov header (always the case for our writers)
        if int.from_bytes(data[moov_start:moov_start + 4], 'big') in (0, 1):
            return False
        moov_is_last = moov_end == len(data)

        moov_children = list(_iter_boxes(data, moov_start + 8, moov_end))
        moov_meta = next(((s, e) for name, s, e in moov_children if name == b'meta'), None)
        if moov_meta is not None:
            s, e = moov_meta
            if _meta_children_offset(data, s, e) == 8:
                logging.debug("relocate_apple_metadata: QTFF moov-level meta already present in %s", file_path)
                return True
            if _meta_children_offset(data, s, e) == 12 and moov_is_last:
                # Repair a meta box relocated with the ISO version/flags still in
                # place (v10.0.5 output): Apple parsers read those 4 zero bytes
                # as a terminator atom and never reach the GPS keys.
                fixed_meta = (e - s - 4).to_bytes(4, 'big') + b'meta' + data[s + 12:e]
                moov_payload = bytearray()
                for name, cs, ce in moov_children:
                    moov_payload += fixed_meta if cs == s else data[cs:ce]
                new_moov = (8 + len(moov_payload)).to_bytes(4, 'big') + b'moov' + moov_payload
                temp_path = f"{file_path}.meta.tmp"
                with open(temp_path, 'wb') as f:
                    f.write(data[:moov_start])
                    f.write(new_moov)
                os.replace(temp_path, file_path)
                logging.info("Stripped version/flags from moov-level meta for %s", file_path)
                return True
            return False

        udta = next(((s, e) for name, s, e in moov_children if name == b'udta'), None)
        if udta is None:
            return False
        udta_start, udta_end = udta
        if int.from_bytes(data[udta_start:udta_start + 4], 'big') in (0, 1):
            return False
        udta_children = list(_iter_boxes(data, udta_start + 8, udta_end))
        meta = next(((s, e) for name, s, e in udta_children
                     if name == b'meta' and _meta_has_mdta_handler(data, s, e)), None)
        if meta is None:
            return False
        meta_start, meta_end = meta
        meta_bytes = data[meta_start:meta_end]
        # QTFF movie-level 'meta' is a plain container, unlike the ISO full-box
        # layout ffmpeg writes inside udta. Apple's parsers (Spotlight, Photos,
        # Finder) treat the 4 zero version/flags bytes as a zero-length
        # terminator atom and stop reading before the GPS keys, so strip them
        # while moving the box to moov level.
        if _meta_children_offset(data, meta_start, meta_end) == 12:
            meta_bytes = ((meta_end - meta_start - 4).to_bytes(4, 'big') + b'meta'
                          + data[meta_start + 12:meta_end])

        # Rebuild udta without the meta box (append (C)xyz if safe and wanted)
        udta_payload = data[udta_start + 8:meta_start] + data[meta_end:udta_end]
        has_xyz = any(name == b'\xa9xyz' for name, s, e in udta_children)
        if (latitude is not None and longitude is not None
                and not has_xyz and moov_is_last):
            loc = f"{latitude:+.6f}{longitude:+.6f}/".encode('ascii')
            xyz = ((12 + len(loc)).to_bytes(4, 'big') + b'\xa9xyz'
                   + len(loc).to_bytes(2, 'big') + b'\x15\xc7' + loc)
            udta_payload += xyz
        new_udta = (8 + len(udta_payload)).to_bytes(4, 'big') + b'udta' + udta_payload

        # Rebuild moov: original children with udta swapped, meta appended last
        moov_payload = bytearray()
        for name, s, e in moov_children:
            if s == udta_start:
                moov_payload += new_udta
            else:
                moov_payload += data[s:e]
        moov_payload += meta_bytes
        new_moov = (8 + len(moov_payload)).to_bytes(4, 'big') + b'moov' + moov_payload

        # Unless moov is the final box, the rewrite must not change its size
        # (anything after moov would shift and break chunk offsets)
        if not moov_is_last and len(new_moov) != moov_end - moov_start:
            logging.warning("relocate_apple_metadata: size change with trailing data in %s", file_path)
            return False

        temp_path = f"{file_path}.meta.tmp"
        with open(temp_path, 'wb') as f:
            f.write(data[:moov_start])
            f.write(new_moov)
            f.write(data[moov_end:])
        os.replace(temp_path, file_path)
        logging.info("Relocated Keys metadata to moov level for %s", file_path)
        return True

    except Exception:
        logging.exception("relocate_apple_metadata failed for %s", file_path)
        try:
            temp_path = f"{file_path}.meta.tmp"
            if os.path.exists(temp_path):
                os.remove(temp_path)
        except Exception:
            pass
        return False


def set_video_metadata_pyav(file_path, date_obj, latitude, longitude, timezone_offset=None):
    """Set video metadata by remuxing with PyAV (no ffmpeg CLI required).

    Writes the same QuickTime 'mdta' key metadata as the ffmpeg CLI path
    (movflags=use_metadata_tags), which is the format Apple Photos/Finder/
    Spotlight read GPS coordinates from. The packaged app bundles PyAV but not
    an ffmpeg binary, so on machines without ffmpeg this is the only writer
    that produces Apple-readable location metadata (mutagen can only write
    iTunes-style freeform atoms, which Apple software ignores).

    Args:
        file_path: Path to the MP4 video file
        date_obj: datetime object with timezone info (local time)
        latitude: GPS latitude (or None)
        longitude: GPS longitude (or None)
        timezone_offset: Timezone offset string like '-05:00'
    """
    if not HAS_PYAV:
        logging.debug("PyAV not available for metadata writing")
        return False

    file_path = str(file_path)
    temp_output = f"{file_path}.temp.mp4"
    input_container = None
    output_container = None
    try:
        if timezone_offset:
            creation_time_str = date_obj.strftime("%Y-%m-%dT%H:%M:%S") + timezone_offset
        else:
            creation_time_str = date_obj.strftime("%Y-%m-%dT%H:%M:%S") + "Z"

        metadata = {
            'creation_time': creation_time_str,
            'date': creation_time_str,
            'com.apple.quicktime.creationdate': creation_time_str,
        }
        if latitude is not None and longitude is not None:
            location_iso = f'{latitude:+.6f}{longitude:+.6f}/'
            metadata.update({
                'location': location_iso,
                'location-eng': f'{latitude}, {longitude}',
                'com.apple.quicktime.location.ISO6709': location_iso,
                'com.apple.quicktime.GPS.latitude': str(latitude),
                'com.apple.quicktime.GPS.longitude': str(longitude),
            })
            logging.info(f"Adding GPS metadata via PyAV: lat={latitude}, lon={longitude}")
        else:
            logging.info(f"No GPS data available for video (PyAV): {file_path}")

        input_container = av.open(file_path)
        output_container = av.open(
            temp_output, 'w', format='mp4',
            options={'movflags': 'use_metadata_tags'}
        )
        output_container.metadata.update(metadata)

        # Stream-copy (no re-encode): map each A/V stream to an output twin
        stream_map = {}
        for stream in input_container.streams:
            if stream.type in ('video', 'audio'):
                try:
                    out_stream = output_container.add_stream_from_template(stream)
                except AttributeError:
                    # PyAV < 12 spelling
                    out_stream = output_container.add_stream(template=stream)
                stream_map[stream.index] = out_stream

        for packet in input_container.demux():
            if packet.dts is None:
                continue  # flush/probe packets can't be muxed
            out_stream = stream_map.get(packet.stream.index)
            if out_stream is None:
                continue
            packet.stream = out_stream
            output_container.mux(packet)

        input_container.close()
        input_container = None
        output_container.close()
        output_container = None

        if os.path.exists(temp_output) and os.path.getsize(temp_output) > 1000:
            os.replace(temp_output, file_path)
            # ffmpeg's muxer leaves the Keys meta box in moov/udta where Apple
            # software never looks — move it to moov level (iPhone placement)
            if not relocate_apple_metadata(file_path, latitude, longitude):
                logging.warning("Keys metadata left in moov/udta for %s; "
                                "Apple Photos may not show location", file_path)
            logging.info(f"Successfully set video metadata using PyAV: {file_path}")
            return True
        logging.error(f"PyAV metadata remux produced no/empty output for {file_path}")
        if os.path.exists(temp_output):
            os.remove(temp_output)
        return False

    except Exception:
        logging.exception("PyAV metadata remux failed for %s", file_path)
        for container in (input_container, output_container):
            try:
                if container:
                    container.close()
            except Exception:
                pass
        if os.path.exists(temp_output):
            try:
                os.remove(temp_output)
            except Exception:
                pass
        return False


def set_video_metadata_ffmpeg(file_path, date_obj, latitude, longitude, timezone_offset=None):
    """Set video metadata using ffmpeg.
    
    Args:
        file_path: Path to the video file
        date_obj: datetime object with timezone info (local time)
        latitude: GPS latitude (or None)
        longitude: GPS longitude (or None)
        timezone_offset: Timezone offset string like '-05:00'
    """
    if not check_ffmpeg():
        logging.debug("ffmpeg not available for metadata writing")
        return False

    temp_output = None
    try:
        temp_output = f"{file_path}.temp.mp4"
        # Format with timezone offset
        if timezone_offset:
            creation_time_str = date_obj.strftime("%Y-%m-%dT%H:%M:%S") + timezone_offset
        else:
            creation_time_str = date_obj.strftime("%Y-%m-%dT%H:%M:%S")
        
        # Also create a UTC version for the moov header (QuickTime standard)
        # iCloud reads creation_time from moov.mvhd which expects UTC
        utc_creation_str = date_obj.strftime("%Y-%m-%dT%H:%M:%S")
        if timezone_offset:
            utc_creation_str = creation_time_str  # ffmpeg handles TZ conversion internally
        else:
            utc_creation_str = creation_time_str + "Z"
        
        cmd = [
            'ffmpeg', '-y', '-i', str(file_path), '-c', 'copy',
            '-metadata', f'creation_time={utc_creation_str}',
            '-metadata', f'date={creation_time_str}',
            # Apple-specific metadata for iCloud/Apple Photos compatibility
            # This is the primary tag iCloud uses for "date taken" on videos
            '-metadata', f'com.apple.quicktime.creationdate={creation_time_str}',
            '-movflags', '+use_metadata_tags',
        ]
        
        # Add location metadata if available
        if latitude is not None and longitude is not None:
            location_iso = f'{latitude:+.6f}{longitude:+.6f}/'
            cmd.extend([
                '-metadata', f'location={location_iso}',
                '-metadata', f'location-eng={latitude}, {longitude}',
                '-metadata', f'com.apple.quicktime.location.ISO6709={location_iso}',
                '-metadata', f'com.apple.quicktime.GPS.latitude={latitude}',
                '-metadata', f'com.apple.quicktime.GPS.longitude={longitude}'
            ])
            logging.info(f"Adding GPS metadata to video: lat={latitude}, lon={longitude}")
        else:
            logging.info(f"No GPS data available for video: {file_path}")
        
        # No +faststart here: relocate_apple_metadata() can only resize moov
        # safely when moov is the last top-level box (after mdat).
        cmd.append(str(temp_output))

        logging.debug(f"Setting video metadata with ffmpeg: {' '.join(cmd)}")
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=60, creationflags=CREATE_NO_WINDOW, env=clean_subprocess_env())

        if result.returncode == 0 and os.path.exists(temp_output):
            try:
                os.remove(file_path)
                os.rename(temp_output, file_path)
                # ffmpeg writes the Keys meta box in moov/udta where Apple
                # software never looks — move it to moov level (iPhone placement)
                if not relocate_apple_metadata(file_path, latitude, longitude):
                    logging.warning("Keys metadata left in moov/udta for %s; "
                                    "Apple Photos may not show location", file_path)
                logging.info(f"Successfully set video metadata using ffmpeg: {file_path}")
                return True
            except Exception as e:
                logging.error(f"Failed to replace file after metadata update: {e}")
                if os.path.exists(temp_output):
                    os.remove(temp_output)
                return False
        else:
            if os.path.exists(temp_output):
                os.remove(temp_output)
            return False
    except subprocess.TimeoutExpired:
        if temp_output and os.path.exists(temp_output):
            try:
                os.remove(temp_output)
            except Exception:
                pass
        return False
    except Exception:
        if temp_output and os.path.exists(temp_output):
            try:
                os.remove(temp_output)
            except Exception:
                pass
        return False


def enforce_portrait_video(file_path, timeout=300, bake=False):
    """Apply rotation metadata to video frames so the file displays correctly.

    By default this is a no-op: players honour the display matrix, so baking
    the rotation into the pixels would only cost a lossy re-encode (issue
    #14). Pass bake=True to force the old re-encoding behaviour.
    
    Only rotates when explicit rotation metadata (rotate tag or display matrix)
    is present. Does NOT blindly force landscape videos to portrait — genuinely
    landscape content is left untouched.
    
    Uses ffmpeg auto-rotation (default) which is the most reliable approach
    across ffmpeg versions.
    """
    if not os.path.exists(file_path):
        return False, "File not found"

    # Detect rotation from metadata
    rotation = _get_video_rotation(file_path)
    
    if rotation not in (90, 180, 270):
        # No rotation metadata (or rotation=0). Leave the video as-is.
        # Genuinely landscape content should NOT be forced to portrait.
        return True, "No rotation needed"

    if not bake:
        logging.info(f"enforce_portrait: keeping {rotation}° as display metadata (no re-encode)")
        return True, "Rotation kept as metadata"

    # Try ffmpeg first — let it auto-rotate naturally
    if check_ffmpeg():
        try:
            out_path = f"{file_path}.rotated{Path(file_path).suffix}"
            # Let ffmpeg auto-rotate (default behaviour): it reads the display
            # matrix / rotate tag, applies the rotation during decode, and produces
            # output with correct orientation and no leftover rotation metadata.
            ffmpeg_cmd = [
                'ffmpeg', '-y',
                '-i', file_path,
                '-c:v', 'libx264', '-crf', '18', '-preset', 'veryfast',
                '-profile:v', 'main', '-level', '4.0', '-pix_fmt', 'yuv420p',
                '-color_range', 'tv', '-colorspace', 'bt709',
                '-color_primaries', 'bt709', '-color_trc', 'bt709',
                '-c:a', 'copy',
                '-metadata:s:v:0', 'rotate=0',   # Strip any leftover rotate tag
                *mp4_output_args(out_path),
                out_path
            ]
            logging.info(f"enforce_portrait: applying {rotation}° via ffmpeg auto-rotate")
            proc = subprocess.run(ffmpeg_cmd, capture_output=True, text=True, timeout=timeout, creationflags=CREATE_NO_WINDOW, env=clean_subprocess_env())
            if proc.returncode == 0 and os.path.exists(out_path) and os.path.getsize(out_path) > 1000:
                try:
                    backup = f"{file_path}.backup"
                    shutil.move(file_path, backup)
                    shutil.move(out_path, file_path)
                    try:
                        os.remove(backup)
                    except Exception:
                        pass
                    return True, file_path
                except Exception as e:
                    try:
                        if os.path.exists(backup) and not os.path.exists(file_path):
                            shutil.move(backup, file_path)
                    except Exception:
                        pass
                    if os.path.exists(out_path):
                        os.remove(out_path)
                    return False, f"Failed to replace original: {e}"
            else:
                if os.path.exists(out_path):
                    try:
                        os.remove(out_path)
                    except Exception:
                        pass
                return False, f"ffmpeg failed: {proc.stderr}"
        except Exception as e:
            logging.debug(f"ffmpeg portrait enforcement error: {e}", exc_info=True)

    # Fallback to PyAV if available — only rotate per metadata
    if HAS_PYAV:
        try:
            input_container = av.open(file_path)
            vstream = input_container.streams.video[0]
            coded_w = vstream.width
            coded_h = vstream.height

            out_path = f"{file_path}.rotated{Path(file_path).suffix}"
            output_container = av.open(out_path, 'w')
            output_vs = output_container.add_stream('h264', rate=vstream.average_rate)

            if rotation in (90, 270):
                output_vs.width = coded_h
                output_vs.height = coded_w
            else:
                output_vs.width = coded_w
                output_vs.height = coded_h
            output_vs.pix_fmt = 'yuv420p'

            output_audio = None
            if input_container.streams.audio:
                audio_stream = input_container.streams.audio[0]
                output_audio = output_container.add_stream('aac', rate=audio_stream.rate)
                if hasattr(audio_stream, 'layout') and audio_stream.layout:
                    output_audio.layout = audio_stream.layout

            for packet in input_container.demux():
                if packet.stream.type == 'video':
                    for frame in packet.decode():
                        img = frame.to_image()
                        if rotation == 90:
                            try:
                                img = img.transpose(PILImage.Transpose.ROTATE_270)
                            except AttributeError:
                                img = img.rotate(-90, expand=True)
                        elif rotation == 270:
                            try:
                                img = img.transpose(PILImage.Transpose.ROTATE_90)
                            except AttributeError:
                                img = img.rotate(-270, expand=True)
                        elif rotation == 180:
                            try:
                                img = img.transpose(PILImage.Transpose.ROTATE_180)
                            except AttributeError:
                                img = img.rotate(180, expand=True)
                        new_frame = av.VideoFrame.from_image(img)
                        for out_packet in output_vs.encode(new_frame):
                            output_container.mux(out_packet)
                elif packet.stream.type == 'audio' and output_audio:
                    for frame in packet.decode():
                        for out_packet in output_audio.encode(frame):
                            output_container.mux(out_packet)

            for pkt in output_vs.encode():
                output_container.mux(pkt)
            if output_audio:
                for pkt in output_audio.encode():
                    output_container.mux(pkt)

            input_container.close()
            output_container.close()

            if os.path.exists(out_path) and os.path.getsize(out_path) > 1000:
                try:
                    backup = f"{file_path}.backup"
                    shutil.move(file_path, backup)
                    shutil.move(out_path, file_path)
                    try:
                        os.remove(backup)
                    except Exception:
                        pass
                    return True, file_path
                except Exception as e:
                    return False, f"Failed to replace original after PyAV rotate: {e}"
        except Exception as e:
            logging.debug(f"PyAV portrait enforcement error: {e}", exc_info=True)

    return False, "No available method to rotate video or rotation not needed"


def _convert_with_ffmpeg(input_path, output_path=None):
    """Convert video to H.264 using ffmpeg, relying on ffmpeg's auto-rotation.
    
    ffmpeg's default behaviour (auto-rotation enabled) decodes frames in?
    the correct display orientation and strips the display matrix from the
    output.  Previous versions of this function used -noautorotate plus a
    manual transpose filter, but that combination is fragile across ffmpeg
    versions and can cause double-rotation (the display matrix is sometimes
    propagated to the output even with -noautorotate, so players rotate the
    already-rotated frames a second time).
    
    Args:
        input_path: Path to input video
        output_path: Optional output path (default: input_stem_converted.mp4)
        
    Returns:
        Tuple of (success: bool, result: Path or error_message: str)
    """
    if not check_ffmpeg():
        return False, "ffmpeg not available"
    
    input_path = sanitize_path(input_path)
    if output_path is None:
        output_path = input_path.parent / f"{input_path.stem}_converted{input_path.suffix}"
    else:
        output_path = sanitize_path(output_path)
    
    temp_output = output_path.parent / f"{output_path.stem}.temp{output_path.suffix}"
    
    try:
        # Let ffmpeg handle rotation automatically:
        # 1. ffmpeg decodes frames and auto-applies display matrix / rotate tag
        # 2. Output frames are in correct display orientation
        # 3. We strip the rotate tag just in case; the display matrix is consumed
        #    during auto-rotation and will not be written to the output.
        audio_codec = probe_video_codecs(input_path).get('audio_codec')
        cmd = [
            'ffmpeg', '-y',
            '-i', str(input_path),
            '-map', '0:v:0', '-map', '0:a?',
            '-c:v', 'libx264', '-crf', '18', '-preset', 'veryfast',
            '-profile:v', 'main', '-level', '4.0', '-pix_fmt', 'yuv420p',
            '-color_range', 'tv', '-colorspace', 'bt709',
            '-color_primaries', 'bt709', '-color_trc', 'bt709',
            *audio_codec_args(audio_codec),
            '-metadata:s:v:0', 'rotate=0',  # Strip any leftover rotate tag
            *mp4_output_args(output_path),
            str(temp_output)
        ]
        
        logging.info(f"ffmpeg conversion command (auto-rotate): {' '.join(cmd)}")
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=300, creationflags=CREATE_NO_WINDOW, env=clean_subprocess_env())
        
        if proc.returncode != 0:
            logging.error(f"ffmpeg conversion failed: {proc.stderr}")
            if temp_output.exists():
                temp_output.unlink()
            return False, f"ffmpeg failed: {proc.stderr[:200]}"
        
        # Validate output
        is_valid, validation_info = validate_video_file(temp_output)
        if not is_valid:
            logging.warning(f"ffmpeg output validation failed: {validation_info.get('error')}")
            if temp_output.exists():
                temp_output.unlink()
            return False, f"Validation failed: {validation_info.get('error')}"
        
        # Atomic replace
        try:
            os.replace(str(temp_output), str(output_path))
            logging.info(f"ffmpeg conversion successful: {output_path}")
            return True, output_path
        except Exception as e:
            logging.error(f"Failed to replace file after ffmpeg conversion: {e}")
            if temp_output.exists():
                temp_output.unlink()
            return False, f"Failed to replace file: {e}"
    
    except subprocess.TimeoutExpired:
        logging.error("ffmpeg conversion timed out after 300 seconds")
        if temp_output.exists():
            try:
                temp_output.unlink()
            except Exception:
                pass
        return False, "ffmpeg conversion timed out"
    except Exception as e:
        logging.error(f"ffmpeg conversion error: {e}", exc_info=True)
        if temp_output.exists():
            try:
                temp_output.unlink()
            except Exception:
                pass
        return False, str(e)


def convert_hevc_to_h264(input_path, output_path=None, max_attempts=3, failed_dir_path="downloads/failed_conversions",
                         icloud_compatible=None, transcode_hevc=None):
    """Make a video H.264/MP4 with as little quality loss as possible.

    The source codec is probed first. Video that is already H.264 (or HEVC
    with transcode_hevc off) is remuxed losslessly - the original video and
    audio bitstreams are kept. Only other codecs, HEVC, or H.264 that fails
    the opt-in iCloud check are re-encoded, and even then audio is copied.
    icloud_compatible / transcode_hevc default to VIDEO_POLICY.

    Returns:
        Tuple of (success: bool, result: Path or error_message: str)
    """
    input_path = sanitize_path(input_path)

    info = probe_video_codecs(input_path)
    action = decide_video_action(info, icloud_compatible, transcode_hevc)
    if action == 'remux':
        target = input_path.parent / f"{input_path.stem}_converted{input_path.suffix}" \
            if output_path is None else sanitize_path(output_path)
        logging.info(f"{input_path.name}: {info.get('video_codec')}/{info.get('audio_codec')} - "
                     f"remuxing without re-encoding")
        ok, result = remux_video(input_path, target)
        if ok:
            return ok, result
        logging.warning(f"Lossless remux failed ({result}); falling back to transcode")
    else:
        logging.info(f"{input_path.name}: {info.get('video_codec')} ({info.get('profile')}) - transcoding to H.264")
    audio_copy = (info.get('audio_codec') or '') in _MP4_COPYABLE_AUDIO
    
    if not HAS_PYAV:
        logging.warning("PyAV not installed. Attempting ffmpeg then VLC fallback...")
        # Try ffmpeg-based conversion with proper rotation handling first
        if check_ffmpeg():
            success, result = _convert_with_ffmpeg(input_path, output_path)
            if success:
                return success, result
            logging.warning("ffmpeg conversion failed, trying VLC...")
        # Fall back to VLC (note: VLC preserves display matrix for player handling)
        return convert_with_vlc(input_path, output_path)

    # Use temp file in same directory for atomic replace
    if output_path is None:
        output_path = input_path.parent / f"{input_path.stem}_converted{input_path.suffix}"
    else:
        output_path = sanitize_path(output_path)
    
    # Always write to .temp file first
    temp_output = output_path.parent / f"{output_path.stem}.temp{output_path.suffix}"
    
    attempt = 0
    while attempt < max_attempts:
        attempt += 1
        input_container = None
        output_container = None
        conversion_id = f"{input_path.stem}_{int(time.time())}_{attempt}"
        
        try:
            logging.info(f"[{conversion_id}] Attempt {attempt}: Opening input video: {input_path}")
            input_container = av.open(str(input_path))
            input_video_stream = input_container.streams.video[0]

            # Detect rotation metadata BEFORE opening output container
            rotation = _get_video_rotation(input_path)
            coded_w = input_video_stream.width
            coded_h = input_video_stream.height
            needs_rotation = rotation in (90, 180, 270) and HAS_PIL
            if rotation in (90, 180, 270) and not HAS_PIL:
                logging.warning(f"[{conversion_id}] Video has {rotation}° rotation but PIL not available - orientation may be incorrect")
            if needs_rotation:
                logging.info(f"[{conversion_id}] Video has {rotation}° rotation metadata - will apply during conversion")

            # Safety check: Decode one frame to see if PyAV/FFmpeg has already
            # auto-rotated the frames (newer FFmpeg builds may do this).  If the
            # decoded frame dimensions differ from the coded stream dimensions
            # in a way consistent with the detected rotation, skip manual rotation
            # to avoid double-rotating.
            _auto_rotated = False
            try:
                _probe_container = av.open(str(input_path))
                _probe_stream = _probe_container.streams.video[0]
                for _probe_pkt in _probe_container.demux(_probe_stream):
                    for _probe_frame in _probe_pkt.decode():
                        fw, fh = _probe_frame.width, _probe_frame.height
                        if rotation in (90, 270) and fw == coded_h and fh == coded_w:
                            # Decoded frame has swapped dimensions → auto-rotation occurred
                            _auto_rotated = True
                            logging.info(
                                f"[{conversion_id}] Auto-rotation detected: coded={coded_w}x{coded_h}, "
                                f"decoded={fw}x{fh}. Skipping manual rotation to prevent double-rotate."
                            )
                        elif rotation == 180 and fw == coded_w and fh == coded_h:
                            # 180° doesn't swap dimensions; check pixel content isn't feasible,
                            # so we trust metadata and proceed with manual rotation.
                            pass
                        break  # only need first frame
                    break
                _probe_container.close()
            except Exception as probe_err:
                logging.debug(f"[{conversion_id}] Could not probe for auto-rotation: {probe_err}")

            if _auto_rotated:
                needs_rotation = False
                rotation = 0  # Don't swap dims either

            logging.info(f"[{conversion_id}] Creating temp output: {temp_output}")
            output_container = av.open(str(temp_output), 'w', options={'movflags': '+faststart'})

            # Snapchat exports sometimes carry a non-integer average_rate (e.g.
            # 33750/1127 ~= 29.94) with frame gaps that don't evenly divide it.
            # Re-muxing the original variable-spaced timestamps against a
            # fractional-rate stream can make the encoder emit a negative DTS
            # on the first packet (B-frame reorder) or, once that's avoided,
            # duplicate DTS values a bit further in (rounding collisions) -
            # both of which the mp4 muxer rejects outright ("Invalid
            # argument"). Round to a whole-number CFR and assign clean,
            # strictly increasing synthetic timestamps below instead of
            # reusing the source frame's pts/time_base.
            src_rate = input_video_stream.average_rate or input_video_stream.guessed_rate
            output_fps = round(float(src_rate)) if src_rate else 30
            if output_fps <= 0:
                output_fps = 30
            output_time_base = Fraction(1, output_fps)
            frame_index = 0

            output_video_stream = output_container.add_stream('h264', rate=output_fps)
            # Swap width/height for 90° or 270° rotation so portrait videos stay portrait
            if needs_rotation and rotation in (90, 270):
                output_video_stream.width = coded_h
                output_video_stream.height = coded_w
                logging.info(f"[{conversion_id}] Swapping dimensions: {coded_w}x{coded_h} -> {coded_h}x{coded_w}")
            elif _auto_rotated:
                # Auto-rotated: use decoded frame dimensions
                output_video_stream.width = coded_h
                output_video_stream.height = coded_w
                logging.info(f"[{conversion_id}] Using auto-rotated dimensions: {coded_h}x{coded_w}")
            else:
                output_video_stream.width = coded_w
                output_video_stream.height = coded_h
            output_video_stream.pix_fmt = 'yuv420p'
            output_video_stream.bit_rate = input_video_stream.bit_rate or 2000000
            _apply_icloud_compatible_profile(output_video_stream.codec_context)

            audio_stream = None
            output_audio_stream = None
            audio_passthrough = False
            if input_container.streams.audio:
                audio_stream = input_container.streams.audio[0]
                if audio_copy:
                    try:
                        if hasattr(output_container, 'add_stream_from_template'):
                            output_audio_stream = output_container.add_stream_from_template(audio_stream)
                        else:
                            output_audio_stream = output_container.add_stream(template=audio_stream)
                        audio_passthrough = True
                    except Exception as tmpl_err:
                        logging.debug(f"[{conversion_id}] Audio passthrough unavailable: {tmpl_err}")
                        output_audio_stream = None
                if output_audio_stream is None:
                    output_audio_stream = output_container.add_stream('aac', rate=audio_stream.rate)
                    if hasattr(audio_stream, 'layout') and audio_stream.layout:
                        output_audio_stream.layout = audio_stream.layout

            logging.info(f"[{conversion_id}] Processing frames...")
            for packet in input_container.demux():
                if packet.stream.type == 'video':
                    for frame in packet.decode():
                        if needs_rotation:
                            # Apply rotation via PIL to preserve correct orientation
                            # PIL's rotate() is counterclockwise, so we negate for clockwise
                            try:
                                img = frame.to_image()
                                if rotation == 90:
                                    # 90° CW = transpose ROTATE_270 in PIL
                                    try:
                                        img = img.transpose(PILImage.Transpose.ROTATE_270)
                                    except AttributeError:
                                        img = img.rotate(-90, expand=True)
                                elif rotation == 270:
                                    # 270° CW = transpose ROTATE_90 in PIL
                                    try:
                                        img = img.transpose(PILImage.Transpose.ROTATE_90)
                                    except AttributeError:
                                        img = img.rotate(-270, expand=True)
                                elif rotation == 180:
                                    try:
                                        img = img.transpose(PILImage.Transpose.ROTATE_180)
                                    except AttributeError:
                                        img = img.rotate(180, expand=True)
                                rotated_frame = av.VideoFrame.from_image(img)
                                rotated_frame.pts = frame_index
                                rotated_frame.time_base = output_time_base
                                for out_packet in output_video_stream.encode(rotated_frame):
                                    output_container.mux(out_packet)
                            except Exception as rot_err:
                                logging.warning(f"[{conversion_id}] Frame rotation failed, using original: {rot_err}")
                                frame.pts = frame_index
                                frame.time_base = output_time_base
                                for out_packet in output_video_stream.encode(frame):
                                    output_container.mux(out_packet)
                        else:
                            frame.pts = frame_index
                            frame.time_base = output_time_base
                            for out_packet in output_video_stream.encode(frame):
                                output_container.mux(out_packet)
                        frame_index += 1
                elif packet.stream.type == 'audio' and output_audio_stream and audio_passthrough:
                    if packet.stream is not audio_stream or packet.dts is None:
                        continue  # skip extra audio tracks and flush packets
                    packet.stream = output_audio_stream
                    output_container.mux(packet)
                elif packet.stream.type == 'audio' and output_audio_stream:
                    for frame in packet.decode():
                        for out_packet in output_audio_stream.encode(frame):
                            output_container.mux(out_packet)

            logging.info(f"[{conversion_id}] Flushing streams...")
            for packet in output_video_stream.encode():
                output_container.mux(packet)
            if output_audio_stream and not audio_passthrough:
                for packet in output_audio_stream.encode():
                    output_container.mux(packet)

            logging.info(f"[{conversion_id}] Closing containers...")
            if input_container:
                input_container.close()
                input_container = None
            if output_container:
                output_container.close()
                output_container = None

            # CRITICAL: Validate the temp file before replacing original
            logging.info(f"[{conversion_id}] Validating converted file...")
            is_valid, validation_info = validate_video_file(temp_output)
            
            if not is_valid:
                logging.warning(f"[{conversion_id}] Validation failed: {validation_info.get('error')}")
                if temp_output.exists():
                    temp_output.unlink()
                continue  # Retry
            
            # Validation passed - atomically replace
            logging.info(f"[{conversion_id}] Validation passed, performing atomic replace...")
            try:
                # Use os.replace for atomic operation (Windows: overwrites if exists)
                os.replace(str(temp_output), str(output_path))
                logging.info(f"[{conversion_id}] Conversion successful: {output_path}")
                return True, output_path
            except Exception as replace_error:
                logging.error(f"[{conversion_id}] Failed to replace file: {replace_error}")
                if temp_output.exists():
                    temp_output.unlink()
                return False, f"Failed to replace file: {replace_error}"

        except Exception as e:
            logging.error(f"[{conversion_id}] Error during conversion: {e}", exc_info=True)
            try:
                if input_container:
                    input_container.close()
            except Exception:
                pass
            try:
                if output_container:
                    output_container.close()
            except Exception:
                pass
            
            if temp_output.exists():
                try:
                    temp_output.unlink()
                    logging.info(f"[{conversion_id}] Removed invalid temp file")
                except Exception as cleanup_error:
                    logging.error(f"[{conversion_id}] Failed to remove temp file: {cleanup_error}")
            
            time.sleep(0.5)

    # All PyAV attempts exhausted - try ffmpeg direct, then VLC fallback
    logging.info(f"All PyAV attempts failed for {input_path}. Trying ffmpeg direct conversion...")
    
    # Try ffmpeg direct conversion (handles rotation properly)
    if check_ffmpeg():
        ffmpeg_success, ffmpeg_result = _convert_with_ffmpeg(input_path, output_path)
        if ffmpeg_success:
            return ffmpeg_success, ffmpeg_result
        logging.warning(f"ffmpeg direct conversion also failed: {ffmpeg_result}")
    
    time.sleep(1)
    
    # VLC fallback also uses temp file
    # NOTE: VLC doesn't apply rotation - after VLC transcodes, we use ffmpeg to
    # strip/bake the display matrix so Windows players show correct orientation
    vlc_temp = output_path.parent / f"{output_path.stem}.vlc_temp{output_path.suffix}"
    vlc_success, vlc_result = convert_with_vlc(input_path, vlc_temp)
    
    if vlc_success:
        # Validate VLC output
        is_valid, validation_info = validate_video_file(vlc_temp)
        if is_valid:
            # After VLC transcodes the codec, use ffmpeg to fix rotation
            rotation = _get_video_rotation(vlc_temp)
            if rotation in (90, 180, 270) and check_ffmpeg():
                logging.info(f"VLC output has {rotation}° rotation - applying via ffmpeg post-process...")
                ffmpeg_fix_success, ffmpeg_fix_result = _convert_with_ffmpeg(vlc_temp, output_path)
                if vlc_temp.exists():
                    try:
                        vlc_temp.unlink()
                    except Exception:
                        pass
                if ffmpeg_fix_success:
                    logging.info(f"VLC + ffmpeg rotation fix successful: {output_path}")
                    return True, output_path
                else:
                    logging.warning(f"ffmpeg rotation fix after VLC failed: {ffmpeg_fix_result}")
                    # Fall through - still try to use the VLC output as-is
                    # Re-run VLC since we deleted vlc_temp
                    vlc_success, vlc_result = convert_with_vlc(input_path, vlc_temp)
                    if not vlc_success:
                        # Can't recover
                        pass
            
            # No rotation needed or ffmpeg not available - use VLC output directly
            if vlc_temp.exists():
                try:
                    os.replace(str(vlc_temp), str(output_path))
                    logging.info(f"VLC fallback conversion successful: {output_path}")
                    return True, output_path
                except Exception as e:
                    logging.error(f"Failed to replace after VLC conversion: {e}")
                    if vlc_temp.exists():
                        vlc_temp.unlink()
        else:
            logging.warning(f"VLC conversion validation failed: {validation_info.get('error')}")
            if vlc_temp.exists():
                vlc_temp.unlink()

    # Complete failure - move to failed_conversions with logs
    failed_dir = Path(failed_dir_path)
    failed_dir.mkdir(parents=True, exist_ok=True)
    failed_path = failed_dir / input_path.name

    error_log_path = failed_dir / f"{input_path.stem}_error_{int(time.time())}.log"
    try:
        with open(error_log_path, 'w', encoding='utf-8') as f:
            f.write(f"Failed conversion: {input_path}\\n")
            f.write(f"PyAV: Failed after {max_attempts} attempts\\n")
            f.write(f"VLC: {vlc_result if not vlc_success else 'Failed validation'}\\n")
            f.write(f"Timestamp: {datetime.now().isoformat()}\\n")
            if isinstance(vlc_result, str):
                f.write(f"\\nVLC Error Details:\\n{vlc_result}\\n")
        logging.info(f"Saved error log: {error_log_path}")
    except Exception as log_error:
        logging.error(f"Failed to save error log: {log_error}")

    try:
        if not failed_path.exists():
            copy_file(input_path, failed_path)
            logging.info(f"Copied failed file to: {failed_path}")
    except Exception as copy_error:
        logging.error(f"Failed to copy {input_path} to {failed_path}: {copy_error}")

    logging.error(f"All conversion attempts failed for {input_path}")
    return False, f"Failed after {max_attempts} PyAV attempts and VLC fallback"