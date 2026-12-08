"""Expose dependency installation without granting general manifest or shell edits."""

from infrastructure.shared.agent import AgentTool
from infrastructure.shared.project.dependencies import add_workspace_dependencies


def npm_dependency_tool(output, workspace, on_install=None):
    def install(packages):
        result = add_workspace_dependencies(output, workspace, packages)
        if result["status"] == "INSTALLED" and on_install is not None:
            on_install()
        return result

    return AgentTool(
        name="install_dependencies",
        description=f"Add needed npm registry packages to {workspace}/package.json and run npm install "
                    "from the output workspace root. Batch related packages. Existing declarations are reused.",
        parameters={
            "type": "object",
            "properties": {
                "packages": {
                    "type": "array",
                    "minItems": 1,
                    "items": {
                        "type": "object",
                        "properties": {
                            "name": {"type": "string", "description": "Registry package name, possibly scoped"},
                            "version": {"type": "string", "description": "Compatible registry version, range or tag"},
                            "kind": {"type": "string", "enum": ["runtime", "dev"]},
                            "reason": {"type": "string", "description": "Feature or build step requiring this package"},
                        },
                        "required": ["name", "version", "kind", "reason"],
                        "additionalProperties": False,
                    },
                },
            },
            "required": ["packages"],
            "additionalProperties": False,
        },
        handler=install,
    )
