import asyncio
import tempfile
import unittest
from pathlib import Path

from webclone.structure_mcp import (
    MAX_BYTES,
    SUMMARY_ITEMS,
    capture_path,
    extract_structure,
    make_server,
)


class StructureMcpTest(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.path = self.root / "01-basics.html"

    def test_returns_structure_without_field_values_or_page_code(self) -> None:
        self.path.write_text(
            "<h1>Basics</h1><script>secret-script</script><label>Age</label>"
            '<input value="secret-value"><textarea>secret-text</textarea>'
            '<button hidden>hidden button</button><button aria-label="Next">→</button>'
            '<div role="tab">Appearance</div>',
            encoding="utf-8",
        )
        self.assertEqual(
            extract_structure(self.path),
            {
                "items": [
                    {"kind": "h1", "label": "Basics"},
                    {"kind": "label", "label": "Age"},
                    {"kind": "button", "label": "Next"},
                    {"kind": "tab", "label": "Appearance"},
                ],
                "truncated": False,
            },
        )

    def test_choice_controls_report_state_and_bounds_but_never_values(self) -> None:
        self.path.write_text(
            '<div role="radio" aria-checked="true">Curvy</div><div role="radio" aria-checked="false">Slim</div>'
            '<label><input type="radio" name="b" value="secret-a" checked> Large</label>'
            '<label for="m">Medium</label><input type="radio" id="m" name="b" value="secret-b">'
            '<input type="checkbox" id="t" checked><label for="t">Tattoos</label>'
            '<div role="option" aria-selected="true">Blonde</div>'
            '<div role="slider" aria-label="Age" aria-valuemin="18" aria-valuemax="55"'
            ' aria-valuenow="secret-27" aria-valuetext="secret-27 years"></div>'
            '<div role="slider" aria-label="Mood" aria-valuemin="low" aria-valuemax="high"></div>',
            encoding="utf-8",
        )
        items = extract_structure(self.path)["items"]
        self.assertEqual(
            items,
            [
                {"kind": "radio", "label": "Curvy", "state": "checked"},
                {"kind": "radio", "label": "Slim"},
                {"kind": "label", "label": "Large", "state": "checked"},
                {"kind": "label", "label": "Medium"},
                {"kind": "label", "label": "Tattoos", "state": "checked"},
                {"kind": "option", "label": "Blonde", "state": "selected"},
                {"kind": "slider", "label": "Age", "range": "18-55"},
                {"kind": "slider", "label": "Mood"},
            ],
        )
        self.assertNotIn("secret", repr(items))

    def test_refuses_out_of_scope_and_oversize_captures(self) -> None:
        with self.assertRaisesRegex(ValueError, "Invalid capture ID"):
            capture_path(self.root, "../private")
        self.path.write_bytes(b"x" * (MAX_BYTES + 1))
        with self.assertRaisesRegex(ValueError, "exceeds"):
            extract_structure(self.path)
        alias = self.root / "alias.html"
        try:
            alias.symlink_to(self.path)
        except OSError:
            return  # Some Windows installations disallow creating symbolic links.
        with self.assertRaisesRegex(ValueError, "not found"):
            capture_path(self.root, "alias")

    def test_server_exposes_only_capture_tools(self) -> None:
        self.path.write_text("<h1>Test</h1>", encoding="utf-8")
        server = make_server(self.root)
        tools = asyncio.run(server.list_tools())
        self.assertEqual(
            {tool.name for tool in tools}, {"list_captures", "inspect_capture", "compare_captures"}
        )
        self.assertTrue(all(tool.annotations and tool.annotations.readOnlyHint for tool in tools))

    def test_summary_preserves_selection_and_truncates_distinct_items(self) -> None:
        self.path.write_text(
            '<button role="tab" aria-selected="true">Basics</button>' * 2
            + '<button role="tab">Basics</button>'
            + "".join(f"<button>Option {i}</button>" for i in range(SUMMARY_ITEMS)),
            encoding="utf-8",
        )
        result = extract_structure(self.path, compact=True)
        items = result["items"]
        assert isinstance(items, list)
        self.assertEqual(len(items), SUMMARY_ITEMS)
        self.assertEqual(items[0], {"kind": "tab", "label": "Basics", "state": "selected"})
        self.assertEqual(items[1], {"kind": "tab", "label": "Basics"})
        self.assertTrue(result["truncated"])

    def test_compare_pages_and_keeps_results_when_one_capture_is_missing(self) -> None:
        self.path.write_text("<h1>Basics</h1>", encoding="utf-8")
        (self.root / "02-hair.html").write_text("<h1>Hair</h1>", encoding="utf-8")
        server = make_server(self.root)

        async def compare() -> None:
            first = await server.call_tool("compare_captures", {"page_size": 1})
            assert isinstance(first, tuple)
            self.assertEqual(first[1]["next_offset"], 1)
            self.assertEqual(first[1]["screens"][0]["capture_id"], "01-basics")
            second = await server.call_tool("compare_captures", {"page_size": 1, "offset": 1})
            assert isinstance(second, tuple)
            self.assertIsNone(second[1]["next_offset"])
            self.assertEqual(second[1]["screens"][0]["capture_id"], "02-hair")
            explicit = await server.call_tool(
                "compare_captures", {"ids": ["02-hair", "missing", "02-hair", "01-basics"]}
            )
            assert isinstance(explicit, tuple)
            screens = explicit[1]["screens"]
            self.assertEqual(
                [s["capture_id"] for s in screens], ["02-hair", "missing", "01-basics"]
            )
            self.assertEqual(screens[1]["error"], "Capture not found.")

        asyncio.run(compare())


if __name__ == "__main__":
    unittest.main()
