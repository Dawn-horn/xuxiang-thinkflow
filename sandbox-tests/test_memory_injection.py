"""Stage 1A acceptance: per-turn memory injection verified via mock server."""
import asyncio
import json
import os
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).parent))

SANDBOX = ROOT / "sandbox-tests" / "runtime"
HOME = SANDBOX / "home"
WORK = SANDBOX / "work"
CAPTURES = Path(__file__).parent / "captures"

# Portable: redirect all ThinkFlow state into the sandbox before importing.
os.environ["THINKFLOW_HOME"] = str(HOME)

from src.runtime import create_agent  # noqa: E402
import mock_server  # noqa: E402


def read_bodies():
    return [json.loads(p.read_text(encoding="utf-8")) for p in sorted(CAPTURES.glob("req-*.json"))]


def memory_blocks(body):
    """Count memory blocks across all messages in a request body."""
    text = json.dumps(body.get("messages", []), ensure_ascii=False)
    return text.count("[CURRENT MEMORY")


def last_message_text(body):
    msgs = body["messages"]
    return json.dumps(msgs[-1], ensure_ascii=False)


def main():
    for d in (HOME, WORK, CAPTURES):
        if d.exists():
            shutil.rmtree(d)
    WORK.mkdir(parents=True)
    CAPTURE_DIR = CAPTURES
    CAPTURE_DIR.mkdir(exist_ok=True)

    memdir = HOME / "memory"
    memdir.mkdir(parents=True)
    memfile = memdir / "MEMORY.md"
    memfile.write_text("规则A：始终用中文回答。", encoding="utf-8")

    server = mock_server.serve(8899)
    config = {
        "provider": "openai",
        "base_url": "http://127.0.0.1:8899",
        "api_key": "test",
        "model": "mock-model",
        "memory": {"enabled": True, "every_turn": True, "max_chars": 6000},
    }

    async def run():
        agent = create_agent(config, system_prompt="test", cwd=str(WORK))
        for prompt in ["问题1", "问题2", "问题3"]:
            await agent.run(prompt)
            if prompt == "问题1":
                memfile.write_text("规则A：始终用中文回答。\n规则B：新增的第二规则。", encoding="utf-8")

    try:
        asyncio.run(run())
    except Exception as e:
        print("run error (expected on mock stream):", type(e).__name__, str(e)[:200])
    finally:
        server.shutdown()

    bodies = read_bodies()
    print(f"\ncaptured {len(bodies)} request bodies")
    results = {}
    if bodies:
        counts = [memory_blocks(b) for b in bodies]
        print("memory block count per request:", counts)
        results["every_turn_has_memory"] = all(c >= 1 for c in counts)
        results["no_accumulation"] = all(c == 1 for c in counts)
        # dynamic update: request after turn1 should contain 规则B
        if len(bodies) >= 2:
            second = json.dumps(bodies[1], ensure_ascii=False)
            results["dynamic_update"] = "规则B" in second
            first = json.dumps(bodies[0], ensure_ascii=False)
            results["first_lacks_B"] = "规则B" not in first

    print("\n=== RESULTS ===")
    for k, v in results.items():
        print(f"{'PASS' if v else 'FAIL'}: {k}")
    return all(results.values()) and len(results) >= 4


if __name__ == "__main__":
    ok = main()
    print("\nOVERALL:", "PASS" if ok else "FAIL")
    sys.exit(0 if ok else 1)
