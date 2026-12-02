import json
import os
import unittest
from unittest import mock

from cloudmod.llm import LLMError, LLMResponse, OpenAICompatibleLLM, ToolCall

RESPONSE = {
    "choices": [
        {
            "message": {
                "content": "Reading the template.",
                "tool_calls": [
                    {
                        "id": "call_1",
                        "type": "function",
                        "function": {
                            "name": "read_file",
                            "arguments": '{"path": "stack.yaml"}',
                        },
                    },
                    {
                        "id": "call_2",
                        "type": "function",
                        "function": {"name": "validate", "arguments": "{bad"},
                    },
                ],
            }
        }
    ],
    "usage": {"prompt_tokens": 120, "completion_tokens": 30},
}


class ParseTests(unittest.TestCase):
    def test_parses_tool_calls_and_usage(self):
        llm = OpenAICompatibleLLM("http://x", "m")
        with mock.patch.object(llm, "_post", return_value=RESPONSE):
            resp = llm.chat([], [])
        self.assertEqual(resp.content, "Reading the template.")
        self.assertEqual(resp.tool_calls[0].name, "read_file")
        self.assertEqual(resp.tool_calls[0].arguments, {"path": "stack.yaml"})
        self.assertIn("__invalid_json__", resp.tool_calls[1].arguments)
        self.assertEqual(
            (resp.prompt_tokens, resp.completion_tokens), (120, 30)
        )

    def test_assistant_message_round_trip(self):
        msg = LLMResponse(
            "hi", [ToolCall("c1", "list_files", {"path": "."})]
        ).as_message()
        self.assertEqual(msg["role"], "assistant")
        call = msg["tool_calls"][0]
        self.assertEqual(
            json.loads(call["function"]["arguments"]), {"path": "."}
        )


class FromEnvTests(unittest.TestCase):
    def test_preset_requires_key(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            with self.assertRaises(LLMError):
                OpenAICompatibleLLM.from_env("groq")

    def test_ollama_needs_no_key(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            llm = OpenAICompatibleLLM.from_env("ollama")
        self.assertIn("11434", llm.base_url)

    def test_env_overrides(self):
        env = {
            "CLOUDMOD_BASE_URL": "http://localhost:8000/v1",
            "CLOUDMOD_MODEL": "my-model",
            "CLOUDMOD_API_KEY": "k",
        }
        with mock.patch.dict(os.environ, env, clear=True):
            llm = OpenAICompatibleLLM.from_env("openai")
        self.assertEqual(llm.base_url, "http://localhost:8000/v1")
        self.assertEqual(llm.model, "my-model")


if __name__ == "__main__":
    unittest.main()
