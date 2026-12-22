"""Complete reads with bounded database requests; never a report result ceiling."""

from collections.abc import Iterable, Iterator


def batched_names(names: Iterable[str], batch_size: int = 500) -> Iterator[list[str]]:
	if batch_size <= 0:
		raise ValueError("Batch size must be positive")
	unique = list(dict.fromkeys(names))
	for start in range(0, len(unique), batch_size):
		yield unique[start : start + batch_size]


def iter_named_rows(reader, *, filters, fields, batch_size=500):
	"""Preserve caller's permission reader and predicates on each request.

	Use name keyset pagination unless the caller already restricts names.
	For a bounded name intersection, deterministic offset pagination preserves
	the original predicate without replacing it.
	"""
	if batch_size <= 0 or "name" not in fields:
		raise ValueError("A positive batch size and name projection are required")
	last_name = None
	start = 0
	while True:
		query = dict(filters)
		if last_name is not None and "name" not in filters:
			query["name"] = [">", last_name]
		rows = reader(
			filters=query,
			fields=fields,
			order_by="name asc",
			limit_start=start,
			limit_page_length=batch_size,
		)
		for row in rows:
			yield row
		if len(rows) < batch_size:
			return
		new_name = rows[-1]["name"]
		if new_name == last_name:
			raise RuntimeError("Unable to complete the report. Please retry.")
		last_name = new_name
		if "name" in filters:
			start += len(rows)
