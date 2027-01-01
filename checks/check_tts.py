#!/usr/bin/env python3
"""Verify tts._collect_raw retries transient edge-tts failures and
gives up after TTS_ATTEMPTS. No network, no ffmpeg."""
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
    tts.asyncio.sleep = _no_sleep
    try:
        _install_fake([
            FakeEdgeTTSException("closed before audio"),
            FakeEdgeTTSException("closed before audio"),
            b"mp3-bytes",
        ])
        raw = asyncio.run(tts._collect_raw("今日天氣幾好", "yue"))
        assert raw == b"mp3-bytes", raw
        assert len(FakeCommunicate.calls) == 3, FakeCommunicate.calls
        assert FakeCommunicate.calls[0]["voice"] == "zh-HK-WanLungNeural"
        assert FakeCommunicate.calls[0]["max_retries"] == tts.COMMUNICATE_MAX_RETRIES
        print("OK: tts retries a transient edge-tts failure and then succeeds")

        _install_fake([FakeEdgeTTSException("still closed")] * tts.TTS_ATTEMPTS)
        try:
            asyncio.run(tts._collect_raw("今日天氣幾好", "yue"))
            raise AssertionError("expected TTSError after exhausting retries")
        except tts.TTSError as e:
            assert "still closed" in str(e), e
        assert len(FakeCommunicate.calls) == tts.TTS_ATTEMPTS, FakeCommunicate.calls
        print("OK: tts raises TTSError after exhausting retries")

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


if __name__ == "__main__":
    main()
