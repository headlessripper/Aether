"""Aether's MCP bridge: lets AI agents (Claude Desktop, Claude Code, Codex, any MCP client) use Aether.

Agents launch it over stdio:  python aether_mcp.py
What an agent may do is set by scopes in Aether Studio > Agents ("agent_scopes" in settings.json):

  speak      read text aloud, stop                         allowed by default (harmless)
  screen     read the text on screen                       asks once per agent
  assistant  ask Aether's own assistant                    allowed
  pc         sound, brightness, apps, settings, status     asks once per agent
  files      search and read the user's files              asks once per agent
  web        search and read the web (Aether's browser)    allowed
  act        click, type and press keys in apps            off until turned on; asks once per agent; Esc stops

"ask" shows a Windows prompt naming the agent the first time it uses that scope; the answer is
remembered per agent ("agent_grants"). Every call is logged to agents-log.jsonl.

Implements MCP 2025-06-18 over stdio (JSON-RPC 2.0, one message per line): initialize,
tools/list, tools/call, ping. No network port is opened.
"""
from __future__ import annotations

import ctypes
import json
import os
import sys
import threading
import time
from pathlib import Path

os.environ.setdefault("CACTUS_TELEMETRY", "0")
os.environ.setdefault("HF_HUB_DISABLE_TELEMETRY", "1")
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
PROTOCOL = "2025-06-18"
SETTINGS = Path(os.environ["APPDATA"]) / "Zashiron/Aether/settings.json"
LOG = Path(os.environ.get("LOCALAPPDATA", ".")) / "Zashiron/Aether/agents-log.jsonl"

DEFAULT_SCOPES = {"speak": "allow", "screen": "ask", "assistant": "allow", "pc": "ask", "files": "ask", "web": "allow", "act": "off"}
SCOPE_TEXT = {
    "speak": "read text aloud", "screen": "read the text on your screen", "assistant": "ask Aether's assistant",
    "pc": "change your sound, brightness and settings and open apps", "files": "search and read your files",
    "web": "search the web", "act": "click, type and press keys in your apps",
}
# Which scope each skill module needs.
MODULE_SCOPE = {"system": "pc", "files": "files", "web": "web", "browser": "web", "act": "act", "screen": "screen", "aether": "speak"}

_out = sys.stdout
_lock = threading.Lock()
client = {"name": "an agent", "version": ""}


def send(msg: dict) -> None:
    with _lock:
        _out.write(json.dumps(msg, default=str) + "\n")
        _out.flush()


def settings() -> dict:
    try:
        return json.loads(SETTINGS.read_text(encoding="utf-8"))
    except Exception:
        return {}


def save_grant(agent: str, scope: str, ok: bool) -> None:
    s = settings()
    grants = s.setdefault("agent_grants", {})
    grants.setdefault(agent, {})[scope] = "allow" if ok else "deny"
    tmp = SETTINGS.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(s, indent=2), encoding="utf-8")
    os.replace(tmp, SETTINGS)


def allowed(scope: str) -> bool:
    s = settings()
    policy = {**DEFAULT_SCOPES, **s.get("agent_scopes", {})}.get(scope, "off")
    if policy == "off":
        return False
    agent = client["name"]
    grant = s.get("agent_grants", {}).get(agent, {}).get(scope)
    if policy == "allow" or grant == "allow":
        return True
    if grant == "deny":
        return False
    ok = prompt(f"{agent} wants to {SCOPE_TEXT[scope]} through Aether.\n\nAllow this agent to do that from now on? "
                "You can change it in Aether Studio > Agents.")
    save_grant(agent, scope, ok)
    return ok


def prompt(text: str) -> bool:
    MB_YESNO, MB_ICONQUESTION, MB_TOPMOST, MB_SETFOREGROUND = 0x4, 0x20, 0x40000, 0x10000
    return ctypes.windll.user32.MessageBoxW(None, text, "Aether", MB_YESNO | MB_ICONQUESTION | MB_TOPMOST | MB_SETFOREGROUND) == 6


def log(tool: str, args: dict, ok: bool, note: str = "") -> None:
    try:
        LOG.parent.mkdir(parents=True, exist_ok=True)
        with LOG.open("a", encoding="utf-8") as f:
            f.write(json.dumps({"at": time.strftime("%Y-%m-%d %H:%M:%S"), "agent": client["name"], "tool": tool,
                                "args": {k: (str(v)[:200]) for k, v in (args or {}).items()}, "ok": ok, "note": note}) + "\n")
    except Exception:
        pass


# ---------------------------------------------------------------- tools

_skills = None
_brain = None


def skills():
    global _skills
    if _skills is None:
        import skills as pkg
        pkg.ask_user = lambda q: prompt(f"{client['name']} (through Aether): {q}")
        _skills = pkg.load()
    return _skills


def scope_of(name: str) -> str:
    sk = skills()[name]
    module = sk.fn.__module__.rsplit(".", 1)[-1]
    if module == "act" and sk.risk == "read":
        return "screen"  # looking at windows is seeing, not acting
    return MODULE_SCOPE.get(module, "assistant")


