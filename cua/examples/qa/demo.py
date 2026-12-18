#!/usr/bin/env python3
"""Generate a pair of CUA reports using a real Chromium page.

Only the model responses are scripted. The judge reads the captured pixels,
without access to expected labels. Use isolated containers for benchmark targets.
"""

from __future__ import annotations

import asyncio
import io
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from cua_verifier import (
    AppTarget,
    MultimodalJudge,
    PydanticAiExplorer,
    load_rubric,
    run_cua,
    write_reward_outputs,
)
from PIL import Image
from pydantic_ai import BinaryImage
from pydantic_ai.messages import (
    ModelMessage,
    ModelRequest,
    ModelResponse,
    TextPart,
    ToolCallPart,
    UserPromptPart,
)
from pydantic_ai.models.function import AgentInfo, FunctionModel


def judge(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
    """Answer the runtime's binary tool from indicator colors before and after reload."""
    colors = []
    for message in messages:
        if isinstance(message, ModelRequest):
            for part in message.parts:
                if isinstance(part, UserPromptPart) and isinstance(part.content, list):
                    for item in part.content:
                        if isinstance(item, BinaryImage):
                            with Image.open(io.BytesIO(item.data)) as image:
                                colors.append(image.convert("RGB").getpixel((150, 50)))
    if len(colors) < 3 or colors[0] != (255, 0, 0) or (0, 128, 0) not in colors[1:-1]:
        raise RuntimeError(f"Missing initial or saved state: {colors}")
    passed = colors[-1] == (0, 128, 0)
    result = "green" if passed else "red"
    return ModelResponse(
        parts=[
            ToolCallPart(
                info.output_tools[0].name,
                {
                    "observed_before": "Red indicator",
                    "observed_after": f"Green after Save, {result} after reload",
                    "persistence_checked": True,
                    "passed": passed,
                    "failure_source": "none" if passed else "app_defect",
                    "reason": f"The indicator turned green on Save and was {result} after reload.",
                },
            )
        ]
    )


async def run(case_id: str, output: Path) -> None:
    """Serve one fixture on loopback and write normal runtime artifacts into output."""
    persist = {"working": "localStorage.saved = 'yes'", "forgetful": ""}[case_id]

    class Settings(BaseHTTPRequestHandler):
        """The two builds differ only in whether Save persists the setting."""

        def do_GET(self) -> None:
            """Serve the settings page to the fresh browser context."""
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            self.wfile.write(
                f"""
                <button style="width:90px;height:70px"
                  onclick="lamp.style.background='green';{persist}">Save</button>
                <div id="lamp" style="position:absolute;top:0;left:110px;width:100px;height:100px;background:red"></div>
                <script>if(localStorage.saved) lamp.style.background='green'</script>
            """.encode()
            )

    actions = iter(
        [
            ToolCallPart(
                "computer", {"actions": [{"type": "click", "x": 40, "y": 40}]}
            ),
            ToolCallPart("save_shot", {"criterion_id": "save", "label": "clicked"}),
            ToolCallPart("reload", {}),
            ToolCallPart("save_shot", {"criterion_id": "save", "label": "reloaded"}),
            TextPart(content="Saved and reloaded."),
        ]
    )

    def explore(_messages: list[ModelMessage], _info: AgentInfo) -> ModelResponse:
        """Issue the same sequence of real browser actions on each build."""
        return ModelResponse(parts=[next(actions)])

    with ThreadingHTTPServer(("127.0.0.1", 0), Settings) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            report = await run_cua(
                AppTarget(
                    url=f"http://127.0.0.1:{server.server_port}", width=480, height=320
                ),
                load_rubric(Path(__file__).with_name("settings.toml")),
                output,
                explorer=PydanticAiExplorer(FunctionModel(explore)),
                judge=MultimodalJudge(FunctionModel(judge)),
            )
            write_reward_outputs(report, output)
        finally:
            server.shutdown()


if __name__ == "__main__":
    root = Path(sys.argv[1])
    root.mkdir(parents=True, exist_ok=False)
    for case in ("working", "forgetful"):
        asyncio.run(run(case, root / case))
