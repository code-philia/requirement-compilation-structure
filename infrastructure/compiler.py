"""Run all compilation passes or one selected pass in the same pipeline."""

from pathlib import Path
import traceback

from infrastructure.shared.project.build_cache import WorkspaceBuildCache
from infrastructure.pipeline.project_initialization import project_initialization
from infrastructure.pipeline.database_build import build_database
from infrastructure.pipeline.backend_design import design_backend
from infrastructure.config import load_compiler_config
from infrastructure.shared.project.recovery import ApplicationRecovery, verify_application
from infrastructure.shared.project.dependencies import install_dependencies
from infrastructure.pipeline.backend_implementation import implement_backend
from infrastructure.pipeline.frontend_design import design_frontend
from infrastructure.pipeline.frontend_implementation import implement_frontend
from infrastructure.pipeline.frontend_resume import plan_frontend_resume
from infrastructure.pipeline.stages import canonical_stage
from infrastructure.utils.presentation.console import show_panel
from infrastructure.utils.presentation.logging import console_log
from infrastructure.utils.files import save_json
from infrastructure.utils.presentation.events import begin_run, finish_run, begin_stage, finish_stage, timestamp
from infrastructure.shared.debugging_integration import CompilerDebugSession
from infrastructure.shared.debugging_analysis import generate_diagnostic_report, print_diagnostic_report


PIPELINE = (
    ("project_initialization", project_initialization, "project_files"),
    ("build_database", build_database, "database_build"),
    ("design_backend", design_backend, "backend_design"),
    ("implement_backend", implement_backend, "backend_checks"),
    ("design_frontend", design_frontend, "frontend_design"),
    ("implement_frontend", implement_frontend, "frontend_implementation"),
)
STAGE_MAP = {name: (name, function, artifact) for name, function, artifact in PIPELINE}


