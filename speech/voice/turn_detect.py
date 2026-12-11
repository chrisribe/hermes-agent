"""Model-based end-of-turn detection for voice recording (``voice.turn_detection: smart_turn``).

The default RMS detector stops after ``voice.silence_duration`` seconds of quiet (3 s by default),
a dead wait on every turn. This detector instead:

* runs Silero VAD v6 (MIT) on 32 ms chunks to find speech and pauses, and
* after a short pause (``PAUSE_S``) asks Smart Turn v3.2 (BSD-2, Pipecat) whether the speaker
  *sounds* finished. If yes the turn ends right away; if not it re-checks every ``RECHECK_S``.

The RMS silence timer stays armed as the fallback, so a model that never says "done" still
ends the turn after ``silence_duration``. Both models are small ONNX files (~2 MB + ~9 MB),
pinned and SHA-256 verified, downloaded once into ``$HERMES_HOME/cache/turn_detect``. All model
work runs on a worker thread; the audio callback only enqueues blocks. Any failure (no
onnxruntime, download error) disables the detector and the RMS path carries on alone.

Approach adapted from github.com/cgro00/desk-robot (MIT) ``server/brain/turn.py``.
"""

from __future__ import annotations

import hashlib
import logging
import queue
import threading
import urllib.request
from pathlib import Path
from typing import Any, Optional

logger = logging.getLogger(__name__)

SAMPLE_RATE = 16000
VAD_CHUNK = 512  # samples per Silero step at 16 kHz (fixed by the model)
_VAD_CONTEXT = 64  # samples of the previous chunk the model sees again
VAD_THRESHOLD = 0.5
PAUSE_S = 0.2  # trailing non-speech before the first Smart Turn check
RECHECK_S = 0.6  # while still paused, re-ask this often
TURN_THRESHOLD = 0.5
_WINDOW = 8 * SAMPLE_RATE  # Smart Turn looks at the last 8 s

SILERO_URL = "https://raw.githubusercontent.com/snakers4/silero-vad/867c2aa69264/src/silero_vad/data/silero_vad.onnx"
SILERO_SHA256 = "1a153a22f4509e292a94e67d6f9b85e8deb25b4988682b7e174c65279d8788e3"
SMART_TURN_URL = "https://huggingface.co/pipecat-ai/smart-turn-v3/resolve/f766f81d3cfd/smart-turn-v3.2-cpu.onnx"
SMART_TURN_SHA256 = "2bb026316b14a660486a75b1733cd3fbab8c2fd0314dc9af7be49f8cca967e4f"


def _cache_dir() -> Path:
    from hermes_constants import get_hermes_home

    return get_hermes_home() / "cache" / "turn_detect"


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while chunk := f.read(1 << 16):
            h.update(chunk)
    return h.hexdigest()


def _fetch(url: str, name: str, sha256: str) -> Path:
    """Download once, verify against the pinned hash, refuse anything else."""
    path = _cache_dir() / name
    if path.is_file() and _sha256(path) == sha256:
        return path
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".part")
    logger.info("Downloading %s for turn detection (one time)", name)
    with urllib.request.urlopen(url, timeout=120) as resp, open(tmp, "wb") as f:
        while chunk := resp.read(1 << 16):
            f.write(chunk)
    if _sha256(tmp) != sha256:
        tmp.unlink(missing_ok=True)
        raise RuntimeError(f"{name}: SHA-256 mismatch, refusing to load it")
    tmp.replace(path)
    return path


def _session(path: Path, threads: int = 1):
    import onnxruntime as ort

    so = ort.SessionOptions()
    so.inter_op_num_threads = 1
    so.intra_op_num_threads = threads
    so.log_severity_level = 3
    return ort.InferenceSession(str(path), sess_options=so, providers=["CPUExecutionProvider"])


class _Silero:
    """Per-detector VAD state over a shared (thread-safe) ONNX session."""

    def __init__(self, np, session) -> None:
        self.np = np
        self.session = session
        self.reset()

    def reset(self) -> None:
        np = self.np
        self._state = np.zeros((2, 1, 128), dtype=np.float32)
        self._context = np.zeros((1, _VAD_CONTEXT), dtype=np.float32)

    def __call__(self, chunk) -> float:
        np = self.np
        x = np.concatenate([self._context, chunk.reshape(1, -1)], axis=1)
        out, self._state = self.session.run(
            None, {"input": x, "state": self._state, "sr": np.array(SAMPLE_RATE, dtype=np.int64)})
        self._context = x[:, -_VAD_CONTEXT:]
        return float(out[0, 0])


