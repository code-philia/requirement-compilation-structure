"""TypeScript Error Analyzer - provides global view and batch fix suggestions.

Analyzes TypeScript compilation errors and provides comprehensive fix strategies
that address multiple related issues at once.
"""

import re
import subprocess
from pathlib import Path
from typing import List, Optional, Tuple
from dataclasses import dataclass


@dataclass
class TypeScriptError:
    """Represents a single TypeScript compilation error."""
    file: str
    line: int
    column: int
    code: str
    message: str
    suggestion: Optional[str] = None


@dataclass
class ErrorCluster:
    """Group of related errors that should be fixed together."""
    category: str
    description: str
    errors: List[TypeScriptError]
    fix_strategy: str
    affected_files: List[str]
    priority: int  # 1=critical, 2=important, 3=minor


class TypeScriptErrorAnalyzer:
    """Analyzes TypeScript errors and provides batch fix strategies."""

    def __init__(self, frontend_dir: Path):
        self.frontend_dir = frontend_dir
        self.src_dir = frontend_dir / "src"

    def analyze_build_errors(self) -> Tuple[List[ErrorCluster], str, int]:
        """Run build and analyze all errors.

        Returns:
            (error_clusters, raw_output, returncode)
        """
        # Run TypeScript compilation
        result = subprocess.run(
            ["npm", "run", "build"],
            cwd=self.frontend_dir,
            capture_output=True,
            text=True,
            timeout=60
        )

        raw_output = result.stdout + "\n" + result.stderr

        if result.returncode == 0:
            return [], raw_output, result.returncode

        # Parse errors
        errors = self._parse_errors(raw_output)

        # Cluster related errors
        clusters = self._cluster_errors(errors)

        # Prioritize clusters
        clusters = sorted(clusters, key=lambda c: c.priority)

        return clusters, raw_output, result.returncode

    def _parse_errors(self, output: str) -> List[TypeScriptError]:
        """Parse TypeScript error messages."""
        errors = []

        # Pattern: src/path/file.ts(line,col): error TSXXXX: message
        pattern = r'(src/[^\(]+)\((\d+),(\d+)\):\s+error\s+(TS\d+):\s+(.+?)(?=\nsrc/|\n\n|$)'

        for match in re.finditer(pattern, output, re.DOTALL):
            file_path, line, col, code, message = match.groups()

            # Extract suggestion if present
            suggestion = None
            if "Did you mean" in message:
                suggestion_match = re.search(r"Did you mean '([^']+)'", message)
                if suggestion_match:
                    suggestion = suggestion_match.group(1)

            errors.append(TypeScriptError(
                file=file_path,
                line=int(line),
                column=int(col),
                code=code,
                message=message.strip(),
                suggestion=suggestion
            ))

        return errors

    def _cluster_errors(self, errors: List[TypeScriptError]) -> List[ErrorCluster]:
        """Group related errors into clusters."""
        clusters = []

        # Group by category
        naming_errors = []
        export_errors = []
        api_errors = []
        type_errors = []

        for error in errors:
            if "Cannot find name" in error.message or "Did you mean" in error.message:
                naming_errors.append(error)
            elif "is not exported" in error.message:
                export_errors.append(error)
            elif "does not exist" in error.message and "Property" in error.message:
                api_errors.append(error)
            else:
                type_errors.append(error)

        # Create clusters
        if naming_errors:
            clusters.append(self._create_naming_cluster(naming_errors))

        if export_errors:
            clusters.append(self._create_export_cluster(export_errors))

        if api_errors:
            clusters.append(self._create_api_cluster(api_errors))

        if type_errors:
            clusters.append(ErrorCluster(
                category="type_mismatch",
                description=f"{len(type_errors)} type-related errors",
                errors=type_errors,
                fix_strategy="Review and fix type definitions",
                affected_files=list(set(e.file for e in type_errors)),
                priority=2
            ))

        return clusters

    def _create_naming_cluster(self, errors: List[TypeScriptError]) -> ErrorCluster:
        """Create cluster for naming inconsistency errors."""
        affected_files = list(set(e.file for e in errors))

        # Analyze naming patterns
        symbols = {}
        for error in errors:
            match = re.search(r"Cannot find name '([^']+)'", error.message)
            if match:
                symbol = match.group(1)
                symbols[symbol] = symbols.get(symbol, 0) + 1

        fix_strategy = f"""**BATCH FIX STRATEGY for Naming Inconsistencies:**

1. **Global Analysis Required:**
   - Run grep/search to find ALL occurrences of inconsistent symbols
   - Symbols involved: {', '.join(symbols.keys())}

2. **Fix Steps:**
   a. For each symbol, search across ALL affected files:
      {self._format_file_list(affected_files)}

   b. Find ALL locations (definitions, usages, exports, returns)

   c. Decide on ONE canonical name (usually the suggestion)

   d. Replace ALL occurrences in ONE batch operation

3. **Validation:**
   - Verify all files are consistent
   - Re-run build to confirm

**CRITICAL:** Do NOT fix one location at a time. This creates inconsistency loops.
Fix ALL occurrences of a symbol together in one operation.
"""

        return ErrorCluster(
            category="naming_inconsistency",
            description=f"Naming inconsistencies: {len(errors)} errors across {len(affected_files)} files",
            errors=errors,
            fix_strategy=fix_strategy,
            affected_files=affected_files,
            priority=1
        )

    def _create_export_cluster(self, errors: List[TypeScriptError]) -> ErrorCluster:
        """Create cluster for export errors."""
        affected_files = list(set(e.file for e in errors))

        symbols = []
        for error in errors:
            match = re.search(r"'([^']+)' .* is not exported", error.message)
            if match:
                symbols.append(match.group(1))

        fix_strategy = f"""**BATCH FIX STRATEGY for Missing Exports:**

1. **Symbols needing export:**
   {self._format_symbol_list(symbols)}

2. **Fix Steps:**
   a. Read each affected file:
      {self._format_file_list(affected_files)}

   b. Find the definitions of these symbols

   c. Add 'export' keyword to ALL of them in ONE edit per file

3. **Pattern:**
   ```typescript
   // Before
   type CustomerFilterField = ...
   function helper() {{ ... }}

   // After
   export type CustomerFilterField = ...
   export function helper() {{ ... }}
   ```

**CRITICAL:** Add all exports in one file edit, not one at a time.
"""

        return ErrorCluster(
            category="missing_exports",
            description=f"Missing exports: {len(errors)} symbols need to be exported",
            errors=errors,
            fix_strategy=fix_strategy,
            affected_files=affected_files,
            priority=1
        )

    def _create_api_cluster(self, errors: List[TypeScriptError]) -> ErrorCluster:
        """Create cluster for API property errors (Arco Design)."""
        affected_files = list(set(e.file for e in errors))

        # Extract wrong -> correct mappings
        mappings = []
        for error in errors:
            if "Did you mean" in error.message:
                wrong_match = re.search(r"Property '([^']+)'", error.message)
                correct_match = re.search(r"Did you mean '([^']+)'", error.message)
                if wrong_match and correct_match:
                    mappings.append((wrong_match.group(1), correct_match.group(1)))

        fix_strategy = f"""**BATCH FIX STRATEGY for API Property Errors:**

1. **Property Renamings Needed:**
   {self._format_mappings(mappings)}

2. **Fix Steps:**
   a. For EACH incorrect property name, search ALL files:
      {self._format_file_list(affected_files)}

   b. Replace ALL occurrences at once using global search-replace

   c. Example using sed or search-replace:
      ```
      bounded -> border (everywhere)
      pageSizeOptions -> sizeOptions (everywhere)
      ```

3. **Why Batch Matters:**
   - Arco Design API changes affect multiple components
   - Same property appears in multiple places
   - Fix all at once to avoid inconsistency

**CRITICAL:** Use global find-and-replace, not manual one-by-one fixes.
"""

        return ErrorCluster(
            category="api_property_errors",
            description=f"API property errors: {len(errors)} incorrect property names (likely Arco Design API)",
            errors=errors,
            fix_strategy=fix_strategy,
            affected_files=affected_files,
            priority=2
        )

    def _format_file_list(self, files: List[str]) -> str:
        """Format file list for display."""
        return "\n      ".join(f"- {f}" for f in files)

    def _format_symbol_list(self, symbols: List[str]) -> str:
        """Format symbol list for display."""
        return "\n   ".join(f"- {s}" for s in symbols)

    def _format_mappings(self, mappings: List[Tuple[str, str]]) -> str:
        """Format property mappings for display."""
        return "\n   ".join(f"- '{wrong}' → '{correct}'" for wrong, correct in mappings)

    def generate_global_search_commands(self, cluster: ErrorCluster) -> List[str]:
        """Generate shell commands for global symbol search.

        Returns list of grep commands that find all occurrences.
        """
        commands = []

        if cluster.category == "naming_inconsistency":
            for error in cluster.errors:
                match = re.search(r"Cannot find name '([^']+)'", error.message)
                if match:
                    symbol = match.group(1)
                    commands.append(
                        f"grep -rn '{symbol}' {self.src_dir} --include='*.ts' --include='*.tsx'"
                    )

        return commands

    def create_batch_fix_guide(self, clusters: List[ErrorCluster]) -> str:
        """Create comprehensive fix guide for agent."""
        if not clusters:
            return "No errors found. Build succeeded!"

        guide = """# 🔧 COMPREHENSIVE ERROR FIX GUIDE

## 📊 Error Overview

"""

        for i, cluster in enumerate(clusters, 1):
            guide += f"""### Cluster {i}: {cluster.category.upper()}
**Priority:** {'🔴 CRITICAL' if cluster.priority == 1 else '🟡 Important' if cluster.priority == 2 else '🟢 Minor'}
**Description:** {cluster.description}
**Affected Files:** {len(cluster.affected_files)}

{cluster.fix_strategy}

---

"""

        guide += """
## ⚠️ CRITICAL PRINCIPLES

1. **NEVER fix errors one-by-one** → This creates inconsistency loops
2. **ALWAYS search globally first** → Find ALL occurrences before fixing
3. **ALWAYS fix in batches** → All occurrences of a symbol together
4. **ALWAYS read multiple files** → Understand cross-file dependencies
5. **ALWAYS verify consistency** → After fixing, check all related locations

## 🎯 Recommended Fix Order

"""

        for i, cluster in enumerate(clusters, 1):
            guide += f"{i}. Fix {cluster.category} ({len(cluster.errors)} errors)\n"

        guide += """
## 🛠️ Implementation Strategy

**Phase 1: Global Analysis**
- Use search/grep tools to find ALL occurrences of problematic symbols
- Read ALL affected files to understand relationships
- Create a comprehensive fix plan

**Phase 2: Batch Execution**
- Execute all related fixes in ONE operation per file
- Use search-and-replace for consistent renaming
- Update ALL locations of a symbol together

**Phase 3: Verification**
- Re-run build
- Check that errors are eliminated (not just moved)
- Ensure no new errors introduced

**DO NOT** proceed to Phase 2 until Phase 1 analysis is complete.
**DO NOT** fix one error without checking for related errors.
"""

        return guide
