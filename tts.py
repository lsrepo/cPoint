#!/usr/bin/env python3
"""Article read-aloud audio via edge-tts (Microsoft's free, unofficial
wrapper around the Edge browser's Read Aloud voices). Cached as files
under CACHE_DIR (see cache_path) so each article/language pair only
triggers one synthesis call, and served by server.py via FastAPI's
FileResponse -- which (unlike a plain Response) supports HTTP Range
requests. That support turns out to be required, not just nice-to-have:
Chrome's <audio>/<video> seeking (currentTime = X) silently resets to 0
instead of seeking when the response has no Accept-Ranges/ETag, even if
the whole file is already fully buffered client-side (confirmed
empirically).

The cache is muxed as an MP4 with a minimal (2x2, 1fps, black) video
track, not a bare MP3 -- confirmed empirically that Chrome's autoplay
policy only ever grants the "muted playback may autoplay without a user
gesture" exception to elements with an actual video track. A bare
<audio> (or a <video> pointed at audio-only content) is never granted
it, in any tested Chrome configuration, including the engine's own
default policy for a fresh visitor with no engagement history. The
frontend plays this back through a (visually hidden) <video> element,
muted at first, unmuting immediately once playback has actually begun
-- see ArticleAudioPlayer.jsx."""
import asyncio
import os
import subprocess
import sys

import edge_tts

# Primary voice per language. Cantonese synthesis walks VOICE_CHAINS
# if this voice drops or stalls; Mandarin stays on Xiaoxiao.
VOICES = {
    "yue": "zh-HK-WanLungNeural",
    "cmn": "zh-CN-XiaoxiaoNeural",
}

# Cantonese fallbacks stay zh-HK. A full article can succeed on
# HiuGaai while WanLung hangs after the handshake or after a few
# audio chunks, so the first run tries the other Cantonese voices
# before giving up. English HK voices are not used.
VOICE_CHAINS = {
    "yue": (
        "zh-HK-WanLungNeural",
        "zh-HK-HiuGaaiNeural",
        "zh-HK-HiuMaanNeural",
    ),
    "cmn": (
        "zh-CN-XiaoxiaoNeural",
    ),
}

CACHE_DIR = "tts_cache"

# edge-tts 7.4.1+ already retries ConnectionClosedBeforeAudio twice
# (1s, then 2s). GitHub-hosted runners still see bursts where every
# attempt in that short window is dropped, so wrap the whole request
# in a longer outer retry. IncompleteAudio is not retried by the
# library at all, because partial audio has already been yielded.
TTS_ATTEMPTS = 4
TTS_RETRY_BASE_SECONDS = 2.0
COMMUNICATE_MAX_RETRIES = 4
COMMUNICATE_RETRY_DELAY = 2.0

# Healthy Cantonese streams deliver the first chunk in well under a
# second and then keep gaps around 1s. A stalled voice can sit silent
# after the handshake, or trickle a few chunks and then hang, so each
# attempt is bounded and the next Cantonese voice is tried.
TTS_CHUNK_TIMEOUT_SECONDS = 8.0
TTS_ATTEMPT_TIMEOUT_SECONDS = 30.0
TTS_YUE_PASSES = 2


class TTSError(Exception):
    pass


def cache_path(nid, lang):
    return os.path.join(CACHE_DIR, f"{nid}_{lang}.mp4")


def _communicate(text, voice):
    try:
        return edge_tts.Communicate(
            text,
            voice,
            max_retries=COMMUNICATE_MAX_RETRIES,
            retry_delay=COMMUNICATE_RETRY_DELAY,
        )
    except TypeError:
        # Older edge-tts builds do not accept retry kwargs.
        return edge_tts.Communicate(text, voice)


async def _aclose_stream(stream):
    aclose = getattr(stream, "aclose", None)
    if aclose is None:
        return
    try:
        await aclose()
    except Exception:
        pass


async def _next_chunk(stream, voice):
    """Read the next stream chunk, or raise TTSError if the voice stalls.

    Cancelling ``__anext__`` on an async generator can surface as
    StopAsyncIteration, so a timeout is detected by waiting on the task
    rather than by catching TimeoutError from wait_for. That keeps a
    mid-stream hang from looking like a finished synthesis.
    """
    task = asyncio.create_task(stream.__anext__())
    done, pending = await asyncio.wait({task}, timeout=TTS_CHUNK_TIMEOUT_SECONDS)
    if pending:
        task.cancel()
        try:
            await task
        except (asyncio.CancelledError, StopAsyncIteration, Exception):
            pass
        raise TTSError(
            f"edge-tts stalled after {TTS_CHUNK_TIMEOUT_SECONDS:.0f}s ({voice})"
        )
    try:
        return task.result()
    except StopAsyncIteration:
        return None


async def _stream_audio(text, voice):
    chunks = bytearray()
    communicate = _communicate(text, voice)
    stream = communicate.stream()
    try:
        while True:
            chunk = await _next_chunk(stream, voice)
            if chunk is None:
                break
            if chunk["type"] == "audio":
                chunks.extend(chunk["data"])
    except edge_tts.exceptions.EdgeTTSException as e:
        raise TTSError(str(e)) from e
    finally:
        await _aclose_stream(stream)

    if not chunks:
        raise TTSError("edge-tts returned no audio data")
    return bytes(chunks)


