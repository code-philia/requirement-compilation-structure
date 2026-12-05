"""Backend API design agent with obligation-based verification."""

import json
from infrastructure.shared.agent import BaseAgent, AgentTool, AgentLoopExhausted
from infrastructure.stages.backend.primitives import BackendPrimitives
from infrastructure.stages.backend.design_prompts import DESIGN_SYSTEM_PROMPT, finish_design_tool


class BackendDesignAgent(BaseAgent):
    """Agent for designing backend APIs with obligation conservation verification."""

    def __init__(self, requirement_id: str, requirement: dict, schema: dict,
                 *, max_turns: int = 30, model=None, **options):
        """Initialize design agent.

        Args:
            requirement_id: Requirement node ID
            requirement: Requirement data with name, description, steps, obligations
            schema: Database schema with entities
            max_turns: Maximum design iterations
            model: Optional model override
            **options: Additional options
        """
        super().__init__(model=model, **options)
        self.requirement_id = requirement_id
        self.requirement = requirement
        self.schema = schema
        self.max_turns = max_turns

        # Extract obligations
        self.requirement_obligation = requirement.get("db_obligation", {})
        self.step_obligations = requirement.get("step_db_obligations", {})

        # Create primitives manager
        self.primitives = BackendPrimitives(
            requirement_id=requirement_id,
            requirement_obligation=self.requirement_obligation,
            step_obligations=self.step_obligations,
            schema=schema
        )

        self.design_complete = False
        self.design_summary = None

    def build_system_prompt(self) -> str:
        return DESIGN_SYSTEM_PROMPT

    def build_user_prompt(self, task: dict) -> str:
        """Build the design task prompt."""
        # Extract step details
        steps_detail = []
        for step in self.requirement.get("steps", []):
            step_id = step["id"]
            scenario_name = step.get("scenario", {}).get("name", "")
            step_obl = self.step_obligations.get(step_id, {})

            steps_detail.append({
                "id": step_id,
                "scenario": scenario_name,
                "Given": step.get("Given", ""),
                "When": step.get("When", ""),
                "Then": step.get("Then", ""),
                "references": step.get("references", []),
                "obligation": {
                    "read": step_obl.get("read", []),
                    "write": step_obl.get("write", [])
                }
            })

        # Build complete schema with field definitions
        schema_inventory = {}
        for name, entity in self.schema["entities"].items():
            fields_detail = {}
            for field_name, field_def in entity["fields"].items():
                fields_detail[field_name] = {
                    "type": field_def["type"],
                    "nullable": field_def["nullable"],
                    "references": field_def.get("references"),
                    "description": field_def.get("description", "")
                }
            schema_inventory[name] = {
                "description": entity["description"],
                "fields": fields_detail
            }

        # Extract additional context
        validation_data = self.requirement.get("validation_data", {})
        backend_evidence = self.requirement.get("backend_evidence", {})

        prompt = {
            "task": "Design backend APIs for this requirement",
            "requirement": {
                "id": self.requirement_id,
                "name": self.requirement.get("name", ""),
                "description": self.requirement.get("description", ""),
                "steps": steps_detail
            },
            "requirement_obligation": {
                "read": self.requirement_obligation.get("read", []),
                "write": self.requirement_obligation.get("write", [])
            },
            "schema_inventory": schema_inventory,
            "validation_data": {
                "records": validation_data.get("records", []),
                "lifecycle_contract": validation_data.get("lifecycle_contract", {})
            },
            "authorization": backend_evidence.get("authorization", {}),
            "processes": backend_evidence.get("processes", []),
            "images": task.get("images", [])
        }

        return json.dumps(prompt, ensure_ascii=False, indent=2)

    def build_tools(self) -> list[AgentTool]:
        """Build tools for API primitive management and design completion."""
        tools = self.primitives.tools()

        def finish_handler(summary: str):
            # Verify obligations before finishing
            verification = self.primitives.verify_obligations()
            if not verification["satisfied"]:
                raise ValueError(
                    f"Cannot finish: obligation conservation not satisfied.\n"
                    f"Requirement check: {json.dumps(verification['requirement_check'], indent=2)}\n"
                    f"Call verify_obligation_conservation to see detailed report."
                )

            self.design_complete = True
            self.design_summary = summary
            return {
                "status": "complete",
                "summary": summary,
                "primitives_count": len(self.primitives.primitives),
                "verification": verification
            }

        tools.append(finish_design_tool(finish_handler))
        return tools

    def run(self, task: dict, console=None, max_turns: int = None) -> dict:
        """Run the design process.

        Args:
            task: Design task with images, etc.
            console: Optional console for progress display
            max_turns: Override max_turns from init

        Returns:
            Design result with primitives only
        """
        if max_turns is None:
            max_turns = self.max_turns

        if console:
            console.show(
                f"Backend Design | {self.requirement_id}",
                f"Designing APIs with obligation conservation"
            )

        try:
            self.start(task)
            self.run_loop(max_turns=max_turns)
        except AgentLoopExhausted:
            if not self.design_complete:
                return {
                    "status": "INCOMPLETE",
                    "error": f"Design loop exhausted after {max_turns} turns without completion"
                }

        # Design completed - return only primitives
        result = {
            "status": "COMPLETE",
            "requirement_id": self.requirement_id,
            "primitives": list(self.primitives.primitives.values())
        }

        if console:
            console.show(
                f"Backend Design Complete | {self.requirement_id}",
                f"Designed {len(self.primitives.primitives)} APIs"
            )

        return result

    def run_loop(self, *, max_turns: int):
        """Execute iterative design loop until finish_design is called."""
        for turn in range(max_turns):
            if self.design_complete:
                return

            message = self.step()

            if not message.tool_calls:
                # Model stopped without calling finish - shouldn't happen
                raise AgentLoopExhausted(
                    f"Design agent stopped without calling finish_design at turn {turn+1}"
                )

            self.execute_tools(message)

            if self.design_complete:
                return

        raise AgentLoopExhausted(
            f"Design loop reached maximum {max_turns} turns without completion"
        )
