#!/usr/bin/env python3
"""Verify tts._collect_raw retries, falls back across Cantonese voices,
and gives up only after the voice chain is exhausted. No network, no ffmpeg."""
import asyncio
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import tts


class FakeEdgeTTSException(Exception):
    pass


class FakeExceptions:
    EdgeTTSException = FakeEdgeTTSException


class FakeCommunicate:
    def __init__(self, text, voice, max_retries=None, retry_delay=None):
        self.text = text
        self.voice = voice
        self.max_retries = max_retries
        self.retry_delay = retry_delay

    async def stream(self):
        FakeCommunicate.calls.append({
            "text": self.text,
            "voice": self.voice,
            "max_retries": self.max_retries,
            "retry_delay": self.retry_delay,
        })
        outcome = FakeCommunicate.outcomes.pop(0)
        if outcome == "hang":
            await asyncio.Event().wait()
            return
        if outcome == "hang-after-partial":
            yield {"type": "audio", "data": b"partial"}
            await asyncio.Event().wait()
            return
        if isinstance(outcome, Exception):
            raise outcome
        yield {"type": "audio", "data": outcome}


class FakeEdgeTTS:
    Communicate = FakeCommunicate
    exceptions = FakeExceptions


def _install_fake(outcomes):
    FakeCommunicate.calls = []
    FakeCommunicate.outcomes = list(outcomes)
    tts.edge_tts = FakeEdgeTTS


async def _no_sleep(_seconds):
    return None


def main():
    orig_edge = tts.edge_tts
    orig_sleep = tts.asyncio.sleep
    orig_attempts = tts.TTS_ATTEMPTS
    orig_chunk_timeout = tts.TTS_CHUNK_TIMEOUT_SECONDS
    orig_attempt_timeout = tts.TTS_ATTEMPT_TIMEOUT_SECONDS
    orig_yue_passes = tts.TTS_YUE_PASSES
    tts.asyncio.sleep = _no_sleep
    try:
        _install_fake([
            FakeEdgeTTSException("closed before audio"),
            b"mp3-bytes",
        ])
        raw = asyncio.run(tts._collect_raw("今日天氣幾好", "yue"))
        assert raw == b"mp3-bytes", raw
        assert [c["voice"] for c in FakeCommunicate.calls] == [
            "zh-HK-WanLungNeural",
            "zh-HK-HiuGaaiNeural",
        ], FakeCommunicate.calls
        assert FakeCommunicate.calls[0]["max_retries"] == tts.COMMUNICATE_MAX_RETRIES
        print("OK: yue falls back to the next Cantonese voice after a drop")

        _install_fake([
            FakeEdgeTTSException("wanlung closed"),
            FakeEdgeTTSException("hiugaai closed"),
            b"hiumaan-bytes",
        ])
        raw = asyncio.run(tts._collect_raw("今日天氣幾好", "yue"))
        assert raw == b"hiumaan-bytes", raw
        assert [c["voice"] for c in FakeCommunicate.calls] == [
            "zh-HK-WanLungNeural",
            "zh-HK-HiuGaaiNeural",
            "zh-HK-HiuMaanNeural",
        ], FakeCommunicate.calls
        print("OK: yue keeps falling back until a Cantonese voice returns audio")

        tts.TTS_CHUNK_TIMEOUT_SECONDS = 0.05
        tts.TTS_ATTEMPT_TIMEOUT_SECONDS = 1.0
        _install_fake(["hang", b"fallback-bytes"])
        raw = asyncio.run(tts._collect_raw("今日天氣幾好", "yue"))
        assert raw == b"fallback-bytes", raw
        assert [c["voice"] for c in FakeCommunicate.calls] == [
            "zh-HK-WanLungNeural",
            "zh-HK-HiuGaaiNeural",
        ], FakeCommunicate.calls
        print("OK: yue falls back when the primary Cantonese voice stalls")

        _install_fake(["hang-after-partial", b"full-bytes"])
        raw = asyncio.run(tts._collect_raw("今日天氣幾好", "yue"))
        assert raw == b"full-bytes", raw
        assert [c["voice"] for c in FakeCommunicate.calls] == [
            "zh-HK-WanLungNeural",
            "zh-HK-HiuGaaiNeural",
        ], FakeCommunicate.calls
        print("OK: yue does not keep partial audio from a stalled voice")
        tts.TTS_CHUNK_TIMEOUT_SECONDS = orig_chunk_timeout
        tts.TTS_ATTEMPT_TIMEOUT_SECONDS = orig_attempt_timeout

        yue_attempts = len(tts.VOICE_CHAINS["yue"]) * tts.TTS_YUE_PASSES
        _install_fake([FakeEdgeTTSException("still closed")] * yue_attempts)
        try:
            asyncio.run(tts._collect_raw("今日天氣幾好", "yue"))
            raise AssertionError("expected TTSError after exhausting Cantonese voices")
        except tts.TTSError as e:
            assert "still closed" in str(e), e
        assert len(FakeCommunicate.calls) == yue_attempts, FakeCommunicate.calls
        assert all(c["voice"].startswith("zh-HK-") for c in FakeCommunicate.calls)
        assert {c["voice"] for c in FakeCommunicate.calls} == set(tts.VOICE_CHAINS["yue"])
        print("OK: yue raises TTSError only after every Cantonese voice fails")

        _install_fake([
            FakeEdgeTTSException("closed before audio"),
            FakeEdgeTTSException("closed before audio"),
            b"cmn-bytes",
        ])
        raw = asyncio.run(tts._collect_raw("今天天气很好", "cmn"))
        assert raw == b"cmn-bytes", raw
        assert [c["voice"] for c in FakeCommunicate.calls] == [
            "zh-CN-XiaoxiaoNeural",
            "zh-CN-XiaoxiaoNeural",
            "zh-CN-XiaoxiaoNeural",
        ], FakeCommunicate.calls
        print("OK: cmn retries Xiaoxiao and does not switch to a Cantonese voice")

        _install_fake([FakeEdgeTTSException("still closed")] * tts.TTS_ATTEMPTS)
        try:
            asyncio.run(tts._collect_raw("今天天气很好", "cmn"))
            raise AssertionError("expected TTSError after exhausting Mandarin retries")
        except tts.TTSError as e:
            assert "still closed" in str(e), e
        assert len(FakeCommunicate.calls) == tts.TTS_ATTEMPTS, FakeCommunicate.calls
        print("OK: cmn raises TTSError after exhausting retries")

        try:
            asyncio.run(tts._collect_raw("hello", "nope"))
            raise AssertionError("expected unsupported lang to fail")
        except tts.TTSError as e:
            assert "unsupported lang" in str(e), e
        print("OK: tts rejects an unsupported language without calling edge-tts")
    finally:
        tts.edge_tts = orig_edge
        tts.asyncio.sleep = orig_sleep
        tts.TTS_ATTEMPTS = orig_attempts
        tts.TTS_CHUNK_TIMEOUT_SECONDS = orig_chunk_timeout
        tts.TTS_ATTEMPT_TIMEOUT_SECONDS = orig_attempt_timeout
        tts.TTS_YUE_PASSES = orig_yue_passes


if __name__ == "__main__":
    main()
