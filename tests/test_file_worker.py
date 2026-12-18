"""FileWorker の停止と再生の扱い（core/follower_worker.py）。

librosa・特徴量・sounddevice を差し替え、音を出さずに「止められたワーカーが
後から再生を始めない」「自分が始めていない再生を止めない」ことを見る。
"""
from __future__ import annotations

import sys
import threading
import types
from unittest.mock import MagicMock

import numpy as np
import pytest

from audio_score_follower.core import follower_worker
from audio_score_follower.core.follower_worker import FileWorker

SR = 1000


class _FakeSd:
    def __init__(self) -> None:
        self.plays = 0
        self.stops = 0

    def play(self, _audio, _sr) -> None:
        self.plays += 1

    def stop(self) -> None:
        self.stops += 1


@pytest.fixture
def sd(monkeypatch):
    fake = _FakeSd()
    monkeypatch.setitem(sys.modules, "sounddevice", fake)
    return fake


@pytest.fixture
def load_gate(monkeypatch):
    """librosa.load blocks until the returned Event is set."""
    gate = threading.Event()
    gate.set()

    def load(_path, sr, mono):
        gate.wait(3.0)
        return np.zeros(SR, dtype=np.float32), sr

    monkeypatch.setitem(sys.modules, "librosa", types.SimpleNamespace(load=load))
    # 3 frames of features, so a running worker finishes quickly.
    monkeypatch.setattr(follower_worker, "compute_cens", lambda _a, _c: np.ones((12, 3)))
    return gate


def _worker(tmp_path, **kw) -> FileWorker:
    wav = tmp_path / "in.wav"
    wav.write_bytes(b"")
    cfg = types.SimpleNamespace(sample_rate=SR, effective_frame_rate=lambda: 1000.0)
    return FileWorker(MagicMock(), cfg, input_wav=wav, play_audio=True, **kw)


def test_running_worker_plays_once_and_stop_silences_it(tmp_path, sd, load_gate):
    w = _worker(tmp_path)
    w.start()
    assert w.wait_ready(3.0)
    w._worker_thread.join(3.0)
    assert sd.plays == 1
    w.stop()
    assert sd.stops == 1


def test_worker_stopped_during_load_never_plays(tmp_path, sd, load_gate):
    load_gate.clear()
    w = _worker(tmp_path)
    w.start()
    thread = w._worker_thread
    w.stop(timeout=0.05)  # still inside librosa.load: the thread outlives stop()
    load_gate.set()
    thread.join(3.0)
    assert sd.plays == 0
    assert sd.stops == 0  # it never owned the stream, so it must not silence it
    assert w._frames_processed == 0