class _SmartTurn:
    def __init__(self, np) -> None:
        self.np = np
        self.session = _session(_fetch(SMART_TURN_URL, "smart-turn-v3.2-cpu.onnx", SMART_TURN_SHA256), threads=2)

    def complete_probability(self, audio) -> float:
        from speech.voice.whisper_features import compute_whisper_log_mel_features

        np = self.np
        audio = audio[-_WINDOW:]
        if len(audio) < _WINDOW:
            audio = np.pad(audio, (_WINDOW - len(audio), 0))  # pad at the front
        feats = compute_whisper_log_mel_features(audio, do_normalize=True)
        out = self.session.run(None, {"input_features": feats[np.newaxis]})
        return float(out[0][0, 0])


class _Models:
    """Process-wide, loaded once on first use (the ONNX sessions are reusable)."""

    _lock = threading.Lock()
    _loaded: Optional[tuple] = None
    _failed = False

    @classmethod
    def get(cls, np) -> Optional[tuple]:
        """(silero ONNX session, SmartTurn). Sessions are shared; VAD state is per detector."""
        with cls._lock:
            if cls._loaded is None and not cls._failed:
                try:
                    cls._loaded = (_session(_fetch(SILERO_URL, "silero_vad.onnx", SILERO_SHA256)), _SmartTurn(np))
                except Exception as e:  # missing onnxruntime, offline, bad hash
                    cls._failed = True
                    logger.warning("Smart Turn detection unavailable, using RMS silence only: %s", e)
            return cls._loaded


def _to_16k_float(np, block, sample_rate: int):
    x = block.reshape(-1).astype(np.float32) / 32768.0
    if sample_rate == SAMPLE_RATE or len(x) == 0:
        return x
    n = max(1, int(round(len(x) * SAMPLE_RATE / sample_rate)))
    return np.interp(np.linspace(0, len(x) - 1, n), np.arange(len(x)), x).astype(np.float32)


class SmartTurnDetector:
    """One per recording. ``feed()`` from the audio callback (cheap: enqueue only);
    ``done`` turns True once Smart Turn judges the speaker finished."""

    def __init__(self, np, sample_rate: int) -> None:
        self.np = np
        self.sample_rate = sample_rate
        self.done = False
        # Bounded: blocks arriving while models load, or if inference ever lags, are dropped
        # rather than replayed late (stale audio would end the turn on old pauses).
        self._q: "queue.Queue[Any]" = queue.Queue(maxsize=64)
        self._ready = False
        self._closed = False
        threading.Thread(target=self._run, daemon=True, name="smart-turn").start()

    def feed(self, block) -> None:
        if self._ready and not self._closed and not self.done:
            try:
                self._q.put_nowait(block.copy())
            except queue.Full:
                pass

    def close(self) -> None:
        self._closed = True
        try:
            self._q.put_nowait(None)
        except queue.Full:
            pass  # the worker checks _closed on every chunk

    def _run(self) -> None:
        np = self.np
        models = _Models.get(np)
        if models is None:
            return
        vad_session, turn = models
        vad = _Silero(np, vad_session)
        audio = np.zeros(0, dtype=np.float32)  # rolling last 8 s at 16 kHz
        self._ready = True
        pending = np.zeros(0, dtype=np.float32)
        heard = False
        quiet = 0.0  # trailing non-speech seconds
        next_check = PAUSE_S
        step = VAD_CHUNK / SAMPLE_RATE
        while True:
            block = self._q.get()
            if block is None or self._closed:
                return
            x = _to_16k_float(np, block, self.sample_rate)
            audio = np.concatenate([audio, x])[-_WINDOW:]
            pending = np.concatenate([pending, x])
            while len(pending) >= VAD_CHUNK:
                if self._closed:
                    return
                chunk, pending = pending[:VAD_CHUNK], pending[VAD_CHUNK:]
                if vad(chunk) >= VAD_THRESHOLD:
                    heard, quiet, next_check = True, 0.0, PAUSE_S
                    continue
                quiet += step
                if not heard or quiet < next_check:
                    continue
                next_check = quiet + RECHECK_S
                try:
                    p = turn.complete_probability(audio)
                except Exception as e:
                    logger.warning("Smart Turn inference failed, falling back to RMS: %s", e)
                    return
                logger.debug("Smart Turn: p(done)=%.2f after %.2fs pause", p, quiet)
                if p >= TURN_THRESHOLD and not self._closed:
                    self.done = True
                    return
