"""Bound repairs of rejected design submissions while preserving the original task."""

import json

from infrastructure.config import load_compiler_config
from infrastructure.shared.agent.agent import AgentLoopExhausted, design_tool_rejected
from infrastructure.shared.models.streaming import IncompleteModelStreamError


MAX_DESIGN_REPAIRS = load_compiler_config().design_repair_iterations


def _diagnostic(errors):
    """One small reminder per rejected submission, without nesting old proposals."""
    return json.dumps(errors, sort_keys=True, ensure_ascii=False, default=str)[:600]


def proposal_feedback(round_number, errors, previous, *, target, response_contract, prior=None):
    """Describe the JSON resubmission without changing the stage's proposal schema."""
    repair = {
        "round": round_number,
        "mode": "regenerate_proposal",
        "target": target,
        "expected_response": response_contract,
        "errors": errors,
        "instruction": "Generate a complete proposal for this target in the original response schema. "
                       "Use the rejected proposal only as evidence. The host validates this response on its own "
                       "against the accepted design. Submit the complete proposal without a repair wrapper or patch.",
    }
    last = (prior or {}).get("repair")
    if last:
        history = list(dict.fromkeys([*last.get("previous_errors", []), _diagnostic(last["errors"])]))
        current = _diagnostic(errors)
        repair["previous_errors"] = [item for item in history if item != current][-3:]
        if current in history:
            repair["instruction"] += (" This diagnostic recurred. Resolve these constraints together. "
                                      "Do not revert to an earlier rejected proposal.")
    if previous is not None:
        repair["rejected_proposal"] = previous
    return {"repair": repair}


class DesignRepairExhausted(AgentLoopExhausted):
    def __init__(self, message, repair_attempts, diagnostics):
        self.repair_attempts = repair_attempts
        self.diagnostics = diagnostics
        super().__init__(f"{message}: {json.dumps(diagnostics, ensure_ascii=False)}")


def run_design_tools(agent, completion_tool, *, target, response_contract, is_finished,
                     reset, max_turns, review=None, diagnostics=None, on_repair=None):
    """Keep one native conversation across rejected submissions and incremental edits."""
    repairs = turns = searches = 0
    submission = {
        "mode": "edit_records_with_tools",
        "target": target,
        "expected_response": response_contract,
        "completion_tool": completion_tool,
        "instruction": f"Use the native tools to persist the required changes and keep accepted records. "
                       f"Call {completion_tool} last, after the changes succeed. Submit through tools, without a JSON proposal.",
    }
    if not diagnostics and not is_finished():
        agent.messages.append({"role": "user", "content": json.dumps({"submission": submission}, ensure_ascii=False)})
    while True:
        if not diagnostics and is_finished():
            diagnostics = review() if review else None
            if not diagnostics:
                return repairs
            reset()
        if turns >= max_turns:
            raise DesignRepairExhausted(f"{completion_tool} reached {max_turns} model turns", repairs,
                                        diagnostics or [{"error": "Model-turn budget exhausted"}])
        if diagnostics:
            if repairs >= MAX_DESIGN_REPAIRS:
                raise DesignRepairExhausted(
                    f"{completion_tool} still rejected after {repairs} repair rounds", repairs, diagnostics)
            repairs += 1
            agent.messages.append({"role": "user", "content": json.dumps({
                "repair": {**submission, "round": repairs, "errors": diagnostics},
            }, ensure_ascii=False)})
            if on_repair:
                on_repair()
        turns += 1

        diagnostics = None
        # A draft or a validation error supplies new evidence for a fresh lookup.
        lookup = None
        if searches >= 3:
            lookup = agent.tools.pop("search_backend_primitives", None)
        try:
            try:
                message = agent.step()
            except (ValueError, IncompleteModelStreamError) as error:
                diagnostics = [{"error": str(error)}]
                continue
            if not message.tool_calls:
                diagnostics = [{"error": f"The response did not submit the design. Use native tools and call {completion_tool}."}]
                continue
            results = agent.execute_tools(message, design_completion_tool=completion_tool)
        finally:
            if lookup:
                agent.tools[lookup.name] = lookup
        for call in message.tool_calls:
            searches = searches + 1 if call.function.name == "search_backend_primitives" else 0
        rejected = []
        for call, record in zip(message.tool_calls, results):
            outcome = json.loads(record["content"])
            if design_tool_rejected(outcome):
                rejected.append({"tool": call.function.name, **outcome})
        if rejected:
            reset()
            diagnostics = rejected
