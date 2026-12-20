# Approvals on a call

When something waits on your answer on your platform (an approval another person or an agent asked you for), you can say yes
to it on a call. The line reads it back to you in the platform's own words and sends your yes on the platform's own answer
route, with your words and the read-back recorded. DSS is the first platform that speaks this protocol.

## Set up

In `voice-line.toml`:

```toml
[approvals]
url = "https://your-platform.example"    # the platform's origin
token_file = "~/.config/voice-line/platform-token"   # YOUR OWN bearer, one line (or token_command)
thread = "<the id of one of your own threads there>" # each call is recorded on it as yours
```

The bearer must be your own sign-in on this machine. The line sends it only to `url`, in the Authorization header, and never
writes it to a log, a call record or the talker. With any of the three unset, approvals are off.

## How a call goes

1. At pick-up the line records the call on the platform as yours (`POST /api/voice/calls {thread, through: "line"}`) and tells
   the talker what waits on you (`GET /api/me/waiting`). Newly waiting items are told during the call (`approvals.poll_s`).
2. You say to approve one. The talker only names it (`[approve: <id>]`, never spoken).
3. The line reads it on the platform (`GET /api/decisions/:id`) and says `So: <read-back>. Shall I go ahead?`, the read-back
   being the platform's own words for the whole call, verbatim.
4. Only once that played to its end, your next words count, and only when your voice began after it ended, they were heard
   (not typed), both ears agreed, and they are a plain yes ("yes", "approve", "go ahead" and the like, nothing else).
   Anything else answers nothing and goes to the talker as conversation.
5. The line sends `POST /api/decisions/:id/answer {word: "yes", expected_version, asked_via: {channel: "voice", call,
   session_id, read_back, words}}` and tells the talker what the platform recorded (approved, 1 of 2, already answered, or
   changed since it was read back). A no, a change or a question is answered on the card at your computer.
6. When the call ends the line closes it on the platform.

The rules are tested in `tests/test_approvals.py`.
