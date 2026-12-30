from __future__ import annotations

from math import isfinite

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import cint, flt, getdate, today

from retailedge.forecasting import MAX_FORECAST_HORIZON
from retailedge.planning_scope import resolve_planning_branch_scope
from retailedge.planning_snapshot import SNAPSHOT_VERSION, build_planning_snapshot

_FORECAST_DEFINING_FIELDS = (
	"company",
	"branch",
	"as_of_date",
	"history_months",
	"horizon_months",
	"sales_adjustment_percent",
	"expense_adjustment_percent",
	"cash_adjustment_percent",
	"inventory_safety_percent",
)


class RetailEdgePlanningScenario(Document):
	def validate(self):
		self.scenario_name = str(self.scenario_name or "").strip()
		if not self.scenario_name:
			frappe.throw(_("Scenario Name is required."))
		if not self.company:
			frappe.throw(_("Company is required."))
		if not frappe.has_permission("Company", "read", doc=self.company):
			frappe.throw(_("You do not have permission to use Company {0}.").format(self.company), frappe.PermissionError)
		self.branch = resolve_planning_branch_scope(self.company, self.branch, user=frappe.session.user)

		self.as_of_date = getdate(self.as_of_date or today())
		if self.as_of_date > getdate(today()):
			frappe.throw(_("As of Date cannot be in the future."))
		self.history_months = cint(self.history_months or 6)
		self.horizon_months = cint(self.horizon_months or 3)
		if self.history_months < 3 or self.history_months > 24:
			frappe.throw(_("History Months must be between 3 and 24."))
		if self.horizon_months < 1 or self.horizon_months > MAX_FORECAST_HORIZON:
			frappe.throw(_("Forecast Horizon must be between 1 and {0} months.").format(MAX_FORECAST_HORIZON))

		for fieldname, label, minimum, maximum in (
			("sales_adjustment_percent", _("Sales Plan Adjustment"), -100, 1000),
			("expense_adjustment_percent", _("Expense Plan Adjustment"), -100, 1000),
			("cash_adjustment_percent", _("Cash Movement Adjustment"), -100, 1000),
			("inventory_safety_percent", _("Inventory Safety Allowance"), 0, 500),
		):
			value = flt(self.get(fieldname))
			if not isfinite(value):
				frappe.throw(_("{0} must be a finite percentage.").format(label))
			if value < minimum or value > maximum:
				frappe.throw(_("{0} must be between {1}% and {2}%.").format(label, minimum, maximum))
			self.set(fieldname, value)

		previous = self.get_doc_before_save() if not self.is_new() else None
		# A blank Link may be read from storage as NULL or an empty string.
		branch_changed = previous is not None and str(previous.get("branch") or "") != str(self.branch or "")
		forecast_inputs_changed = self.is_new() or branch_changed or any(
			self.has_value_changed(fieldname) for fieldname in _FORECAST_DEFINING_FIELDS if fieldname != "branch"
		)
		if not self.is_new() and self.status in {"Active", "Archived"} and forecast_inputs_changed:
			frappe.throw(_("Return this Planning Scenario to Draft before changing its forecast scope or assumptions."))
		# Read-only UI metadata does not by itself protect document API writes.
		# Restore the persisted server-owned baseline on an ordinary save.
		if previous and not forecast_inputs_changed:
			for fieldname in ("forecast_snapshot_json", "snapshot_version", "snapshot_generated_at"):
				self.set(fieldname, previous.get(fieldname))
		self.flags.refresh_forecast_snapshot = bool(
			forecast_inputs_changed or (self.status == "Draft" and not self.forecast_snapshot_json)
		)

	def before_save(self):
		if self.flags.get("refresh_forecast_snapshot"):
			self._refresh_forecast_snapshot()

	def _refresh_forecast_snapshot(self) -> None:
		snapshot = build_planning_snapshot({
			"company": self.company,
			"branch": self.branch or "",
			"as_of_date": str(self.as_of_date),
			"history_months": self.history_months,
			"forecast_months": self.horizon_months,
			"sales_adjustment_percent": flt(self.sales_adjustment_percent),
			"expense_adjustment_percent": flt(self.expense_adjustment_percent),
			"cash_adjustment_percent": flt(self.cash_adjustment_percent),
			"inventory_safety_percent": flt(self.inventory_safety_percent),
		})
		self.forecast_snapshot_json = frappe.as_json(snapshot)
		self.snapshot_version = SNAPSHOT_VERSION
		self.snapshot_generated_at = snapshot.get("generated_at")
