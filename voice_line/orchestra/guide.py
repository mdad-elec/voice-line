"""The seed's first part: how each CLI and each tool works, for the talker (the index follows it)."""
from __future__ import annotations


NOTES = {
    "claude": ("Claude Code: a running turn takes a message at its next step (send_message now steers it, nothing is "
               "interrupted); model and permission mode change at once on a running turn; effort from its next turn. "
               "Open in a terminal: typed into its tmux pane when it runs in tmux, else handed to its own inbox; an "
               "idle one starts on it at once, a running one takes it at its next step. Busy only means a turn is "
               "running (its transcript): background shells or subagents still going do not make it busy. A background "
               "one can be stopped, an interactive one cannot. Title can be given at start."),
    "codex": ("Codex: one process per turn; send_message now on a running turn interrupts it and resumes it with the "
              "message. Permission is the sandbox. Open in a terminal: a message is queued into it with Codex's own queue "
              "(it takes it at its next turn); it cannot be stopped from here."),
    "opencode": ("OpenCode: one process per turn when I run it; now on a running turn interrupts and resumes. A "
                 "session open in the caller's OpenCode TUI that serves on a port gets the message through that server, live, "
                 "and can be stopped there. Model is "
                 "provider/model (list_models); effort is the model's variant (for example minimal, high, max). A TUI with "
                 "no port: nothing can be handed to it from here."),
    "agy": ("Antigravity: one process per turn; now on a running turn interrupts and resumes. No fork. Its saved "
            "conversations have no folder and no export: read_session shows only turns run from this call. Open in a "
            "terminal: nothing can be handed to it from here."),
}


def guide(adapters):
    lines = ["## How the sessions work",
             "States in the index and in read_session: idle (nothing runs it; a message resumes it), running (I run it "
             "now), running-terminal (busy in a terminal or app on this machine), open-terminal (open there, idle), running? "
             "(its record is being written by something I cannot see: treated as busy). A session the caller started at a terminal "
             "and one I started are the same to me: listed, digested and read alike. During the call every active "
             "session's replies, edits, commits, failures, background results and turn ends come to me as updates "
             "(the line reads their transcripts; they never know about the call).",
             "One writer per session: I never resume a session that something else is running."]
    for name, a in adapters.items():
        eff = ", ".join(a.efforts) if a.efforts else "the model's variant name"
        lines.append(f"- {NOTES[name]} Effort: {eff}. Permission modes: {', '.join(a.permissions)}."
                     + ("" if a.installed() else " Not installed on this machine."))
    return "\n".join(lines)