def tools() -> list[dict]:
    out = [{
        "name": "ask_aether",
        "description": "Ask Aether, the assistant built into this Windows PC, to do or answer something in plain words. It "
                       "can control the PC, find and read files, search the web and read aloud, and runs fully on this PC.",
        "inputSchema": {"type": "object", "properties": {"request": {"type": "string", "description": "What to do or ask."}},
                        "required": ["request"]},
        "annotations": {"title": "Ask Aether", "openWorldHint": True},
    }, {
        "name": "speak",
        "description": "Say text out loud in Aether's natural voice on this PC (it stops if the user talks over it).",
        "inputSchema": {"type": "object", "properties": {"text": {"type": "string"}}, "required": ["text"]},
        "annotations": {"title": "Speak", "readOnlyHint": False, "destructiveHint": False},
    }]
    for name, sk in skills().items():
        if name in ("read_aloud",):
            continue  # "speak" above
        schema = {k: v for k, v in sk.schema.items() if k not in ("name", "description", "triggers")}
        params = schema.get("parameters") or {"type": "object", "properties": {}}
        out.append({
            "name": name,
            "description": sk.schema.get("description", ""),
            "inputSchema": params,
            "annotations": {"readOnlyHint": sk.risk == "read", "destructiveHint": sk.risk == "act", "title": name.replace("_", " ").capitalize()},
        })
    s = settings()
    policy = {**DEFAULT_SCOPES, **s.get("agent_scopes", {})}
    return [t for t in out if policy.get(tool_scope(t["name"]), "off") != "off"]


def tool_scope(name: str) -> str:
    if name == "ask_aether":
        return "assistant"
    if name == "speak":
        return "speak"
    return scope_of(name) if name in skills() else "off"


def text_result(data, error: bool = False) -> dict:
    text = data if isinstance(data, str) else json.dumps(data, ensure_ascii=False, default=str)
    return {"content": [{"type": "text", "text": text}], "isError": error}


def call(name: str, args: dict) -> dict:
    scope = tool_scope(name)
    if scope == "off" or not allowed(scope):
        log(name, args, False, "not allowed")
        return text_result(f"The user hasn't allowed agents to {SCOPE_TEXT.get(scope, 'use this')} through Aether. "
                           "They can turn it on in Aether Studio > Agents.", True)
    try:
        if name == "speak":
            from skills.aether import send_to_core
            ok = send_to_core({"op": "speak", "text": args.get("text", "")})
            result = {"message": "Speaking."} if ok else {"error": "Aether isn't running."}
        elif name == "ask_aether":
            result = {"answer": ask(args.get("request", ""))}
        else:
            result = skills()[name].call(args or {})
            result = result if isinstance(result, dict) else {"result": result}
    except Exception as e:
        result = {"error": f"{type(e).__name__}: {e}"}
    bad = isinstance(result, dict) and "error" in result
    log(name, args, not bad)
    return text_result(result, bad)


def ask(request: str) -> str:
    """Aether's own assistant, in this process (loaded on first use), sharing the one conversation."""
    global _brain
    import aether_brain
    if _brain is None:
        aether_brain.emit = lambda *a, **k: None   # its events are for Studio; here only the answer matters
        _brain = aether_brain.Brain()
    return _brain.ask(request, f"mcp{int(time.time())}", source=f"agent:{client['name']}")


# ---------------------------------------------------------------- JSON-RPC

def handle(msg: dict) -> dict | None:
    method, mid = msg.get("method"), msg.get("id")
    params = msg.get("params") or {}
    if method == "initialize":
        info = params.get("clientInfo") or {}
        client["name"] = str(info.get("name") or "an agent")[:60]
        client["version"] = str(info.get("version") or "")
        return {"jsonrpc": "2.0", "id": mid, "result": {
            "protocolVersion": params.get("protocolVersion") if params.get("protocolVersion") in ("2025-06-18", "2025-03-26", "2024-11-05") else PROTOCOL,
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": {"name": "aether", "title": "Aether", "version": "0.1.0"},
            "instructions": "Aether is the user's Windows assistant. Use speak to talk to the user out loud, read_screen to see "
                            "what they're looking at, ask_aether for anything about their PC, files or the web. Some tools "
                            "need the user's permission the first time; if one is refused, don't retry it.",
        }}
    if method == "ping":
        return {"jsonrpc": "2.0", "id": mid, "result": {}}
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": mid, "result": {"tools": tools()}}
    if method == "tools/call":
        return {"jsonrpc": "2.0", "id": mid, "result": call(params.get("name", ""), params.get("arguments") or {})}
    if method and method.startswith("notifications/"):
        return None
    if mid is not None:
        return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": f"Unknown method {method}"}}
    return None


def main() -> None:
    global _out
    sys.stdin.reconfigure(encoding="utf-8")
    _out = sys.stdout
    _out.reconfigure(encoding="utf-8")
    sys.stdout = sys.stderr  # nothing but protocol on stdout
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except Exception:
            send({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}})
            continue
        if isinstance(msg, list):
            replies = [r for r in (handle(m) for m in msg) if r]
            if replies:
                send(replies)  # type: ignore[arg-type]
            continue
        # Calls can take a while (the assistant); answer them on their own thread so pings still work.
        if msg.get("method") == "tools/call":
            threading.Thread(target=lambda m=msg: (r := handle(m)) and send(r), daemon=True).start()
        else:
            r = handle(msg)
            if r:
                send(r)


if __name__ == "__main__":
    main()
