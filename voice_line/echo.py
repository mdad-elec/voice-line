"""The echo canceller: the mic stream minus the voice we sent, on the server.

WebRTC's AEC3 (the canceller browsers use) through the `livekit` SDK's AudioProcessingModule (Apache-2.0; only the SDK's
audio processing is used, nothing of LiveKit's turn models or cloud). The phone's own canceller sits in front of this on a
real call; this one is the second line, and the only line in the scripted tests (their loop has no canceller at all).

Both streams are 16 kHz mono float in 10 ms frames. `far()` takes what the voice is playing (silence when it is not);
`near()` takes the mic and returns it with the voice removed. The far frame for a moment must be fed no later than the
mic frame of that moment; AEC3 finds the remaining delay itself (measured: hints of 0-300 ms change nothing).
"""
from __future__ import annotations

import numpy as np

RATE = 16000
FRAME = 160


class Canceller:
    def __init__(self, delay_hint_ms=0, noise_suppression=False, high_pass=True):
        from livekit import rtc
        self._rtc = rtc
        self.apm = rtc.apm.AudioProcessingModule(echo_cancellation=True, noise_suppression=noise_suppression, high_pass_filter=high_pass,
                                                 auto_gain_control=False)
        self.hint = int(delay_hint_ms)
        if self.hint:
            self.apm.set_stream_delay_ms(self.hint)

    def _frame(self, x):
        pcm = (np.clip(np.asarray(x, dtype=np.float32), -1, 1) * 32767).astype("<i2")
        return self._rtc.AudioFrame(data=pcm.tobytes(), sample_rate=RATE, num_channels=1, samples_per_channel=FRAME)

    def far(self, x):
        self.apm.process_reverse_stream(self._frame(x))

    def near(self, x):
        f = self._frame(x)
        self.apm.process_stream(f)
        return np.frombuffer(f.data, dtype="<i2").astype(np.float32) / 32768.0
