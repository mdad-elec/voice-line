"""The WebRTC leg's cue channel: a separate PCM channel on the same audio track, which narration preempts on the next
frame. The line itself plays no cue here (its working sounds are working_sound.py); the leg carries the channel and the
page is told its output name. Tested in tests/test_rtc_cue.py."""

RTC_CUE_PID = 0xFFFFFFF1
RTC_CUE_OUT = "webrtc-leg+work-cue"
RTC_CUE_RATE = 48000
RTC_CUE_FRAME = RTC_CUE_RATE // 50
