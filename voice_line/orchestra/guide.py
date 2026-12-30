"""The seed's first part: how each CLI and each tool works, for the talker (the index follows it).

COMMANDS: each CLI's own slash commands, as run_command takes them (docs/cli-commands.md has the sources):
    name -> (what it does, where it runs)
        "any"        headless (an idle session runs it as a turn) and in a terminal the line can type into
        "terminal"   only typed into the CLI's own screen (a tmux pane): its headless mode does not run it
        None         needs the CLI's screen (a picker, a dialog, an editor): not available from the line"""
from __future__ import annotations


COMMANDS = {
    # Claude Code 2.1.337: the built-ins its headless init lists (`slash_commands`), measured; a session also runs its
    # skills and custom commands by name (/name), which run_command passes on as they are.
    "claude": {
        "compact": ("summarize the conversation so far to free context (args: what to keep)", "any"),
        "context": ("show what fills the context", "any"),
        "init": ("write a CLAUDE.md for the project", "any"),
        "recap": ("a one-line recap of the session", "any"),
        "goal": ("put the session in native goal mode until the objective is verified (args: the goal)", "any"),
        "model": ("switch the session's model (args: alias or model name)", "any"),
        "effort": ("set reasoning effort (args: low, medium, high, xhigh, max)", "any"),
        "code-review": ("review the current diff for bugs", "any"),
        "security-review": ("security review of the branch's pending changes", "any"),
        "simplify": ("review the changed code for simplifications and apply them", "any"),
        "rename": ("rename the session (args: the new title)", "any"),
        "usage": ("show plan usage and limits", "any"),
        "mcp": ("show its MCP servers", "any"),
        "reload-skills": ("pick up skills changed on disk", "any"),
        "reload-plugins": ("activate pending plugin changes", "any"),
        "autocompact": ("set when it auto-compacts (args: auto or a token count)", "any"),
        "insights": ("a report on its sessions", "any"),
        "clear": ("start a new empty session (the old one stays resumable)", "terminal"),
        "status": (None, None), "config": (None, None), "resume": (None, None), "export": (None, None),
        "plan": (None, None), "btw": (None, None), "permissions": (None, None), "memory": (None, None),
        "hooks": (None, None), "agents": (None, None), "theme": (None, None), "help": (None, None),
    },
    # Codex: `codex exec` reads no slash commands (its prompt is plain text); only its TUI does.
    # Codex has no native /goal command; run_command("goal", ...) runs an orchestrator-managed multi-turn goal loop.
    "codex": {
        "compact": ("summarize the conversation to free context", "terminal"),
        "review": ("review the current changes", "terminal"),
        "init": ("write an AGENTS.md for the project", "terminal"),
        "diff": ("show the git diff", "terminal"),
        "status": ("show the session's settings and token use", "terminal"),
        "plan": ("plan mode", "terminal"),
        "goal": ("orchestrator-managed goal loop (Codex has no native /goal; sends it on after each turn until GOAL DONE; args: the goal, or off)", "terminal"),
        "rename": ("rename the thread (args: the new title)", "terminal"),
        "mcp": ("list its MCP tools", "terminal"),
        "stop": ("stop its background terminals", "terminal"),
        "new": ("start a new chat", "terminal"),
        "model": (None, None), "permissions": (None, None), "resume": (None, None), "approvals": (None, None),
        "theme": (None, None), "copy": (None, None), "mention": (None, None), "agents": (None, None),
    },
    # OpenCode: its server and `opencode run --command` run server-side commands (init, review, the project's own
    # commands); compact, undo, redo and share are TUI actions. OpenCode has no built-in /goal.
    "opencode": {
        "init": ("write an AGENTS.md for the project", "any"),
        "review": ("review the current changes", "any"),
        "compact": ("summarize the session", "terminal"),
        "undo": ("undo the last message and its changes", "terminal"),
        "redo": ("redo what undo took back", "terminal"),
        "share": ("share the session (v1)", "terminal"),
        "new": ("start a new session", "terminal"),
        "models": (None, None), "sessions": (None, None), "themes": (None, None), "help": (None, None),
        "editor": (None, None), "export": (None, None), "agents": (None, None),
    },
    # Antigravity: `agy -p` expands slash commands (compact, changelog, usage, skills); interactive terminal TUI
    # supports native /goal, /plan, /boost, /grill-me, /learn, /schedule, /model, /effort, /rewind, /rename, /clear.
    "agy": {
        "compact": ("summarize the conversation (args: what to keep)", "any"),
        "changelog": ("what changed in the CLI", "any"),
        "usage": ("show quota use", "any"),
        "goal": ("put the session in native Antigravity /goal mode in its terminal (falls back to an orchestrator-managed loop only when headless; args: the goal, or off to clear a kept loop)", "terminal"),
        "plan": ("plan before editing (args: optional task)", "terminal"),
        "boost": ("run multi-agent deep reasoning loop (args: task)", "terminal"),
        "grill-me": ("interactive alignment interview before starting (args: task)", "terminal"),
        "learn": ("capture a correction as a persistent rule/skill", "terminal"),
        "schedule": ("set a timer or recurring schedule", "terminal"),
        "model": ("switch the active model (args: model name)", "terminal"),
        "effort": ("set reasoning effort (args: low|medium|high|xhigh|max)", "terminal"),
        "rewind": ("undo the last turn", "terminal"),
        "rename": ("rename the conversation (args: new title)", "terminal"),
        "clear": ("clear and reset active context", "terminal"),
        "btw": (None, None), "config": (None, None), "permissions": (None, None),
        "agents": (None, None), "context": (None, None), "diff": (None, None),
        "mcp": (None, None), "hooks": (None, None), "help": (None, None),
    },
    # Gemini CLI: `gemini -p` takes slash commands headless or typed in a terminal. No built-in /goal or effort.
    "gemini": {
        "compress": ("summarize and compact the conversation", "any"),
        "clear": ("clear the conversation context", "terminal"),
        "memory": ("manage Gemini memory", "terminal"),
        "stats": ("show session token stats", "terminal"),
        "models": (None, None), "help": (None, None), "settings": (None, None), "auth": (None, None),
    },
}

