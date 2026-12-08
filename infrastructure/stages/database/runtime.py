"""Render the shared runtime loader from the table implementation order."""

import json
import re
from pathlib import Path


def initializer_source(implementations: dict, *, predefined_login: bool = False) -> str:
    """Render the database initializer template with the SQL filenames in implementation order."""
    layer = "predefined_login" if predefined_login else "templates"
    template = Path(__file__).resolve().parents[2] / "shared/project" / layer / "backend/src/db/initialize.ts"
    source = template.read_text(encoding="utf-8-sig")
    marker = r"export const tableFiles: readonly string\[\] = \[[\s\S]*?\];"
    if not re.search(marker, source):
        raise ValueError("The DB initializer template is missing its table-list marker")
    files = [Path(item["path"]).name for item in implementations.values()]
    return re.sub(marker, lambda _: "export const tableFiles: readonly string[] = " + json.dumps(files, indent=2) + ";", source, count=1)


def seed_source(table_order: list[str]) -> str:
    """Render the seed loader; models maintain only the per-table insertion files."""
    template = Path(__file__).resolve().parents[2] / "shared/project/templates/backend/src/db/seed.ts"
    source = template.read_text(encoding="utf-8-sig")
    marker = "export const seedFiles: readonly string[] = [];"
    files = [name + ".sql" for name in table_order]
    return source.replace(marker, "export const seedFiles: readonly string[] = " + json.dumps(files, indent=2) + ";")


SQLITE_SEED_RULES = """SQLite seed/UPSERT portability:
For INSERT ... SELECT ... ON CONFLICT, the SELECT immediately before ON CONFLICT
must have a WHERE clause, even when unfiltered: use FROM source WHERE true
ON CONFLICT(actual_unique_columns) DO NOTHING/DO UPDATE. SQLite can otherwise parse
ON as a join clause and report near \"DO\": syntax error. This applies to CTE-backed
SELECTs too. Preserve existing SELECT filters; never append a second WHERE or rewrite
arbitrary SQL with a regex. Match conflict targets to real PK/UNIQUE constraints.
Example: INSERT INTO target(id, value) SELECT id, value FROM source WHERE true
ON CONFLICT(id) DO NOTHING. Prefer INSERT ... VALUES ... ON CONFLICT for literal rows.
When changing SQL/seed/bootstrap code in later stages, verify actual initialization;
TypeScript compilation/build alone cannot detect invalid SQL."""


def sqlite_repair_hint(feedback):
    text = json.dumps(feedback, ensure_ascii=False, default=str).lower().replace('\\', '')
    if 'syntax error' in text and ('near "do"' in text or "near 'do'" in text):
        return ('Inspect the named SQL statement for INSERT ... SELECT ... ON CONFLICT. '
            'SQLite needs a WHERE clause on that SELECT (WHERE true if it has no filter), '
            'including CTE-backed SELECTs. Preserve existing filters and the real conflict target; '
            'repair the responsible source SQL and rebuild. Do not suppress the initialization error.')
    return None
