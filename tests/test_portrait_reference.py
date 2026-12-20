"""Unit tests for the single-turn Playwright portrait-image workflow."""

import asyncio
from base64 import b64encode
from dataclasses import dataclass
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import uuid
from urllib.parse import parse_qs, urlparse

from PIL import Image

from agent import web_session
from agent.mcp_client import MCPServerConfig
from agent.portrait_reference import PLAN_PROMPT, SELECT_PROMPT
from agent.settings import Settings
from agent.web_images import IMAGE_TOOL, WebImages


@dataclass
class Chunk:
    choices: list
    usage: object = None


class FakeLLM:
    def __init__(self, *, named=True, index=0):
        self.named = named
        self.index = index
        self.calls = []
        self.selection_calls = 0

    async def stream_chat(self, messages, **kwargs):
        instruction = messages[0]["content"]
        self.calls.append(messages)
        if instruction == PLAN_PROMPT:
            result = {
                "named_person": self.named,
                "search_query": "Marie Curie portrait",
            }
            usage = (11, 3)
        else:
            assert instruction == SELECT_PROMPT
            self.selection_calls += 1
            content = messages[-1]["content"]
            assert content[1]["image_url"]["url"].startswith("data:image/jpeg;base64,")
            result = {"index": self.index}
            usage = (13, 4)
        yield Chunk([type("Choice", (), {"delta": type("Delta", (), {"content": json.dumps(result)})()})()])
        yield Chunk([], type("Usage", (), {"prompt_tokens": usage[0], "completion_tokens": usage[1]})())

    async def close(self):
        return None


class FakeMCP:
    def __init__(self, output_dir: Path, image_bytes: bytes):
        self.output_dir = output_dir
        self.image_bytes = image_bytes
        self.browser_calls = []
        self.image_calls = []
        self.tools = [
            {"type": "function", "function": {"name": IMAGE_TOOL}},
            {"type": "function", "function": {"name": "playwright__browser_navigate"}},
            {"type": "function", "function": {"name": "playwright__browser_evaluate"}},
        ]

    def has_tool(self, name):
        return any(tool["function"]["name"] == name for tool in self.tools)

    async def call_tool(self, name, arguments):
        if name == "playwright__browser_navigate":
            query = parse_qs(urlparse(arguments["url"]).query).get("q", [""])[0]
            assert urlparse(arguments["url"]).hostname == "www.bing.com"
            assert "Marie Curie" in query
            self.browser_calls.append(name)
            return "Image results"
        if name == "playwright__browser_evaluate":
            self.browser_calls.append(name)
            encoded = b64encode(self.image_bytes).decode("ascii")
            results = [{
                "title": "Marie Curie portrait",
                "page": "https://example.org/marie-curie",
                "image": encoded,
            }]
            return "### Result\n" + json.dumps(results) + "\n### Ran Playwright code\n"
        assert name == IMAGE_TOOL
        input_paths = [Path(path) for path in arguments.get("inputImagePaths", [])]
        assert all(path.is_file() and path.read_bytes() == self.image_bytes for path in input_paths)
        self.image_calls.append((arguments, input_paths))
        self.output_dir.mkdir(parents=True, exist_ok=True)
        output = self.output_dir / arguments["fileName"]
        output.write_bytes(self.image_bytes)
        return json.dumps({"resource": {"uri": output.as_uri()}})

    async def __aexit__(self, *args):
        return None


def image_bytes(color=(255, 220, 120)):
    from io import BytesIO

    buffer = BytesIO()
    Image.new("RGB", (32, 32), color).save(buffer, format="JPEG")
    return buffer.getvalue()


class PortraitWorkflowTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        root = Path(self.temp_dir.name)
        self.photo = image_bytes()
        self.llm = FakeLLM()
        self.mcp = FakeMCP(root / "generated-images", self.photo)
        self.config_patch = patch.object(
            web_session,
            "load_server_configs",
            return_value=[
                MCPServerConfig(
                    "mcp-image", "node", [], {"IMAGE_OUTPUT_DIR": str(root / "generated-images")}
                )
            ],
        )
        self.config_patch.start()
        self.addCleanup(self.config_patch.stop)
        self.manager = web_session.WebSessionManager(
            Settings("fake", "https://invalid.example/v1", "vision-model", "test"),
            root / "conversations.sqlite3",
        )
        self.manager._llm = self.llm
        self.manager._mcp = self.mcp
        self.session_id = await self.manager.create_session()
        self.addAsyncCleanup(self.manager.cleanup)

    def test_image_request_detection_does_not_capture_regular_questions_or_code(self):
        self.assertTrue(web_session.IMAGE_REQUEST.match("生成一张人物海报"))
        self.assertTrue(web_session.IMAGE_REQUEST.match("画一个人物"))
        self.assertFalse(web_session.IMAGE_REQUEST.match("画图的 MCP 是什么？"))
        self.assertFalse(web_session.IMAGE_REQUEST.match("生成一个 Python 脚本"))

    async def events(self, prompt, *, image_mode=True, image_ids=None):
        iterator = await self.manager.start_chat(
            self.session_id, prompt, image_ids, image_mode=image_mode,
        )
        return [event async for event in iterator]

    async def test_named_person_is_searched_checked_and_generated_in_one_turn(self):
        events = await self.events("生成一张居里夫人在实验室的肖像海报")
        self.assertEqual([value for name, value in events if name == "status"], ["reference", "image"])
        self.assertEqual(self.mcp.browser_calls, ["playwright__browser_navigate", "playwright__browser_evaluate"])
        self.assertEqual(len(self.mcp.image_calls), 1)
        arguments, image_paths = self.mcp.image_calls[0]
        self.assertEqual(len(image_paths), 1)
        self.assertIn("recognizable appearance", arguments["prompt"])
        self.assertEqual([name for name, _ in events if name == "image"], ["image"])
        self.assertEqual(events[-1][0], "done")
        saved = self.manager.get_session(self.session_id)
        reference = saved["messages"][-1]["references"][0]
        self.assertEqual(reference["title"], "Marie Curie portrait")
        self.assertEqual(reference["source"], "https://example.org/marie-curie")
        self.assertEqual(saved["metrics"]["turn"]["calls"], 2)
        self.assertEqual(saved["metrics"]["turn"]["prompt"], 24)
        self.assertTrue(self.manager.images.find(self.session_id, reference["id"]).is_file())
        self.assertEqual(self.llm.selection_calls, 1)

        reloaded = web_session.WebSessionManager(
            Settings("fake", "https://invalid.example/v1", "vision-model", "test"),
            Path(self.temp_dir.name) / "conversations.sqlite3",
        )
        try:
            restored = reloaded.get_session(self.session_id)
            self.assertEqual(restored["messages"][-1]["references"][0]["title"], "Marie Curie portrait")
            self.assertTrue(reloaded.images.find(self.session_id, reference["id"]).is_file())
        finally:
            await reloaded.cleanup()

    async def test_generic_image_skips_browser_search(self):
        self.llm.named = False
        events = await self.events("生成一张橙色圆形图标")
        self.assertEqual(events[-1][0], "done")
        self.assertEqual(self.mcp.browser_calls, [])
        self.assertEqual(self.mcp.image_calls[0][1], [])

    async def test_unverified_namesake_does_not_generate(self):
        self.llm.index = None
        events = await self.events("生成一张居里夫人的肖像海报")
        self.assertEqual(events[-1][0], "done")
        self.assertIn("本轮未生成", events[-1][1])
        self.assertEqual(self.mcp.browser_calls, ["playwright__browser_navigate", "playwright__browser_evaluate"])
        self.assertEqual(self.mcp.image_calls, [])

    async def test_uploaded_reference_bypasses_search(self):
        reference = self.manager.images.save(self.session_id, self.photo)
        events = await self.events(
            "把背景改成日落", image_ids=[reference.name],
        )
        self.assertEqual(events[-1][0], "done")
        self.assertEqual(self.mcp.browser_calls, [])
        self.assertEqual(self.mcp.image_calls[0][1], [reference])


if __name__ == "__main__":
    unittest.main()
