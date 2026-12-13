"""Load the requirement compiler's module-local configuration."""

from dataclasses import dataclass
from pathlib import Path
import tomllib


@dataclass(frozen=True)
class CompilerConfig:
    build_repair_iterations: int
    obligation_repair_iterations: int
    test_repair_iterations: int
    agent_max_turns: int
    design_repair_iterations: int = 5
    model_request_retries: int = 3
    model_request_timeout_seconds: int = 180

    verifier_mode: str = "audit"
    verifier_max_turns: int = 8

    def repair_budgets(self) -> dict[str, int]:
        return {
            "build": self.build_repair_iterations,
            "obligation": self.obligation_repair_iterations,
            "test": self.test_repair_iterations,
        }


def load_compiler_config() -> CompilerConfig:
    """Read the configuration shipped alongside the compiler."""
    with Path(__file__).with_name("config.toml").open("rb") as source:
        config = tomllib.load(source)
    sections = {
        "implementation": ("build_repair_iterations", "obligation_repair_iterations",
                           "test_repair_iterations", "agent_max_turns"),
        "design": ("design_repair_iterations",),
        "model": ("model_request_retries", "model_request_timeout_seconds"),
    }
    values = {}
    for section, names in sections.items():
        settings = config.get(section)
        if not isinstance(settings, dict):
            raise ValueError(f"Compiler config.toml must contain a [{section}] table")
        if unknown := settings.keys() - set(names):
            raise ValueError(f"Unknown [{section}] settings: {', '.join(sorted(unknown))}")
        for name in names:
            value = settings.get(name)
            minimum = 1 if name in {"agent_max_turns", "model_request_timeout_seconds"} else 0
            if type(value) is not int or value < minimum:
                raise ValueError(f"[{section}] {name} must be an integer >= {minimum}")
            values[name] = value
    verifier = config.get("verifier", {})
    if not isinstance(verifier, dict):
        raise ValueError("[verifier] must be a table")
    mode = verifier.get("mode", "audit")
    turns = verifier.get("max_turns", 8)
    if verifier.keys() - {"mode", "max_turns"} or mode not in ("audit", "repair", "off"):
        raise ValueError("Use [verifier] mode = audit, repair or off and max_turns")
    if type(turns) is not int or turns < 1:
        raise ValueError("[verifier] max_turns must be a positive integer")
    return CompilerConfig(**values, verifier_mode=mode, verifier_max_turns=turns)