async def _collect_raw_once(text, voice):
    try:
        return await asyncio.wait_for(
            _stream_audio(text, voice),
            timeout=TTS_ATTEMPT_TIMEOUT_SECONDS,
        )
    except asyncio.TimeoutError as e:
        raise TTSError(
            f"edge-tts timed out after {TTS_ATTEMPT_TIMEOUT_SECONDS:.0f}s ({voice})"
        ) from e


def _voice_attempts(lang):
    voices = VOICE_CHAINS.get(lang)
    if not voices:
        raise TTSError(f"unsupported lang: {lang}")
    if lang == "yue":
        return list(voices) * TTS_YUE_PASSES
    return [voices[0]] * TTS_ATTEMPTS


async def _collect_raw(text, lang):
    voices = _voice_attempts(lang)
    last_error = None
    for attempt, voice in enumerate(voices, start=1):
        try:
            raw = await _collect_raw_once(text, voice)
            if attempt > 1:
                print(
                    f"    TTS succeeded with {voice} on attempt {attempt}/{len(voices)}",
                    file=sys.stderr,
                )
            return raw
        except TTSError as e:
            last_error = e
            if attempt == len(voices):
                break
            next_voice = voices[attempt]
            wait = 0.0 if next_voice != voice else TTS_RETRY_BASE_SECONDS * (
                2 ** ((attempt - 1) % TTS_ATTEMPTS)
            )
            print(
                f"    TTS {voice} failed ({e}); trying {next_voice}"
                + (f" after {wait:.1f}s" if wait else ""),
                file=sys.stderr,
            )
            if wait:
                await asyncio.sleep(wait)
    raise last_error


async def synthesize_to_cache(nid, lang, text):
    """Synthesize + mux text into cache_path(nid, lang) and return that
    path. Writes via a temp file + atomic rename so a concurrent request
    can never read a half-written cache file."""
    raw = await _collect_raw(text, lang)

    os.makedirs(CACHE_DIR, exist_ok=True)
    final_path = cache_path(nid, lang)
    tmp_path = f"{final_path}.tmp"
    try:
        try:
            proc = await asyncio.create_subprocess_exec(
                "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
                "-f", "lavfi", "-i", "color=c=black:s=2x2:r=1",
                "-f", "mp3", "-i", "pipe:0",
                "-c:v", "libx264", "-tune", "stillimage", "-pix_fmt", "yuv420p",
                "-c:a", "aac", "-b:a", "64k",
                "-shortest", "-movflags", "+faststart",
                "-f", "mp4",
                tmp_path,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
        except FileNotFoundError as e:
            raise TTSError("ffmpeg is required to package TTS audio but is not installed") from e

        _, stderr = await proc.communicate(raw)
        if proc.returncode != 0:
            raise TTSError(f"ffmpeg muxing failed: {stderr.decode(errors='replace')}")

        os.replace(tmp_path, final_path)
    finally:
        if os.path.exists(tmp_path):
            os.remove(tmp_path)

    return final_path


async def synthesize_audio_m4a(text, lang, dest_path):
    """Synthesize text to an audio-only AAC M4A at dest_path (no video
    track — Apple Podcasts RSS enclosures must be audio/mp4 or
    audio/mpeg, not the dummy-video MP4 the on-site player uses).
    Returns duration in whole seconds."""
    raw = await _collect_raw(text, lang)
    os.makedirs(os.path.dirname(dest_path) or ".", exist_ok=True)
    tmp_path = f"{dest_path}.tmp"
    try:
        try:
            proc = await asyncio.create_subprocess_exec(
                "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
                "-f", "mp3", "-i", "pipe:0",
                "-c:a", "aac", "-b:a", "64k", "-ac", "1",
                "-movflags", "+faststart",
                "-f", "mp4",
                tmp_path,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
        except FileNotFoundError as e:
            raise TTSError("ffmpeg is required to package TTS audio but is not installed") from e

        _, stderr = await proc.communicate(raw)
        if proc.returncode != 0:
            raise TTSError(f"ffmpeg muxing failed: {stderr.decode(errors='replace')}")

        os.replace(tmp_path, dest_path)
    finally:
        if os.path.exists(tmp_path):
            os.remove(tmp_path)

    return probe_duration_seconds(dest_path)


def probe_duration_seconds(path):
    proc = subprocess.run(
        [
            "ffprobe", "-v", "error",
            "-show_entries", "format=duration",
            "-of", "csv=p=0",
            path,
        ],
        capture_output=True,
        check=False,
    )
    if proc.returncode != 0:
        raise TTSError(f"ffprobe failed: {proc.stderr.decode(errors='replace')}")
    raw = proc.stdout.decode().strip()
    try:
        seconds = int(round(float(raw)))
    except ValueError as e:
        raise TTSError(f"ffprobe returned non-numeric duration {raw!r}") from e
    return max(seconds, 1)
