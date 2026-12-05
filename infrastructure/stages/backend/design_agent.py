"""Backend API design agent - simplified to only design, verification is external."""

import json
from infrastructure.shared.agent import BaseAgent, AgentTool, AgentLoopExhausted
from infrastructure.stages.backend.primitives import BackendPrimitives
from infrastructure.stages.backend.design_prompts import DESIGN_SYSTEM_PROMPT, fix_design_prompt, finish_design_tool


class BackendDesignAgent(BaseAgent):
    """Agent for designing backend primitives. External program handles verification."""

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

        self.design_signaled = False
        self.fix_mode = False
        self.verification_report = None

    def build_system_prompt(self) -> str:
        """Build system prompt - either design or fix mode."""
        if self.fix_mode and self.verification_report:
            return fix_design_prompt(self.verification_report)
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
            "task": "Fix design issues" if self.fix_mode else "Design backend primitives for this requirement",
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
        """Build tools for primitive management and design completion signal."""
        tools = self.primitives.tools()

        # Remove the verification tool since external program handles it
        tools = [t for t in tools if t.name != "verify_obligation_conservation"]

        def signal_handler():
            """Signal that design is complete - no verification here."""
            self.design_signaled = True
            return {
                "status": "signaled",
                "message": "Design complete signal received. External verification will run.",
                "primitives_count": len(self.primitives.primitives)
            }

        tools.append(finish_design_tool(signal_handler))
        return tools

    def design(self, task: dict, max_turns: int = None) -> dict:
        """Run initial design pass.

        Returns:
            {"completed": bool, "primitives": list}
        """
        self.fix_mode = False
        self.design_signaled = False

        if max_turns is None:
            max_turns = self.max_turns

        try:
            self.start(task)
            self._run_until_signal(max_turns)
        except AgentLoopExhausted:
            return {
                "completed": False,
                "error": f"Design loop exhausted after {max_turns} turns without completion"
            }

        return {
            "completed": self.design_signaled,
            "primitives": list(self.primitives.primitives.values())
        }

    def fix(self, verification_report: dict, max_turns: int = None) -> dict:
        """Run fix pass with verification report.

        Args:
            verification_report: Verification failure details
            max_turns: Maximum fix iterations

        Returns:
            {"completed": bool, "primitives": list}
        """
        self.fix_mode = True
        self.verification_report = verification_report
        self.design_signaled = False

        if max_turns is None:
            max_turns = self.max_turns

        # Create a minimal task for fix mode
        task = {"images": []}

        try:
            self.start(task)
            self._run_until_signal(max_turns)
        except AgentLoopExhausted:
            return {
                "completed": False,
                "error": f"Fix loop exhausted after {max_turns} turns without completion"
            }

        return {
            "completed": self.design_signaled,
            "primitives": list(self.primitives.primitives.values())
        }

    def _run_until_signal(self, max_turns: int):
        """Execute loop until signal_design_complete is called."""
        for turn in range(max_turns):
            if self.design_signaled:
                return

            message = self.step()

            if not message.tool_calls:
                # Model stopped without signaling - shouldn't happen
                raise AgentLoopExhausted(
                    f"Agent stopped without calling signal_design_complete at turn {turn+1}"
                )

            self.execute_tools(message)

            if self.design_signaled:
                return

        raise AgentLoopExhausted(
            f"Loop reached maximum {max_turns} turns without completion signal"
        )

    # Keep old run() method for compatibility temporarily
    def run(self, task: dict, console=None, max_turns: int = None) -> dict:
        """Run the design process - delegates to design() method."""
        result = self.design(task, max_turns)
        
        if result["completed"]:
            return {
                "status": "COMPLETE",
                "requirement_id": self.requirement_id,
                "primitives": result["primitives"]
            }
        else:
            return {
                "status": "INCOMPLETE",
                "error": result.get("error", "Design did not complete")
            }
