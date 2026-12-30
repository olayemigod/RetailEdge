"""Content-version the app's direct Desk assets without changing their load order."""

from hashlib import sha256
from pathlib import Path, PurePosixPath

_PREFIX = "/assets/retailedge/"
_PUBLIC = Path(__file__).resolve().parent / "public"


def version_desk_assets(paths: list[str], *, public_root: Path | None = None) -> list[str]:
	"""Version local plain JS/CSS; leave Frappe-managed bundle keys untouched.

	Frappe's Desk template emits these URLs via include_script/include_style.
	Do not use these query-versioned URLs with frappe.require's bundle loader.
	"""
	root = (public_root if public_root is not None else _PUBLIC).resolve()
	result = []
	for url in paths:
		if not url.startswith(_PREFIX):
			result.append(url)
			continue
		relative = PurePosixPath(url[len(_PREFIX) :])
		if (
			relative.is_absolute()
			or ".." in relative.parts
			or relative.suffix not in {".js", ".css"}
			or not relative.parts
			or relative.parts[0] not in {"js", "css"}
			or any(char in str(relative) for char in ("?", "#", "\\", "%"))
		):
			raise ValueError(f"Invalid local Desk asset path: {url}")
		asset = (root / relative).resolve(strict=True)
		if not asset.is_relative_to(root) or not asset.is_file():
			raise ValueError(f"Invalid local Desk asset file: {url}")
		digest = sha256(asset.read_bytes()).hexdigest()
		result.append(f"{url}?pe_asset={digest}")
	return result