class Compiler:
    """Own shared paths, configuration, and results for one compilation."""

    def __init__(self, input_dir: Path, output_dir: Path, model_log: bool = False,
            port: int = 3000, pause: bool = False, *, predefined_login: bool | None = None) -> None:
        if not 1 <= port <= 65535:
            raise ValueError("Backend port must be between 1 and 65535")
        self.input_dir = Path(input_dir).expanduser().resolve()
        self.output_dir = Path(output_dir).expanduser().resolve()
        self.arc_dir = self.output_dir / ".arc"
        self.model_log = model_log
        self.port = port
        self.pause = pause
        self.predefined_login = predefined_login
        self.current_stage: str | None = None
        self.report = {"status": "NOT_STARTED", "stages": {}}
        self.debug_session: CompilerDebugSession | None = None

    def _run(self, stage: str, function, *arguments, **options):
        """Run a pass and preserve diagnostics for dependency-aware continuation."""
        self.current_stage = stage
        stage_event = begin_stage(stage)
        self.report["stages"][stage] = {"status": "RUNNING", "started_at": timestamp()}
        save_json(self.arc_dir / "compilation.json", self.report)

        # Log stage start
        if self.debug_session:
            self.debug_session.log_stage_start(stage)

        try:
            with console_log(self.output_dir, stage=stage,
                    model_log=self.model_log, debug_model_io=self.model_log):
                result = function(*arguments, **options)
        except KeyboardInterrupt as error:
            self.report["status"] = "INTERRUPTED"
            self.report["stages"][stage] = {"status": "INTERRUPTED", "error": str(error),
                **finish_stage(stage_event, "INTERRUPTED")}
            save_json(self.arc_dir / "compilation.json", self.report)
            # Use debugging module checkpoint
            if self.debug_session:
                self.debug_session.checkpoint(
                    f"[{stage}] stage report: Record interrupted pass (INTERRUPTED)",
                    stage=stage, task="stage report", action="Record interrupted pass",
                    status="INTERRUPTED", details=self.report["stages"][stage]
                )
            if self.debug_session:
                self.debug_session.log_stage_end(stage, "INTERRUPTED")
            raise
        except Exception as error:
            result = {"status": "FAILED", "error": str(error),
                "error_type": type(error).__name__, "traceback": traceback.format_exc()}
            if getattr(error, "failures", None):
                result.update(status="COMPLETED_WITH_FAILURES", failures=error.failures)
            show_panel("[FAILED] " + stage,
                result["error"] + "\nAccepted artifacts remain available. Other passes with usable prerequisites will continue.", tone="error")
        except BaseException:
            finish_stage(stage_event, "FAILED")
            raise
        status = result.get("status", "GREEN") if isinstance(result, dict) else "GREEN"
        if status == "PARTIAL":
            status = "COMPLETED_WITH_FAILURES"
        self.report["stages"][stage] = {"status": status, **finish_stage(stage_event, status)}
        if isinstance(result, dict):
            for key in ("failures", "verification", "error", "error_type", "traceback", "diagnostics", "usable_artifacts"):
                if key in result:
                    self.report["stages"][stage][key] = result[key]
        save_json(self.arc_dir / "compilation.json", self.report)
        # Use debugging module checkpoint
        if self.debug_session:
            self.debug_session.checkpoint(
                f"[{stage}] stage report: Publish pass result ({status})",
                stage=stage, task="stage report", action="Publish pass result",
                status=status, details=self.report["stages"][stage]
            )

        # Log stage end
        if self.debug_session:
            self.debug_session.log_stage_end(stage, status)

        # This allows rollback to any stage without status checking
        if stage in ("project_initialization", "build_database", "design_backend", "implement_backend", "design_frontend", "implement_frontend"):
            # Use debugging module checkpoint for stage completion
            if self.debug_session:
                self.debug_session.checkpoint_stage_completion(stage, status, self.report["stages"][stage])

        return result

    def _missing_prerequisites(self, stage):
        required = {
            "build_database": [".arc/requirements.json", "backend/package.json"],
            **{name: [".arc/requirements.json"] for name in
               ("design_backend", "implement_backend", "design_frontend", "implement_frontend")},
        }
        missing = [path for path in required.get(stage, []) if not (self.output_dir / path).is_file()]
        if stage != "project_initialization" and self.report["stages"].get("project_initialization", {}).get("status") == "FAILED":
            missing.append("Current input requirements could not be initialized")
        return missing

    def _invalidate_restored_acceptance(self, runtime):
        # Only the owning stage may invalidate its own acceptance report.
        from infrastructure.utils.files import read_artifact
        filename = {"implement_backend": "backend_implementation.json",
                    "implement_frontend": "frontend_implementation.json"}.get(self.current_stage)
        if not filename or not (self.arc_dir / filename).is_file():
            return
        report = read_artifact(self.arc_dir, filename)
        for entry in report.get("requirements", {}).values():
            if entry.get("status") == "COMPLETE":
                entry.update(status="REVALIDATION_REQUIRED", prior_status="COMPLETE")
        report["runtime_recovery"] = runtime
        report["status"] = "COMPLETED_WITH_FAILURES"
        if "summary" in report:
            report["summary"]["completed"] = 0
            report["summary"]["failed"] = report["summary"]["total"] - report["summary"].get("skipped", 0)
        save_json(self.arc_dir / filename, report)

    def _blocked(self, stage, missing):
        event = begin_stage(stage)
        result = {'status': 'BLOCKED', 'error': 'Required executable inputs are unavailable',
            'missing_prerequisites': missing, **finish_stage(event, 'BLOCKED')}
        self.report['stages'][stage] = result
        save_json(self.arc_dir / 'compilation.json', self.report)
        show_panel('[BLOCKED] ' + stage, '\n'.join(missing) + '\nContinuing independent planning/tasks.', tone='waiting')

    def compile(self, stage: str | None = None, *, from_stage: str | None = None,
                resume_frontend: bool = False, dry_run: bool = False) -> Path:
        """Run selected passes or continue frontend implementation in place."""
        passes = PIPELINE
        if sum((stage is not None, from_stage is not None, resume_frontend)) > 1:
            raise ValueError("stage, from_stage and resume_frontend are mutually exclusive")
        if dry_run and not resume_frontend:
            raise ValueError("dry_run requires resume_frontend")
        resume = None
        if resume_frontend:
            stage = "implement_frontend"
        stage = canonical_stage(stage)
        from_stage = canonical_stage(from_stage)
        selected = stage if stage is not None else from_stage
        restored = None
        if selected is not None:
            if selected not in STAGE_MAP:
                raise ValueError(f"Unknown stage: {selected}")
            names = [name for name, _, _ in PIPELINE]
            index = names.index(selected)
            if index > 0:
                if self.predefined_login is not None:
                    from infrastructure.shared.project.authentication import ensure_login_mode
                    ensure_login_mode(self.output_dir, self.predefined_login)
                if resume_frontend:
                    resume = plan_frontend_resume(self.input_dir, self.arc_dir)
                    print(resume.describe(), flush=True)
                    if dry_run or resume.finished:
                        self.report = resume.compilation
                        return self.output_dir
                else:
                    print("[WARNING] Stage rollback not yet implemented in debugging module", flush=True)
            passes = (STAGE_MAP[selected],) if stage is not None else PIPELINE[index:]
        self.report = {"status": "RUNNING", "stages": {}}
        show_panel("Requirement compiler | Pipeline",
            f"Input: {self.input_dir}\nOutput: {self.output_dir}\nPasses: {len(passes)}\nDetailed model logs: {'enabled' if self.model_log else 'disabled'}")
        run_token, run_id = begin_run(self.output_dir, self.input_dir, selected)
        builds = WorkspaceBuildCache(self.output_dir)
        self.report["build_cache"] = builds.stats
        self.report["selection"] = {"stage": stage, "from_stage": from_stage, "restored": restored}
        if resume:
            self.report["stages"].update(resume.compilation["stages"])
            self.report["selection"].update(resume_frontend=True, pending=resume.pending,
                                            previous_run_id=resume.compilation.get("run_id"))
        self.report.update(run_id=run_id, started_at=timestamp())

        # Initialize debugging session
        try:
            self.debug_session = CompilerDebugSession(
                workspace=self.output_dir,
                input_dir=self.input_dir,
                task_id=run_id
            )
            self.debug_session.__enter__()
        except Exception as error:
            print(f"[DEBUG SESSION WARNING] Could not initialize debugging: {error}", flush=True)
            self.debug_session = None
        try:
            compiler_config = None
            for name, function, _ in passes:
                try:
                    missing = self._missing_prerequisites(name)
                    if missing:
                        self._blocked(name, missing)
                        continue
                    if function is project_initialization:
                        self._run(name, function, self.input_dir, self.output_dir, port=self.port, pause=self.pause,
                                           predefined_login=self.predefined_login)
                    elif function in (implement_backend, implement_frontend):
                        if compiler_config is None:
                            compiler_config = load_compiler_config()
                        arguments = (self.input_dir, self.arc_dir) if function is implement_frontend else (self.arc_dir,)
                        options = {"previous_requirements": resume.requirements} if resume else {}
                        self._run(name, function, *arguments, pause=self.pause,
                                           compiler_config=compiler_config, builds=builds, **options)
                    elif function in (design_backend, design_frontend):
                        self._run(name, function, self.arc_dir, pause=self.pause)
                    else:
                        self._run(name, function, self.input_dir, self.arc_dir, pause=self.pause)
                except Exception as error:
                    self.report["stages"][name] = {
                        "status": "FAILED", "error": str(error), "traceback": traceback.format_exc(),
                    }
                    print(f"[WARNING] {name}: {error}", flush=True)
                if name in {"project_initialization", "build_database", "implement_backend", "implement_frontend"}:
                    try:
                        install_dependencies(self.output_dir)
                        runtime = ApplicationRecovery(self.output_dir, builds).checkpoint(name)
                    except Exception as error:
                        runtime = {"status": "FAILED", "diagnostics": str(error)}
                    self.report["stages"][name]["runtime"] = runtime
                    self.report["runtime"] = runtime
                    if (runtime.get("restored") or runtime["status"] != "PASSED") and not (
                            name == "project_initialization" and self.report["stages"][name]["status"] == "FAILED"):
                        self.report["stages"][name]["status"] = "COMPLETED_WITH_FAILURES"
                    if runtime.get("restored"):
                        try:
                            self._invalidate_restored_acceptance(runtime)
                        except Exception as error:
                            self.report["stages"][name]["error"] = str(error)
            self.current_stage = None
            if passes[-1][0] == "implement_frontend":
                # Only the last pass can attest to the final workspace, including a restored one.
                final = self.report["stages"]["implement_frontend"]
                runtime = final.get("runtime")
                if runtime is None or (runtime.get("status") != "PASSED" and not runtime.get("phase")):
                    # A blocked pass or a failed checkpoint may still leave a working application.
                    runtime = verify_application(self.output_dir, builds)
                    self.report["runtime"] = runtime
                    final["final_probe"] = runtime
                self.report["preview_ready"] = runtime.get("status") == "PASSED" and all(
                    (self.output_dir / name).is_file() for name in (
                        "package.json", "package-lock.json", "backend/dist/server.js", "frontend/dist/index.html"
                    )
                )
            incomplete = [name for name, result in self.report["stages"].items()
                if result["status"] in {"FAILED", "COMPLETED_WITH_FAILURES", "BLOCKED"}]
            warnings = [name for name, result in self.report["stages"].items()
                if result["status"] == "READY_WITH_WARNINGS"]
            ready = self.report.get("preview_ready")
            if ready:
                warnings.extend(incomplete)
            if warnings:
                self.report["warning_stages"] = warnings
            success = ready if ready is not None else not incomplete
            self.report["status"] = "GREEN" if success else "COMPLETED_WITH_FAILURES"
            save_json(self.arc_dir / "compilation.json", self.report)
            show_panel("[DONE] Requirement compilation | " + self.report["status"],
                f"Application: {self.output_dir}\nReport: {self.arc_dir / 'compilation.json'}"
                + ("\nIncomplete stages: " + ", ".join(incomplete) if incomplete and not success else "")
                + ("\nStages with warnings: " + ", ".join(warnings) if warnings else ""),
                tone="success" if success else "error")
            return self.output_dir
        except BaseException as error:
            self.report["status"] = "INTERRUPTED" if isinstance(error, KeyboardInterrupt) else "FAILED"
            raise
        finally:
            self.report.update(finish_run(run_token, self.report["status"]))
            save_json(self.arc_dir / "compilation.json", self.report)
            # Commit only after all final metadata is written, on every exit path.
            # Otherwise finished_at/duration leave a dirty report that blocks the
            # next stage's checkpoint restore.
            incomplete = [name for name, result in self.report["stages"].items()
                if result["status"] in {"FAILED", "COMPLETED_WITH_FAILURES", "BLOCKED", "INTERRUPTED"}]
            # Use debugging module checkpoint
            if self.debug_session:
                try:
                    self.debug_session.checkpoint(
                        f"[compiler] pipeline: Publish final compilation report ({self.report['status']})",
                        stage="compiler", task="pipeline", action="Publish final compilation report",
                        status=self.report["status"], stages=self.report["stages"],
                        incomplete_stages=incomplete, finished_at=self.report.get("finished_at")
                    )
                except Exception as error:
                    print(f"[DEBUG SESSION WARNING] Final checkpoint unavailable: {error}", flush=True)

            # Close debugging session and generate diagnostic report
            if self.debug_session:
                try:
                    self.debug_session.__exit__(None, None, None)

                    # Generate automatic diagnostic report
                    report = generate_diagnostic_report(
                        workspace=self.output_dir,
                        output_path=self.arc_dir / "diagnostic_report.json"
                    )

                    # Print report to console
                    print_diagnostic_report(report, verbose=False)

                    if report.get("anomaly_count", 0) > 0:
                        print(f"\n[DEBUG] JSON报告: {self.arc_dir / 'diagnostic_report.json'}", flush=True)
                        print(f"[DEBUG] Markdown报告: {self.arc_dir / 'diagnostic_report.md'}", flush=True)

                except Exception as error:
                    print(f"[DEBUG SESSION WARNING] Error during session cleanup or analysis: {error}", flush=True)
