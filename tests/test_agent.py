import unittest

from cloudmod.agent import Agent, AgentConfig
from cloudmod.llm import LLMResponse, ScriptedLLM
from cloudmod.tasks import get_task

from .helpers import RepoTestCase, call

DEPRECATED = "apiVersion: extensions/v1beta1\nkind: Ingress\n"
FIX = {
    "path": "ing.yaml",
    "old": "extensions/v1beta1",
    "new": "networking.k8s.io/v1",
}


class AgentLoopTests(RepoTestCase):
    files = {"ing.yaml": DEPRECATED}

    def run_agent(self, script, **config):
        llm = ScriptedLLM(script)
        agent = Agent(
            llm, self.sb, get_task("k8s-api-upgrade"), AgentConfig(**config)
        )
        return agent.run(), llm

    def test_finish_is_gated_on_validation(self):
        result, llm = self.run_agent(
            [
                call("finish", 1, summary="premature"),
                call("edit_file", 2, **FIX),
                call("finish", 3, summary="Upgraded the Ingress"),
            ]
        )
        self.assertEqual(result.status, "success")
        self.assertEqual(result.summary, "Upgraded the Ingress")
        self.assertEqual(result.changed_files, ["ing.yaml"])
        self.assertIn("+apiVersion: networking.k8s.io/v1", result.diff)
        rejected = llm.calls[1][-1]["content"]
        self.assertIn("Cannot finish yet", rejected)

    def test_gives_up_after_repeated_failed_finishes(self):
        script = [call("finish", i, summary="x") for i in range(5)]
        result, _ = self.run_agent(script, max_finish_attempts=3)
        self.assertEqual(result.status, "validation_failed")
        self.assertFalse(result.validation.ok)

    def test_stops_when_model_stops_using_tools(self):
        result, _ = self.run_agent([LLMResponse("I think I'm done.")] * 4)
        self.assertEqual(result.status, "error")

    def test_max_steps(self):
        result, _ = self.run_agent(
            [call("list_files", i) for i in range(10)], max_steps=3
        )
        self.assertEqual(result.status, "max_steps")
        self.assertEqual(result.steps, 3)

    def test_source_repo_is_never_modified(self):
        self.run_agent([call("edit_file", 1, **FIX)])
        self.assertEqual((self.repo / "ing.yaml").read_text(), DEPRECATED)

    def test_old_tool_output_is_elided_under_budget(self):
        (self.sb.root / "big.txt").write_text("x" * 5000)
        script = [call("read_file", i, path="big.txt") for i in range(6)]
        llm = ScriptedLLM(script)
        agent = Agent(
            llm,
            self.sb,
            get_task("k8s-api-upgrade"),
            AgentConfig(
                max_steps=6, context_char_budget=12000, keep_recent_messages=2
            ),
        )
        agent.run()
        last_context = llm.calls[-1]
        elided = [
            m
            for m in last_context
            if m["role"] == "tool" and m["content"].startswith("[elided")
        ]
        self.assertTrue(elided)


if __name__ == "__main__":
    unittest.main()
