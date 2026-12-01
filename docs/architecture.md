# Architecture

How a natural-language request turns into a change inside a running UE5 editor,
and why the pieces are shaped the way they are.

## Process layout

```
┌──────────────────────────────────┐
│  Python agent process (client)   │
│  ├── agent.py     core loop      │  → send → parse tool call → execute → feed back
│  ├── tools.py     31 tools       │  ← schema + validation + result trimming
│  ├── llm.py       LLM client     │  ← OpenAI-compatible (DeepSeek / OpenAI / GLM / Kimi)
│  └── backends/    two backends   │  ← remote_exec (real engine) / mock (fake engine)
└───────────────┬──────────────────┘
                │
                │ ① UDP multicast 239.0.0.1:6766 — ping to find editors
                │ ② pong arrives, carrying the editor's node_id
                │ ③ client opens a TCP *server* on a local port
                │ ④ UDP open_connection: "connect back to me at x:y"
                │ ⑤ editor connects out as a TCP client   ← direction is inverted
                │ ⑥ send command (Python source), receive command_result
┌───────────────▼──────────────────┐
│  UE5 editor's built-in Python    │
│  PythonScriptPlugin              │
│  ── unreal.* API                 │
└──────────────────────────────────┘
```

## Why the TCP direction is inverted

This is straight out of the engine source (`PythonScriptRemoteExecution.cpp`):

```cpp
CommandChannelSocket = FTcpSocketBuilder(...);
CommandChannelSocket->Connect(*CommandEndpoint.ToInternetAddr());
```

The editor dials *out*, so **the client must be the TCP server**. This is the
single easiest thing to get backwards.

## How results come back

Every operation is compiled into a self-contained Python source snippet, and the
snippet prints its result behind a sentinel prefix:

```python
print("@@UE5AGENT@@" + json.dumps({"ok": True, "result": {...}}))
```

The client's `_extract_payload()` pulls that line out of the log, scanning with
brace balancing so it does not swallow adjacent log output.

"Self-contained" is deliberate: the scope of a remotely executed command is not
guaranteed to be shared with the previous one, so nothing relies on leftover
variables.

## Why templates use `string.Template`, not `str.format`

The generated code is full of dict literals `{...}`, which collide with
format-placeholder syntax. A half-escaped template silently produced
`_result = {{"ok": False}}` — a set containing a dict — which raised
`TypeError: unhashable type: 'dict'` *before* the `try` block, so there was not
even an error payload. Every template now uses `string.Template`'s `$name`
placeholders, and a test pins down that no `$` leftovers or `{{` leaks survive.

## Why there is a fake `unreal` module in the tests

`compile()` proves syntax, not behaviour. `tests/fake_unreal.py` implements just
enough of the `unreal` module that generated snippets can be `exec`'d for real
against a fake level — which is how runtime errors get caught without an editor.

The stub deliberately copies the engine's *actual* shape, not a plausible one.
A fake `Texture2D` once exposed a `dimensions` property because that sounded
reasonable; offline tests passed and the real engine raised
`Failed to find property 'dimensions'` on the first live run. The rule is: if the
engine is weird, the stub is weird.

## Tool layer

Validation, result trimming (anything past 6000 characters is truncated with a
note explaining how to narrow the query), and error feedback all live in
`tools.py`. A failing tool never aborts the agent — it comes back as a
`role=tool` message so the model can correct its own arguments.
`test_tool_error_is_fed_back_and_model_can_recover` covers exactly that path.

Adding a tool touches one place. The MCP server reuses the same schemas rather
than keeping a second list.

## MCP server

The tool layer can be exposed over **Model Context Protocol** and attached to any
MCP client:

```json
{
  "mcpServers": {
    "ue5-agent": {
      "command": "python",
      "args": ["-m", "ue5_agent.mcp_server"],
      "cwd": "<absolute path to this repo>"
    }
  }
}
```

Two implementation details worth knowing:

- **stdout is the protocol channel — only JSON-RPC may appear there.** Any stray
  print breaks the client's parser, so progress logging in `ue5_remote.py` goes
  to stderr. Library code should not write to stdout at all. This bug sails
  through in-memory stream tests and only shows up with a real subprocess.
- **Tool failures are reported with `isError`, not as JSON-RPC errors.** The
  former lets the model read the message and correct itself; the latter makes the
  client believe the connection is broken and tear it down.

## Protocol quirks that will bite you

Two of them, both dug out of the engine source — see
[the five protocol traps](../README.md#five-protocol-traps-dug-out-of-the-engine-source)
in the README. Short version: `MulticastBindAddress` is reused as bind address,
join interface, and egress interface simultaneously (5.8 defaults it to
`127.0.0.1`), and pong is broadcast back to the multicast group rather than
unicast to the requester (so the client must issue `IP_ADD_MEMBERSHIP` and must
bind port 6766).
