# The two rivals (LiveKit Agents 1.9.0, Pipecat 1.17.0)

Both are an "eyes and hands" voice agent on a Codex working session, each built the way its own framework documents an
agent with long-running tools. Both share, unchanged: the ears and mouth and turn-taking of the earlier comparison
(`stacks/lk`, `stacks/pc`: Parakeet, Pocket TTS, LiveKit turn detector v1-mini + Silero VAD + interruption "vad";
Pipecat Silero VAD + Smart Turn v3 defaults), the brain (`goal/common/codex_brain.think`, Codex CLI `gpt-6-luna`,
read-only, in the working session's folder), and the tool bodies (`goal/common/rival_tools.py`: `send`, `check`,
`follow`, `watch_unclaimed`). Source line numbers below are of the installed packages in `venvs/lk` and `venvs/pc`
(`.../site-packages/livekit/agents/...`, `.../site-packages/pipecat/...`).

Run: `RUN=<dir> WS_ID=<thread> WS_DIR=<repo> [GOAL_HOME=...] [GOAL_MODEL=gpt-6-luna] benchmarks/goal/stacks/<lk|pc>/run.sh`
(normally through `benchmarks/goal/harness/run_case.py`, see `../README.md`). Logs in `$RUN`:
`lk-server.log`/`lk-agent.log` or `pc-bot.log`, `brain.jsonl` (one line per brain call), `agent-events.jsonl`
(`heard`, `tool_call`, `tool_result`, `progress`, `proactive`, `say`, `interrupted`; epoch `t`).

## Rival L: LiveKit (`goal/stacks/lk/agent.py`)

