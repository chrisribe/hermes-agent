"""voice.turn_detection: smart_turn ends the recording when the detector says the speaker is done,
and the RMS silence timer stays the fallback. No models are loaded: the detector is faked."""

from speech.voice.mode import AudioRecorder


class _Done:
    def __init__(self, done):
        self.done = done
        self.closed = False

    def close(self):
        self.closed = True


def _rec():
    r = AudioRecorder()
    r._start_time = 0.0
    r._silence_duration = 3.0
    r._has_spoken = True
    return r


def test_detector_done_stops_immediately():
    r = _rec()
    r._turn_detector = _Done(True)
    assert r._should_auto_stop(rms=0, now=0.1)


def test_detector_not_done_falls_back_to_silence_timer():
    r = _rec()
    r._turn_detector = _Done(False)
    assert not r._should_auto_stop(rms=0, now=1.0)   # silence starts
    assert not r._should_auto_stop(rms=0, now=2.0)
    assert r._should_auto_stop(rms=0, now=4.1)       # 3 s RMS fallback


def test_rms_mode_never_builds_a_detector():
    r = _rec()
    r._on_silence_stop = lambda: None
    r._turn_detection = "rms"
    r._start_turn_detector()
    assert r._turn_detector is None


def test_stop_turn_detector_closes_it():
    r = _rec()
    d = _Done(False)
    r._turn_detector = d
    r._stop_turn_detector()
    assert d.closed and r._turn_detector is None
