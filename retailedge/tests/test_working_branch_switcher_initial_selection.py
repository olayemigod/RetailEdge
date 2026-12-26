from __future__ import annotations

import shutil
import subprocess
import unittest
from pathlib import Path

APP_ROOT = Path(__file__).resolve().parents[1]


class TestWorkingBranchSwitcherInitialSelection(unittest.TestCase):
	def test_shell_switcher_remains_available_before_first_branch_selection(self):
		source = (APP_ROOT / "public/js/retailedge_shell_context.js").read_text(encoding="utf-8")

		# A global/native manager can legitimately have an Operating Company while
		# no Working Branch has been selected yet. The shell must remain usable in
		# that state so the user can make the initial selection.
		self.assertIn("const hasSelection = Boolean(activeBranch || companyWide);", source)
		self.assertIn(
			"const canSwitch = optionCount > 0 && (Boolean(current.can_switch_branch) || !hasSelection);",
			source,
		)
		self.assertIn('activeBranch || "Choose Branch"', source)
		self.assertIn("if (!branches.length) {", source)
		guard = source[
			source.index("if (!branches.length) {") : source.index(
				"const activeBranch", source.index("if (!branches.length) {")
			)
		]
		self.assertIn("cleanup(shell);", guard)
		self.assertIn("data-retailedge-legacy-branch-host", guard)
		self.assertIn("return;", guard)
		self.assertNotIn("data-edge-working-branch-host", guard)
		self.assertNotIn("if (!branches.length || (!activeBranch && !companyWide)) return;", source)

	@unittest.skipUnless(shutil.which("node"), "Node is required for the behavioral shell contract")
	def test_no_eligible_branch_removes_only_owned_controls(self):
		script = APP_ROOT.parent / "scripts" / "check-bc5-no-eligible-branch.cjs"
		result = subprocess.run(["node", str(script)], capture_output=True, text=True, check=True)
		self.assertIn("BC5_NO_ELIGIBLE_BRANCH_DOM_PASS", result.stdout)


if __name__ == "__main__":
	unittest.main()