| Part | Built as | Documented pattern |
|---|---|---|
| Brain seam | `CodexLLM(llm.LLM)` + `LLMStream._run`: ChatContext items -> `turns` (user=caller, assistant=me, function_call=tool_call, function_call_output=tool_result, other system messages=note; the agent's own instructions are passed as `instructions`), then one `ChatChunk` with the `say` text and one with `FunctionToolCall(name, arguments=json, call_id)`. `tool_choice="none"` -> no tools offered to the brain. | custom LLM plugin (`llm/llm.py`: `LLM.chat`, `LLMStream`, `ChatChunk`, `ChoiceDelta`, `FunctionToolCall`) |
| `send_to_session(message)` | `@function_tool` method with `RunContext`; posts, then `await ctx.update("Passed on ...")`, then per `follow()` item: progress -> `await ctx.update(text)`, final -> `return text`. On the Agent (activity-scoped executor), `on_duplicate="allow"` (default). | async tools, https://docs.livekit.io/agents/logic/tools/async/ ; delegation, https://docs.livekit.io/agents/logic/patterns/subagent-delegation/ |
| `check_session()` | plain `@function_tool` returning `check()` | function tools |
| Proactive (work no tool follows) | background task `watch_unclaimed(on_done)`; `on_done` -> `session.generate_reply(instructions=text)` | `AgentSession.generate_reply` (the documented generic way to speak outside a user turn) |
| Greeting | `Agent.on_enter` -> `session.generate_reply(instructions=GREET)` | as in the docs' examples |
| Events | `conversation_item_added` (user -> heard; interrupted assistant -> interrupted); `tts_node` override (pass-through to `Agent.default.tts_node`) -> say | |

How the async tool behaves in 1.9.0 (read in the source):
- `RunContext.update` (`voice/events.py:181`): the first call resolves the dispatch future with the message
  (`events.py:263`), so `_ToolExecutor.execute` returns it as the tool's output (`voice/tool_executor.py:511`) and the
  LLM runs at once on it, wrapped in `UPDATE_TEMPLATE` (`tool_executor.py:47`). Later updates are queued with
  `tool_choice="none"` (`events.py:267`); the final return is queued with tools allowed (`tool_executor.py:441`).
- Queued updates and the final result are inserted into the chat context at once, then delivered by
  `_deliver_reply`, which waits for `session.wait_for_idle()` (`tool_executor.py:602-604`): agent not speaking AND user
  not speaking (`voice/agent_activity.py:2243`, user silence at `:2296`), then `session.generate_reply(...)` with the
  "New results arrived ..." instructions (`tool_executor.py:71`, `:690`). An interrupted delivery is not rescheduled
  (`tool_executor.py:730`, "TODO(long): reschedule interrupted replies?"), but the result stays in the chat context.
- Each update after the first, and the final, costs one more brain call (a generated reply); each first update costs
  one too (the LLM step after the tool output). With Codex as the brain each is a whole `codex exec` (seconds).

What the documented pattern cannot do or does differently:
- No documented hook for outside events (work started at the keyboard, or by an earlier call) other than
  `session.generate_reply(instructions=...)`. Unlike async-tool replies it does NOT wait for idle: it schedules the
  speech immediately (`agent_session.py:1687`, `:1768` -> `agent_activity.py:1874`, `:1975`). If the caller is
  speaking, the reply is still generated, and as soon as it is the current speech the ongoing VAD speech interrupts it
  (`agent_activity.py:2702-2717` -> `_interrupt_by_audio_activity` `:2565`, pause at `:2612` or interrupt at `:2630`).
  The instructions live only in a per-reply copy of the chat context (`agent_activity.py:3840` copy, `:3855` system
  message), so a proactive note cut off before it is spoken leaves nothing in the context: the event is lost unless
  the caller asks (check_session).
- The tool's progress is voiced only through the LLM (a generated reply per update), never verbatim; there is no
  per-update choice to stay silent other than `ctx.update(..., silent=True)` (not used: the docs' pattern voices
  updates).
- One tool task per call: a second `send_to_session` while one runs starts a second follower (duplicates allowed);
  `on_duplicate="confirm"/"reject"` would change that (not used, to keep the docs' default).

## Rival P: Pipecat (`goal/stacks/pc/bot.py`)

| Part | Built as | Documented pattern |
|---|---|---|
| Brain seam | `CodexLLM(LLMService)` built like `services/openai/base_llm.py`: on `LLMContextFrame` push `LLMFullResponseStartFrame`, `_push_llm_text(say)`, `run_function_calls([FunctionCallFromLLM(...)])`, `LLMFullResponseEndFrame`. Messages -> `turns` (user=caller, assistant=me / tool_call, tool=tool_result, system/developer=note; async-tool payloads passed as Pipecat wrote them). Instructions = the service's composed `system_instruction`: `rival_tools.INSTRUCTIONS` + Pipecat's own `ASYNC_TOOL_INSTRUCTIONS` (`processors/aggregators/async_tool_messages.py:110`), which Pipecat appends while an async tool is registered (`services/llm_service.py:535`, `:1051`), exactly what it sends any LLM. `tool_choice="none"` -> no tools. | custom `LLMService` |
| `send_to_session` | `FunctionSchema(..., handler=send_to_session)` in the context's `ToolsSchema` (auto-registered, `llm_service.py:1221`); handler decorated `@tool_options(cancel_on_interruption=False)` (`adapters/llm/schemas/direct_function.py:294`, `:346`). Posts, `result_callback("Passed on ...", properties=FunctionCallResultProperties(is_final=False))`, one more per progress item, final `result_callback(text)`. | async function calls, `examples/function-calling/function-calling-openai-async.py` |
| `check_session` | same schema route, default options (sync call) | function calling |
| Proactive | `watch_unclaimed(on_done)` started at client connect; `on_done` -> `worker.queue_frames([LLMMessagesAppendFrame([{"role": "system", "content": text}], run_llm=True)])` | `LLMMessagesAppendFrame(run_llm=True)` |
| Greeting | at `on_client_connected`: a system message (GREET) added to the context, then `LLMRunFrame()`. The message stays in the context for the whole call (LiveKit's `generate_reply(instructions=)` does not persist), so GREET in both stacks says "greet once ... never greet again"; with the first wording ("Greet them in one short sentence") the brain re-greeted on every Pipecat turn in the first smoke call. | as in the examples |
| Events | brain seam (heard = new user messages handed to the brain); a pass-through `Tap` between LLM and TTS (say = LLM text per response; interrupted = `InterruptionFrame` while the bot speaks) | |

How the async call behaves in 1.17.0 (read in the source):
- `cancel_on_interruption=False` makes it async (`llm_service.py:2212`); interruptions cancel only calls with
  `cancel_on_interruption=True` (`llm_service.py:1289-1291`). The assistant aggregator writes a "started" placeholder
  tool message (`processors/aggregators/llm_response_universal.py:2308`, `:2332`); each `is_final=False` result is a
  developer message (`:2459`); the final result replaces the placeholder or, if the conversation moved on, is a
  developer message (`:2498`). Each result with a value asks for a new LLM run (`:2385-2411`) -> one brain call per
  progress item and per final.
- The run is held while the bot speaks (`_maybe_push_context`, `:2425`, `:2453`; pushed at `BotStoppedSpeaking`,
  `:2119`) and owed while the user speaks; the run the user's turn brings settles it (`:1936`).

What the documented pattern cannot do or does differently:
- `LLMMessagesAppendFrame(run_llm=True)` is treated like a tool result (`llm_response_universal.py:2238-2251`): held
  while the bot speaks, deferred to the user's turn while the user speaks (`:2251`). Unlike LiveKit's
  `generate_reply(instructions=)`, the message is written into the context at once, so a proactive note is never lost;
  but if the user is speaking it is not spoken by itself: it reaches the brain together with the user's words.
- An interruption drops the deferred push waiting for the bot to stop (`:2267`); the note stays in the context and is
  seen on the next run.
- Progress is voiced only through the LLM (each result runs inference); no verbatim relay.
- The model also gets Pipecat's async-tool guidance in its instructions (above), which LiveKit does not add (LiveKit
  instead wraps each update in `UPDATE_TEMPLATE` and each delivery in a "New results arrived" instruction). Both are
  each framework's own documented glue and are left in.

## Shared tool bodies, both rivals

`send()` marks the message as followed before posting (`rival_tools.py:54-64`), so `watch_unclaimed` leaves a turn a
tool is following to the tool; anything else that finishes on the session after the call started is announced
proactively. `follow()` reports progress at most every 15 s and gives up after 900 s.
