"""Compile a requirement directory into an executable application."""

import argparse
from pathlib import Path
import sys

from infrastructure.compiler import Compiler, PIPELINE, STAGE_MAP
from infrastructure.pipeline.stages import canonical_stage
from infrastructure.utils.cli import resolve_directories
from infrastructure.utils.files import save_json
from infrastructure.utils.presentation.logging import configure_console
from infrastructure.utils.presentation.stages import stage_label


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """Read public options and validate paths and the backend port before compilation."""
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False,
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="Stages:\n" + "\n".join(
            "  " + stage_label(name) + f"  (--stage {name})" for name, _, _ in PIPELINE))
    parser.add_argument("requirement_path", type=Path,
        help="Requirement directory containing requirements.yaml and reference assets")
    parser.add_argument("-o", "--output-dir", type=Path, required=True,
        help="Directory for the generated application and .arc artifacts")
    parser.add_argument("--model-log", "--debug-model-io", dest="model_log", action="store_true",
        help="Show detailed model I/O and save per-call prompt/response logs; usage and timing are always shown")
    parser.add_argument("--port", type=int, default=3000,
        help="Default generated backend port and frontend API proxy target (default: 3000)")
    parser.add_argument("--predefined-login", action=argparse.BooleanOptionalAction, default=None,
        help="Include the predefined login module (overrides YAML, default on for versioned bundles only)")
    stages = parser.add_mutually_exclusive_group()
    stages.add_argument("--stage", type=canonical_stage, choices=list(STAGE_MAP), metavar="STAGE",
        help="Restore the previous completed stage checkpoint and run this stage; old substage names alias their merged stage")
    stages.add_argument("--from-stage", type=canonical_stage, choices=list(STAGE_MAP), metavar="STAGE",
        help="Restore the previous completed stage checkpoint, clear build outputs, and run from this stage to the end")
    stages.add_argument("--resume-frontend", action="store_true",
        help="Continue unfinished frontend requirements in the existing output without rolling back")
    parser.add_argument("--dry-run", action="store_true",
        help="With --resume-frontend, inspect the checkpoint without writing files or calling models")
    parser.add_argument("--pause", action="store_true", help="Wait for Enter after each display stage")
    args = parser.parse_args(argv)
    if args.dry_run and not args.resume_frontend:
        parser.error("--dry-run requires --resume-frontend")
    try:
        if not 1 <= args.port <= 65535:
            raise ValueError("--port must be between 1 and 65535")
        args.requirement_path, args.output_dir = resolve_directories(
            argparse.Namespace(input=args.requirement_path, output=args.output_dir))
        if not args.requirement_path.is_dir():
            raise ValueError(f"Input directory does not exist: {args.requirement_path}")
        if not (args.requirement_path / "requirements.yaml").is_file():
            raise ValueError(f"Missing requirement document: {args.requirement_path / 'requirements.yaml'}")
        if args.output_dir.exists() and not args.output_dir.is_dir():
            raise ValueError(f"Output must be a directory: {args.output_dir}")
    except (OSError, ValueError) as error:
        parser.error(str(error))
    return args


def main(argv: list[str] | None = None) -> None:
    configure_console()
    args = parse_args(argv)
    compiler = Compiler(args.requirement_path, args.output_dir,
        model_log=args.model_log, port=args.port, pause=args.pause, predefined_login=args.predefined_login)
    # The clone wrapper owns its own state. Standalone outputs use the same preview protocol.
    state = args.output_dir / ".clone/task-state.json"
    standalone = not args.dry_run and not (state.parent / "input.json").exists()
    try:
        if standalone and state.exists():
            save_json(state, {"state": "running"})
        compiler.compile(stage=args.stage, from_stage=args.from_stage,
                         resume_frontend=args.resume_frontend, dry_run=args.dry_run)
        if standalone and ("preview_ready" in compiler.report or state.exists()):
            save_json(state, {"state": "completed" if compiler.report.get("preview_ready") else "failed"})
    except KeyboardInterrupt:
        if standalone and state.exists():
            save_json(state, {"state": "interrupted"})
        print(f"Compilation interrupted at {compiler.current_stage or 'startup'}.", file=sys.stderr)
        raise SystemExit(130)
    except Exception as error:
        if standalone and state.exists():
            save_json(state, {"state": "failed"})
        print(f"Compilation failed at {compiler.current_stage or 'startup'}: {error}", file=sys.stderr)
        raise SystemExit(1)
    if args.dry_run:
        return
    incomplete = compiler.report["status"] == "COMPLETED_WITH_FAILURES"
    if compiler.report.get("warning_stages") and compiler.report.get("preview_ready"):
        print(f"Application generated with warnings. Report: {compiler.arc_dir / 'compilation.json'}")
    if incomplete:
        print(f"Compilation has incomplete stages. Report: {compiler.arc_dir / 'compilation.json'}", file=sys.stderr)
    if not compiler.report.get("preview_ready", not incomplete):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