OPEN_ENDED = {"claude", "opencode", "agy", "gemini"}     # (a name not listed may still be the session's own: passed on as it is)
# Commands explicitly NOT supported by a CLI (never passed through OPEN_ENDED as a fake slash command).
UNSUPPORTED = {"opencode": ("goal",), "gemini": ("goal",)}

NOTES = {
    "claude": ("Claude Code: a message goes into a running turn at once (send_message, queue: it takes it at its next "
               "step; steer: its own priority now, which cuts the running step short and takes the message at once). "
               "A slash command sent while a turn runs runs right after it. Model and permission mode change at once "
               "on a running turn (and in open terminal windows via Shift+Tab or in-place resume); effort from its next turn. Open in a terminal: typed into its tmux pane (or, on macOS, its Terminal.app/iTerm2 tab) when it "
               "runs in tmux, else through its own inbox (steer: priority now there too). Busy only means a turn is "
               "running (its transcript): background shells or subagents still going do not make it busy. A "
               "background or tmux/iTerm2 one can be stopped, and managed windows/tmux/iTerm2/Terminal.app can be closed with close=true. Title can be given at start."),
    "codex": ("Codex: one process per turn when I run it. queue: Codex's own queue (codex queue), taken as its next "
              "turn; steer: a turn I run has no steer from outside, so it is interrupted and resumed with the message. "
              "Open in its terminal (tmux, or Terminal.app/iTerm2 on macOS): typed in, and Enter there steers the running turn; else codex queue. "
              "Permission is the sandbox + approval policy (live-switchable in open terminals via /permissions or in-place resume). "
              "A tmux/iTerm2 terminal one can be interrupted with stop_session; desktop app sessions cannot."),
    "opencode": ("OpenCode: one process per turn when I run it. A session its TUI serves on a port gets the message "
                 "through that server, live (queue: it joins the running loop; steer: its abort, then the message), "
                 "and can be stopped there; else queue goes in as its next turn and steer interrupts and resumes. "
                 "Model is provider/model (list_models); effort is the model's variant (for example minimal, high, "
                 "max). A TUI with no port, no tmux and no Terminal.app/iTerm2 tab: nothing can be handed to it from here."),
    "agy": ("Antigravity: one process per turn; it has no steer and no queue from outside: queue goes in as its next "
            "turn, steer interrupts and resumes. No fork. Open in a terminal: typed in when it runs in tmux (or a Terminal.app/iTerm2 tab on macOS), "
            "else nothing can be handed to it from here. Permission mode changes live in open terminals via Shift+Tab "
            "(default, accept-edits, auto, plan) or in-place resume in the same window (--dangerously-skip-permissions for bypass)."),
    "gemini": ("Gemini CLI: one process per turn; queue goes in as its next turn, steer interrupts and resumes. "
               "No fork. Permission modes: default, auto_edit, yolo, plan. Open in a terminal: typed in when it "
               "runs in tmux, else nothing can be handed to it from here."),
}


def commands_line(cli):
    """One line for the guide: what run_command runs for this CLI, where."""
    table = COMMANDS.get(cli) or {}
    anywhere = [n for n, (_, w) in table.items() if w == "any"]
    typed = [n for n, (_, w) in table.items() if w == "terminal"]
    screen = [n for n, (_, w) in table.items() if w is None]
    unsupported = list(UNSUPPORTED.get(cli, ()))
    out = []
    if anywhere:
        out.append("run_command: " + ", ".join(anywhere) + ("; its own skills and custom commands by name"
                                                             if cli in OPEN_ENDED else ""))
    if typed:
        out.append(("only typed into its terminal: " if anywhere else "run_command only typed into its terminal: ")
                   + ", ".join(typed))
    if unsupported:
        out.append("not supported: " + ", ".join(unsupported))
    if screen:
        out.append("need its screen (not available): " + ", ".join(screen))
    return "Commands: " + "; ".join(out) + "." if out else ""


def guide(adapters):
    lines = ["## How the sessions work",
             "States in the index and in read_session: idle (nothing runs it; a message resumes it), running (I run it "
             "now), running-terminal (busy in a terminal or app on this machine), open-terminal (open there, idle), running? "
             "(its record is being written by something I cannot see: treated as busy). A session the caller started at a terminal "
             "and one I started are the same to me: listed, digested and read alike. During the call every active "
             "session's replies, edits, commits, failures, background results and turn ends come to me as updates "
             "(the line reads their transcripts; they never know about the call).",
             "One writer per session: I never resume a session that something else is running; a message for it goes "
             "through whatever runs it."]
    for name, a in adapters.items():
        eff = (", ".join(a.efforts) if a.efforts else
               ("the model's variant name" if getattr(a, "supports_effort", True) else "not supported"))
        lines.append(f"- {NOTES[name]} Effort: {eff}. Permission modes: {', '.join(a.permissions)}. {commands_line(name)}"
                     + ("" if a.installed() else " Not installed on this machine."))
    return "\n".join(lines)
