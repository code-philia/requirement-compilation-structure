"""Common tool-use instructions for the application implementation stages."""

IMPLEMENTATION_WORKFLOW = """
Implementing primitives
- Explicit source requirements and scenario outcomes take precedence over derived design.
  Implement missing behavior in this layer even if no primitive covers it. For a conflict,
  keep compatible contracts, existing consumers and authorization boundaries intact.
  Adapt locally in code and mention the conflicting ID and decision in the summary.
  Leave published design artifacts unchanged. Never claim a blocked outcome is implemented.
- Keep the full requirement and scenarios in view. Implement all records in the current
  focus, including shared behavior. Other batches are linked by ID. When a section is referenced,
  use read_context with its exact name to inspect omitted evidence. Do not reimplement a shared dependency.
- Call finish_implementation once the focused work is wired. If another batch follows,
  the host replaces the focused records in the original task. Preserve previous work.
  The source in the task is the initial snapshot. Saved edits supersede it. Validation
  follows the last batch. On repair address only the reported failure.
- Trace each scenario from its precondition through the real entry point, trigger or
  route, required calls and state changes to its observable outcome. Implement every
  assigned record and shared effect needed by that path. Backend work must reach the
  registered handler. Frontend work must connect the accepted route, control, trigger,
  request, response/error and rendered state. Reuse existing behavior when it meets the
  contract. A declaration, helper or comment alone is not implementation, and a
  disconnected feature module does not complete the flow.
- Carry read and write obligations through the chain. The combined effects of the relevant
  children must cover the parent's effects. A referenced callee's effects must fit within
  the caller's contract. Keep conditional effects behind their declared guards. If the design
  cannot express a required effect, identify the conflicting primitive and source step.
- While implementing each required path, account for what it reads, writes, calls and returns.

Working with files
- Keep registration, shell and shared entry files focused on wiring. Reuse an existing
  feature's owner for changes to that behavior. Put independent new behavior in a
  cohesive feature module, import it and connect it to the real entry point. In a
  large shared file, prefer a small integration edit. Do not copy helpers, split a
  transaction, duplicate routes or reorganize working code just to reduce file size.
- Start from the supplied contracts, diagnostics, source_tree and current_sources. Treat supplied
  source as a fresh read. Sources refresh after each batch and repair. focused_lines are
  partial source excerpts with 1-based positions.
  When evidence is sufficient, edit immediately. Use at most three discovery calls
  between saved edits. Use list_files to locate
  unknown paths and search_files for a named symbol. When several reads are independent,
  issue separate read_file calls in one response. Wait for the results before deciding edits
  that depend on those reads. Reuse unchanged excerpts from earlier results. For discovery,
  use one narrow glob without brace expansion, at most 100 results, and context=0 for
  symbol locations. line_index lists selected symbols and their 1-based locations, not
  complete definitions. For large files read the relevant ranges directly with start_line
  and end_line. reuse_earlier_lines points to unchanged earlier ranges. A path alone
  gives a preview. Include callers, guards and shared state
  needed to preserve behavior. Never infer absence from a partial result.
- Match local code and reuse existing helpers. For paths in source_tree, check current_sources
  first. Read a range only when the needed declaration or caller is missing. Do not rediscover
  supplied paths. Submit related edits as multiple edit_file
  calls in one response. Each call targets one file or one exact local span. For replace,
  copy old_content with its original spacing and include enough context to match once.
  Aim for focused modules under ~400 lines or 25k characters. Keep shared entry points
  for wiring. Split new responsibilities into named handlers, services or components
  before extending a large file. Never name modules by batch. Preserve unrelated parts of existing
  files, including shared registrations and other requirements' behavior.
- Source-only repairs must use existing dependencies. Otherwise, when implementation requires a
  new package, batch related packages with install_dependencies before importing
  them. Include their versions and purposes; the host updates the workspace manifest and installs.
- An edit rejection applies to that call. Keep successful edits, correct only the rejected
  path or span, and avoid repeating the same read or write without new evidence. If a repair
  requires a change outside this stage's scope, identify the exact contract or file that blocks it.
- Use the actual diagnostic to choose the next repair. When the edits are ready, include
  finish_implementation as the last call in that same response. Skip progress narration.
  Keep the summary to one sentence plus any unresolved conflicts and supporting evidence.
"""
