"""Check source, dynamic-import arguments and payload paths for retired dependencies."""
import ast
import json
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OLD_PATH = re.compile(r"(?:^|[/\\.])rpi[/\\.](?:camerainfo|inputs2?|roi)(?:\.py|$)")

def literal(node, constants):
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.Name):
        return constants.get(node.id)
    if isinstance(node, ast.BinOp):
        a, b = literal(node.left, constants), literal(node.right, constants)
        if isinstance(node.op, ast.Div) and b:
            return (a or "") + "/" + b
        if isinstance(node.op, ast.Add) and a is not None and b is not None:
            return a + b
    if isinstance(node, ast.Call) and node.args and isinstance(node.func, ast.Attribute) and node.func.attr == "join":
        parts = [literal(part, constants) for part in node.args]
        if all(part is not None for part in parts):
            return "/".join(parts)
    return None


RETIRED = {
    "roixy.py", "roixy-crop.py", "roi-aselect.py", "roi-manual.py", "rgbmean-unit.py",
    "rgbxy-panalyze.py", "rgbxy_3in1.py", "aspectrum.py", "xy-sgraph.py", "datamerge.py",
    "rgbxy-d.py", "tlgraph-csv.py", "tlgraphs-rgb.py", "tlgraphs-xy.py",
}


class HistoricalImports(unittest.TestCase):
    def test_source_imports_and_dynamic_paths(self):
        findings = []
        for folder in ("apps", "shared", "scripts"):
            for file in (ROOT / folder).rglob("*.py"):
                text = file.read_text(encoding="utf-8-sig")
                tree = ast.parse(text, filename=str(file))
                constants = {}
                for node in ast.walk(tree):
                    if isinstance(node, ast.Assign):
                        value = literal(node.value, constants)
                        if value is not None:
                            for target in node.targets:
                                if isinstance(target, ast.Name):
                                    constants[target.id] = value
                    names = []
                    if isinstance(node, ast.Import):
                        names = [alias.name for alias in node.names]
                    elif isinstance(node, ast.ImportFrom):
                        names = [node.module or ""]
                        if node.module == "rpi":
                            names.extend("rpi." + item.name for item in node.names)
                            if names[-1] == "rpi.*":
                                findings.append((file, node.lineno, "wildcard import"))
                    elif isinstance(node, (ast.Call, ast.BinOp, ast.Constant)):
                        values = node.args if isinstance(node, ast.Call) else [node]
                        names = [literal(arg, constants) or "" for arg in values]
                    for name in names:
                        if OLD_PATH.search(name):
                            findings.append((str(file.relative_to(ROOT)), node.lineno, name))
        self.assertEqual(findings, [])

    def test_release_selection_and_source(self):
        catalog = json.loads((ROOT / "scripts/install/app-catalog.json").read_text())
        names = {row["name"] for row in catalog}
        windows = set(json.loads((ROOT / "scripts/install/windows/windows-catalog.json").read_text()))
        self.assertEqual(len(names), len(catalog))
        self.assertEqual(len(names), 79)
        self.assertEqual(len(windows), 61)
        self.assertLessEqual(windows, names)
        for platform, count in (("rpi", 75), ("ubuntu", 65)):
            self.assertEqual(sum(platform in row["platforms"] for row in catalog), count)
        self.assertEqual([row["name"] for row in catalog if row.get("optional")], ["cam-preview"])
        self.assertFalse(RETIRED & names)
        for base in ("apps", "shared"):
            self.assertFalse(RETIRED & {f.name for f in (ROOT / base).rglob("*.py")})
        self.assertFalse((ROOT / "shared/usb-tools/camera_tests_10/local.bin/roi_common.py").exists())
        for row in catalog:
            self.assertRegex(row["version"], r"^\d+\.\d+(?:\.\d+)?$")
            for dependency in row.get("payload_files", []):
                self.assertTrue((ROOT / dependency).is_file(), dependency)

    def test_install_selection_and_untracked_copies(self):
        catalog = json.loads((ROOT / "scripts/install/app-catalog.json").read_text())
        for row in catalog:
            paths = [row["path"], *row.get("payload_files", [])]
            for file in paths:
                self.assertFalse(OLD_PATH.search(file), (row["name"], file))
                self.assertNotEqual(Path(file).name, "acropwin.py")
        for root in (ROOT / "apps", ROOT / "shared"):
            for file in root.rglob("*.py"):
                self.assertFalse(OLD_PATH.search(file.relative_to(ROOT).as_posix()), file)
                self.assertNotEqual(file.name, "acropwin.py")
        self.assertFalse((ROOT / "apps/analysis/color/rpi").exists())


if __name__ == "__main__":
    unittest.main()
