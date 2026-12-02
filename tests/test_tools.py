import unittest

from cloudmod.tools import ToolRegistry, build_file_tools

from .helpers import RepoTestCase


class ToolTests(RepoTestCase):
    files = {
        "a.tf": 'variable "x" {}\nvariable "y" {}\n',
        "k8s/app.yaml": "apiVersion: v1\nkind: Service\n",
    }

    def setUp(self):
        super().setUp()
        self.tools = ToolRegistry()
        for tool in build_file_tools(self.sb):
            self.tools.register(tool)

    def test_schemas_are_openai_function_tools(self):
        for schema in self.tools.schemas():
            self.assertEqual(schema["type"], "function")
            self.assertIn("parameters", schema["function"])

    def test_list_and_filter(self):
        self.assertIn("k8s/app.yaml", self.tools.call("list_files", {}))
        only_tf = self.tools.call("list_files", {"pattern": "*.tf"})
        self.assertIn("a.tf", only_tf)
        self.assertNotIn("app.yaml", only_tf)

    def test_read_with_line_range(self):
        out = self.tools.call(
            "read_file", {"path": "a.tf", "start_line": 2, "end_line": 2}
        )
        self.assertIn('variable "y"', out)
        self.assertNotIn('variable "x"', out)

    def test_write_then_edit(self):
        self.tools.call("write_file", {"path": "new/b.tf", "content": "x"})
        self.assertEqual((self.sb.root / "new/b.tf").read_text(), "x")
        out = self.tools.call(
            "edit_file", {"path": "a.tf", "old": '"y"', "new": '"z"'}
        )
        self.assertTrue(out.startswith("Edited"))
        self.assertIn('"z"', (self.sb.root / "a.tf").read_text())

    def test_edit_requires_unique_match(self):
        out = self.tools.call(
            "edit_file", {"path": "a.tf", "old": "variable", "new": "v"}
        )
        self.assertIn("appears 2 times", out)

    def test_search(self):
        out = self.tools.call("search", {"pattern": "kind: \\w+"})
        self.assertIn("k8s/app.yaml:2", out)

    def test_errors_are_returned_not_raised(self):
        self.assertIn("ERROR", self.tools.call("nope", {}))
        self.assertIn(
            "ERROR", self.tools.call("read_file", {"path": "../../x"})
        )
        self.assertIn(
            "ERROR", self.tools.call("read_file", {"__invalid_json__": "{"})
        )
        self.assertIn("ERROR", self.tools.call("read_file", {"bogus": 1}))
        self.assertIn(
            "ERROR", self.tools.call("run_command", {"command": "rm a.tf"})
        )


if __name__ == "__main__":
    unittest.main()
