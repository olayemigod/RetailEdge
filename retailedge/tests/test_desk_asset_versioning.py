import ast
import hashlib
import tempfile
import unittest
from pathlib import Path

from retailedge import hooks
from retailedge.asset_urls import version_desk_assets

ROOT = Path(__file__).resolve().parents[1]
PREFIX = "/assets/retailedge/"


class TestDeskAssetVersioning(unittest.TestCase):
	def test_actual_desk_hooks_preserve_order_and_version_every_local_asset(self):
		source = ast.parse((ROOT / "hooks.py").read_text(encoding="utf-8"))
		for name in ("app_include_css", "app_include_js"):
			raw = next(
				ast.literal_eval(node.value)
				for node in source.body
				if isinstance(node, ast.Assign)
				and any(isinstance(target, ast.Name) and target.id == name for target in node.targets)
				and isinstance(node.value, ast.List)
			)
			versioned = getattr(hooks, name)
			self.assertEqual(len(versioned), len(raw))
			for before, after in zip(raw, versioned, strict=True):
				if before.startswith(PREFIX):
					asset = ROOT / "public" / before[len(PREFIX) :]
					digest = hashlib.sha256(asset.read_bytes()).hexdigest()
					self.assertEqual(after, f"{before}?pe_asset={digest}")
				else:
					self.assertEqual(after, before)

	def test_changed_bytes_get_new_url_and_unchanged_bytes_preserve_url(self):
		with tempfile.TemporaryDirectory() as directory:
			root = Path(directory)
			(root / "css").mkdir()
			(root / "js").mkdir()
			css = root / "css" / "shell.css"
			js = root / "js" / "bridge.js"
			css.write_bytes(b"body { display: grid; }")
			js.write_bytes(b"window.test = true;")
			paths = [PREFIX + "css/shell.css", "runtime.bundle.js", PREFIX + "js/bridge.js"]
			first = version_desk_assets(paths, public_root=root)
			self.assertEqual(first, version_desk_assets(paths, public_root=root))
			css.write_bytes(b"body { display: block; }")
			second = version_desk_assets(paths, public_root=root)
			self.assertNotEqual(first[0], second[0])
			self.assertEqual(first[1:], second[1:])
			self.assertEqual(paths[1], second[1])

	def test_invalid_and_missing_paths_fail_without_silently_serving_stale_assets(self):
		with tempfile.TemporaryDirectory() as directory:
			root = Path(directory)
			for invalid in ("../secret.js", "css/../secret.css", "css/file.css?old=1", "css/file%20.css"):
				with self.assertRaises(ValueError):
					version_desk_assets([PREFIX + invalid], public_root=root)
			with self.assertRaises(FileNotFoundError):
				version_desk_assets([PREFIX + "css/missing.css"], public_root=root)
