# Security policy

## Reporting a vulnerability

Use GitHub's private vulnerability reporting (the repository's **Security** tab, *Report a vulnerability*). Do not open
a public issue for a security problem.

Please include what you found, how to reproduce it, the commit you tested, and what an attacker could gain. You will get
an answer that the report arrived, and then what will be done about it. Please give the maintainers a reasonable time to
fix the problem before you publish it.

Supported: the latest release (0.1.x) and `main`.

## In scope

- Access to the line or the WebRTC leg without the key, or a way to learn the key from the line, the leg or the page.
- A way for someone other than the key holder to start, join or take over a call, or to read the conversation, the voice
  thread or a call record.
- A way for call audio, or speech, to leave the machine in the default configuration.
- A way for the copy of the session to change files, run commands beyond its read tools (Claude Code) or read-only
  sandbox (Codex), or write into the working session's record.
- A way for what is said on a call, or text the copy writes, to put content into the working session other than the
  marker the line builds.
- Injection through the page, the page protocol, the WebRTC offer or the TURN settings.
- Files created by the line with wider permissions than described in the README.

## Out of scope

- Your HTTPS front end, your TURN server and your operating system's configuration.
- The coding-agent CLIs themselves (Claude Code, Codex CLI) and their hosted models; report those to their publishers.
- What the copy says, as long as it stays within its tools: the copy runs on the coding agent's model and can be wrong.
- Someone who already holds the key or a login on the machine.
- The test hooks (the `[test]` section of the configuration: `test.door_dir`, `test.talker_command`, `test.rtc_*`), which are for tests only.

## Known properties

These are documented and are not vulnerabilities by themselves:

- The key travels in the page address (`?k=`), so it can appear in browser history and in proxy logs.
- The copy of the session reads any file the user running the line can read, and the Claude Code copy can use web search
  and web fetch.
- The text of what is said on a call goes to the coding agent's hosted model, as typed text does.
- Each call's copy is saved by the coding-agent CLI as a session of its own, and the line does not delete it.
- In orchestra mode (`orchestra.on = true`) the talker starts, resumes, steers and stops your CLI sessions with the
  permission mode you give each one; a session it runs can do whatever that mode allows.
