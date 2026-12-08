"""Common tool-use instructions for the application implementation stages."""

IMPLEMENTATION_WORKFLOW = """
Implementing primitives
- Trace the given scenario from precondition through its trigger or entry point to its
  observable outcome. For each assigned primitive, identify the code that implements it,
  its inputs and outputs, and the calls that must actually run. Reuse existing behavior
  when it already meets the contract; a declaration or comment alone does not implement it.
- Carry read and write obligations through the chain. The combined effects of the relevant
  children must cover the parent's effects. A referenced callee's effects must fit within
  the caller's contract. Keep conditional effects behind their declared guards. If the design
  cannot express a required effect, identify the conflicting primitive and source step.
- Before submitting, trace each required path through the actual code. Check what it reads,
  writes, calls and returns. A green build establishes compilability; it does not establish
  coverage of data-flow or control-flow obligations.

Working with files
- Start from the supplied contracts, diagnostics and known paths. Use list_files to locate
  unknown paths and search_files for a named symbol. When several reads are independent,
  issue separate read_file calls in one response. Wait for the results before deciding edits
  that depend on those reads. Reuse unchanged excerpts from earlier results.
- Match the local code and reuse existing helpers. Submit related edits as multiple edit_file
  calls in one response. Each call targets one file or one exact local span. For replace,
  copy old_content with its original spacing and include enough context to match once.
  Large new functions and complete new files are fine. Preserve unrelated parts of existing
  files, including shared registrations and other requirements' behavior.
- An edit rejection applies to that call. Keep successful edits, correct only the rejected
  path or span, and avoid repeating the same read or write without new evidence. If a repair
  requires a change outside this stage's scope, identify the exact contract or file that blocks it.
- Keep working through implementation and the stage's checks. Use the actual diagnostic to
  choose the next repair. Put finish_implementation last after the intended edits are ready.
  A prose status update does not submit an implementation.
"""
