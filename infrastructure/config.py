"""Load the requirement compiler's module-local configuration."""

from dataclasses import dataclass, fields
from pathlib import Path
import tomllib


@dataclass(frozen=True)
class CompilerConfig:
    build_repair_iterations: int
    obligation_repair_iterations: int
    test_repair_iterations: int
    agent_max_turns: int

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
    settings = config.get("implementation")
    if not isinstance(settings, dict):
        raise ValueError("Compiler config.toml must contain an [implementation] table")
    names = {field.name for field in fields(CompilerConfig)}
    if unknown := settings.keys() - names:
        raise ValueError(f"Unknown [implementation] settings: {', '.join(sorted(unknown))}")
    for name in sorted(names):
        value = settings.get(name)
        minimum = 1 if name == "agent_max_turns" else 0
        if type(value) is not int or value < minimum:
            raise ValueError(f"[implementation] {name} must be an integer >= {minimum}")
    return CompilerConfig(**settings)
