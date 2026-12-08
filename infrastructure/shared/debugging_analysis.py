"""Automatic anomaly detection and diagnostic report generation."""

import sys
from pathlib import Path
from datetime import datetime
import json

# Add debugging module to path
DEBUG_MODULE = Path(__file__).resolve().parents[5] / "debugging" / "src"
if DEBUG_MODULE.exists():
    sys.path.insert(0, str(DEBUG_MODULE))

from debugging import DebugSession


def execute_log_query(events: list[dict], filters: dict) -> list[dict]:
    """Execute a query on events and return matching results."""
    results = []
    for event in events:
        match = True
        for key, value in filters.items():
            if key == "level" and event.get("level") != value:
                match = False
                break
            if key == "stage" and event.get("stage") != value:
                match = False
                break
            if key == "event_type" and event.get("event_type") != value:
                match = False
                break
            if key == "task" and event.get("data", {}).get("task") != value:
                match = False
                break
        if match:
            results.append(event)
    return results


def execute_git_query(workspace: Path, grep_patterns: list[str] = None, since: str = None) -> list[dict]:
    """Execute git log query and return commit information."""
    import subprocess

    commits = []
    try:
        cmd = ["git", "log", "--all", "--format=%H|%ai|%s"]
        if grep_patterns:
            for pattern in grep_patterns:
                cmd.extend(["--grep", pattern])
        if since:
            cmd.extend(["--since", since])

        result = subprocess.run(cmd, cwd=workspace, capture_output=True, text=True, timeout=10)
        if result.returncode == 0:
            for line in result.stdout.strip().split("\n"):
                if line:
                    parts = line.split("|", 2)
                    if len(parts) == 3:
                        commits.append({
                            "hash": parts[0][:12],
                            "timestamp": parts[1],
                            "message": parts[2]
                        })
    except Exception:
        pass

    return commits


def get_checkpoint_artifacts(workspace: Path, commit_hash: str, file_patterns: list[str] = None) -> dict:
    """Get file contents from a specific git checkpoint."""
    import subprocess

    artifacts = {}
    try:
        # Get list of files in commit
        result = subprocess.run(
            ["git", "show", "--name-only", "--format=", commit_hash],
            cwd=workspace, capture_output=True, text=True, timeout=10
        )
        if result.returncode != 0:
            return artifacts

        files = [f for f in result.stdout.strip().split("\n") if f]

        # Filter by patterns if provided
        if file_patterns:
            matched_files = []
            for f in files:
                for pattern in file_patterns:
                    if pattern in f:
                        matched_files.append(f)
                        break
            files = matched_files

        # Limit to important files only
        priority_patterns = [".json", ".sql", ".ts", ".tsx", "requirements", "schema"]
        priority_files = [f for f in files if any(p in f for p in priority_patterns)]
        files = priority_files[:10]  # Limit to 10 files

        for file_path in files:
            try:
                result = subprocess.run(
                    ["git", "show", f"{commit_hash}:{file_path}"],
                    cwd=workspace, capture_output=True, text=True, timeout=5
                )
                if result.returncode == 0:
                    content = result.stdout
                    # Truncate large files
                    if len(content) > 1000:
                        content = content[:1000] + f"\n... (truncated, {len(content)} bytes total)"
                    artifacts[file_path] = content
            except Exception:
                continue

    except Exception:
        pass

    return artifacts


def detect_anomalies(session: DebugSession) -> list[dict]:
    """
    Detect anomalies from debug session events and execute queries to gather evidence.

    Returns list of detected anomalies with:
    - type: anomaly type
    - severity: "critical", "warning", "info"
    - description: human-readable description
    - log_results: actual log query results
    - git_results: actual git commit information
    - artifacts: file contents from relevant checkpoints
    """
    anomalies = []

    try:
        # Read all events from session
        events_file = Path(session.workspace) / ".debug" / "sessions" / session.session_id / "events.jsonl"
        if not events_file.exists():
            return anomalies

        events = []
        with open(events_file, "r", encoding="utf-8") as f:
            for line in f:
                if line.strip():
                    events.append(json.loads(line))

        if not events:
            return anomalies

        # Anomaly 1: Repeated failures in same stage
        # CRITICAL: Use data.status, NOT level field!
        # level="error" is just a log level, not execution status
        # Actual failures have data.status in ["FAILED", "INTERRUPTED"]
        stage_failures = {}
        stage_failure_events = {}
        for event in events:
            # Only count stage_end events with actual failure status
            if event.get("event_type") == "stage_end":
                status = event.get("data", {}).get("status")
                if status in ["FAILED", "INTERRUPTED"]:
                    stage = event.get("data", {}).get("stage")
                    if stage:
                        stage_failures[stage] = stage_failures.get(stage, 0) + 1
                        if stage not in stage_failure_events:
                            stage_failure_events[stage] = []
                        stage_failure_events[stage].append(event)

        for stage, count in stage_failures.items():
            if count >= 3:
                # Execute queries
                log_results = execute_log_query(events, {"stage": stage, "level": "error"})
                git_results = execute_git_query(Path(session.workspace), grep_patterns=[stage, "FAILED"])

                # Get artifacts from most recent relevant checkpoint
                artifacts = {}
                if git_results:
                    artifacts = get_checkpoint_artifacts(
                        Path(session.workspace),
                        git_results[0]["hash"],
                        file_patterns=[stage.lower(), "error", "failed"]
                    )

                anomalies.append({
                    "type": "repeated_stage_failures",
                    "severity": "critical",
                    "stage": stage,
                    "failure_count": count,
                    "description": f"Stage '{stage}' failed {count} times",
                    "log_results": log_results[:5],  # Limit to first 5 events
                    "git_results": git_results[:3],   # Limit to 3 commits
                    "artifacts": artifacts
                })

        # Anomaly 2: Budget exhaustion (many attempts)
        attempt_counts = {}
        attempt_events = {}
        for event in events:
            task = event.get("data", {}).get("task")
            if task and event.get("event_type") in ["design_attempt", "implementation_attempt"]:
                attempt_counts[task] = attempt_counts.get(task, 0) + 1
                if task not in attempt_events:
                    attempt_events[task] = []
                attempt_events[task].append(event)

        for task, count in attempt_counts.items():
            if count >= 5:
                # Execute queries
                task_events = [e for e in events if e.get("data", {}).get("task") == task]
                git_results = execute_git_query(Path(session.workspace), grep_patterns=[task])

                # Get artifacts from last attempt
                artifacts = {}
                if git_results:
                    artifacts = get_checkpoint_artifacts(
                        Path(session.workspace),
                        git_results[0]["hash"],
                        file_patterns=[task.lower()]
                    )

                anomalies.append({
                    "type": "budget_exhaustion",
                    "severity": "warning",
                    "task": task,
                    "attempt_count": count,
                    "description": f"Task '{task}' required {count} attempts",
                    "log_results": task_events[:5],
                    "git_results": git_results[:3],
                    "artifacts": artifacts
                })

        # Anomaly 3: Critical errors
        critical_errors = []
        for event in events:
            if event.get("level") == "critical" or event.get("error_code"):
                critical_errors.append({
                    "event_id": event.get("id"),
                    "timestamp": event.get("timestamp"),
                    "message": event.get("message"),
                    "error_code": event.get("error_code"),
                    "data": event.get("data", {})
                })

        if critical_errors:
            # Execute queries
            log_results = execute_log_query(events, {"level": "critical"})
            git_results = execute_git_query(Path(session.workspace), grep_patterns=["CRITICAL", "FAILED"])

            # Get artifacts from most recent critical error checkpoint
            artifacts = {}
            if git_results:
                artifacts = get_checkpoint_artifacts(
                    Path(session.workspace),
                    git_results[0]["hash"],
                    file_patterns=["error", "failed", "critical"]
                )

            anomalies.append({
                "type": "critical_errors",
                "severity": "critical",
                "error_count": len(critical_errors),
                "errors": critical_errors[:5],  # Limit to first 5
                "description": f"Found {len(critical_errors)} critical errors",
                "log_results": log_results[:5],
                "git_results": git_results[:3],
                "artifacts": artifacts
            })

        # Anomaly 4: Long-running stages (detected from checkpoint intervals)
        stage_durations = {}
        stage_start_times = {}

        for event in events:
            stage = event.get("stage")
            timestamp = event.get("timestamp")
            event_type = event.get("event_type")

            if not stage or not timestamp:
                continue

            if event_type == "stage_start":
                stage_start_times[stage] = timestamp
            elif event_type == "stage_end":
                start = stage_start_times.get(stage)
                if start:
                    # Store duration info
                    stage_durations[stage] = {
                        "start": start,
                        "end": timestamp,
                        "status": event.get("data", {}).get("status")
                    }

        for stage, duration_info in stage_durations.items():
            status = duration_info.get("status")
            if status in ["FAILED", "INTERRUPTED"]:
                # Execute queries
                log_results = execute_log_query(events, {"stage": stage})
                git_results = execute_git_query(
                    Path(session.workspace),
                    grep_patterns=[stage],
                    since=duration_info['start']
                )

                # Get artifacts from the failed stage
                artifacts = {}
                if git_results:
                    artifacts = get_checkpoint_artifacts(
                        Path(session.workspace),
                        git_results[0]["hash"],
                        file_patterns=[stage.lower(), status.lower()]
                    )

                anomalies.append({
                    "type": "stage_incomplete",
                    "severity": "warning",
                    "stage": stage,
                    "status": status,
                    "description": f"Stage '{stage}' ended with status {status}",
                    "log_results": log_results[:5],
                    "git_results": git_results[:3],
                    "artifacts": artifacts
                })

    except Exception as error:
        anomalies.append({
            "type": "analysis_error",
            "severity": "warning",
            "description": f"Error during anomaly detection: {error}",
            "log_results": [],
            "git_results": [],
            "artifacts": {}
        })

    return anomalies


def generate_diagnostic_report(workspace: Path, output_path: Path | None = None) -> dict:
    """
    Generate diagnostic report for a compilation run.

    Args:
        workspace: Path to output directory with debug session
        output_path: Optional path to save report JSON

    Returns:
        Structured diagnostic report
    """
    try:
        session = DebugSession.open(workspace=workspace)
    except Exception as error:
        return {
            "status": "error",
            "workspace": str(workspace),
            "error": f"Failed to open debug session: {error}",
            "anomalies": [],
            "anomaly_count": 0
        }

    # Detect anomalies
    anomalies = detect_anomalies(session)

    # Generate structured report
    report = {
        "status": "success",
        "workspace": str(workspace),
        "session_id": session.session_id if session else None,
        "analysis_time": datetime.now().isoformat(),
        "anomaly_count": len(anomalies),
        "anomalies": anomalies
    }

    if output_path:
        output_path.parent.mkdir(parents=True, exist_ok=True)
        with open(output_path, "w", encoding="utf-8") as f:
            json.dump(report, f, indent=2, ensure_ascii=False)
        report["report_saved_to"] = str(output_path)

        # Also generate Markdown version
        markdown_path = output_path.with_suffix('.md')
        generate_markdown_report(report, markdown_path)
        report["markdown_saved_to"] = str(markdown_path)

    return report


def print_diagnostic_report(report: dict, verbose: bool = False):
    """Print diagnostic report to console."""
    print("\n" + "=" * 80)
    print("调试诊断报告")
    print("=" * 80)

    if report["status"] != "success":
        print(f"\n❌ 错误: {report.get('error')}")
        return

    print(f"\n工作区: {report['workspace']}")
    print(f"会话ID: {report.get('session_id')}")
    print(f"分析时间: {report['analysis_time']}")
    print(f"\n检测到的异常总数: {report['anomaly_count']}")

    if report['anomaly_count'] == 0:
        print("\n✅ 未检测到异常。管道执行正常。")
    else:
        print(f"\n⚠️  检测到 {report['anomaly_count']} 个异常：")
        for i, anomaly in enumerate(report['anomalies'][:5], 1):
            severity_icon = "🔴" if anomaly['severity'] == 'critical' else "⚠️"
            print(f"\n{i}. {severity_icon} {anomaly['type'].upper()}")
            print(f"   {anomaly['description']}")
            if verbose and 'query_log' in anomaly:
                print(f"   查询日志: {anomaly['query_log']}")

        if len(report['anomalies']) > 5:
            print(f"\n   ... 还有 {len(report['anomalies']) - 5} 个异常")

    print("\n" + "=" * 80)


def generate_markdown_report(report: dict, output_path: Path):
    """Generate Markdown version of diagnostic report."""
    lines = []

    # Header
    lines.append("# 调试诊断报告")
    lines.append("")
    lines.append(f"**工作区**: `{report.get('workspace', 'N/A')}`  ")
    lines.append(f"**会话ID**: `{report.get('session_id', 'N/A')}`  ")
    lines.append(f"**分析时间**: {report.get('analysis_time', 'N/A')}  ")
    lines.append("")

    if report["status"] != "success":
        lines.append(f"## ❌ 错误")
        lines.append("")
        lines.append(f"无法生成报告: {report.get('error')}")
        output_path.write_text("\n".join(lines), encoding="utf-8")
        return

    # Summary
    lines.append(f"## 📊 摘要")
    lines.append("")
    lines.append(f"**检测到的异常总数**: {report['anomaly_count']}")
    lines.append("")

    if report['anomaly_count'] == 0:
        lines.append("✅ 未检测到异常。管道执行正常。")
        lines.append("")
    else:
        lines.append("## 🔍 检测到的异常")
        lines.append("")

        for i, anomaly in enumerate(report['anomalies'], 1):
            severity_icon = "🔴" if anomaly['severity'] == 'critical' else "⚠️" if anomaly['severity'] == 'warning' else "ℹ️"
            lines.append(f"### {i}. {severity_icon} {anomaly['type'].replace('_', ' ').title()}")
            lines.append("")
            lines.append(f"**严重程度**: {anomaly['severity']}")
            lines.append("")
            lines.append(f"**描述**: {anomaly['description']}")
            lines.append("")

            # Add specific details
            if 'stage' in anomaly:
                lines.append(f"**阶段**: `{anomaly['stage']}`")
            if 'task' in anomaly:
                lines.append(f"**任务**: `{anomaly['task']}`")
            if 'failure_count' in anomaly:
                lines.append(f"**失败次数**: {anomaly['failure_count']}")
            if 'attempt_count' in anomaly:
                lines.append(f"**尝试次数**: {anomaly['attempt_count']}")
            if 'error_count' in anomaly:
                lines.append(f"**错误数量**: {anomaly['error_count']}")

            lines.append("")

            # Show actual log query results
            if 'log_results' in anomaly and anomaly['log_results']:
                lines.append("#### 📝 日志事件")
                lines.append("")
                for log_event in anomaly['log_results'][:3]:  # Show top 3
                    lines.append(f"**时间**: `{log_event.get('timestamp', 'N/A')}`")
                    lines.append(f"- **消息**: {log_event.get('message', 'N/A')}")
                    lines.append(f"- **级别**: {log_event.get('level', 'N/A')}")
                    if log_event.get('data'):
                        lines.append(f"- **详情**: `{json.dumps(log_event['data'], ensure_ascii=False)[:200]}`")
                    lines.append("")
                if len(anomaly['log_results']) > 3:
                    lines.append(f"*...还有 {len(anomaly['log_results']) - 3} 个相关事件*")
                    lines.append("")

            # Show actual git query results
            if 'git_results' in anomaly and anomaly['git_results']:
                lines.append("#### 🔖 相关Git提交")
                lines.append("")
                lines.append("| 提交哈希 | 时间 | 消息 |")
                lines.append("|---------|------|------|")
                for commit in anomaly['git_results']:
                    msg = commit['message'][:60] + "..." if len(commit['message']) > 60 else commit['message']
                    lines.append(f"| `{commit['hash']}` | {commit['timestamp'][:19]} | {msg} |")
                lines.append("")

            # Show artifacts from checkpoints
            if 'artifacts' in anomaly and anomaly['artifacts']:
                lines.append("#### 📦 检查点产物")
                lines.append("")
                lines.append(f"从最相关的检查点提取了 {len(anomaly['artifacts'])} 个文件:")
                lines.append("")
                for file_path, content in list(anomaly['artifacts'].items())[:3]:  # Show top 3 files
                    lines.append(f"**文件**: `{file_path}`")
                    lines.append("```")
                    lines.append(content[:500] if len(content) > 500 else content)
                    lines.append("```")
                    lines.append("")

            # Show errors if present (for critical_errors anomaly type)
            if 'errors' in anomaly and anomaly['errors']:
                lines.append("#### ❌ 错误详情")
                lines.append("")
                for error in anomaly['errors'][:3]:
                    lines.append(f"**时间**: `{error.get('timestamp', 'N/A')}`")
                    lines.append(f"- **消息**: {error.get('message', 'N/A')}")
                    if error.get('error_code'):
                        lines.append(f"- **错误代码**: `{error['error_code']}`")
                    if error.get('data'):
                        lines.append(f"- **上下文**: `{json.dumps(error['data'], ensure_ascii=False)[:200]}`")
                    lines.append("")

            lines.append("---")
            lines.append("")

    # Available features section
    lines.append("## 📝 可用功能")
    lines.append("")
    lines.append("### 1. 调试日志")
    lines.append("")
    lines.append("所有关键事件已记录到 `.debug/sessions/<session-id>/events.jsonl`")
    lines.append("")
    lines.append("### 2. Git Checkpoints")
    lines.append("")
    lines.append("关键验证节点已创建git commits，可以通过git历史追溯：")
    lines.append("")
    lines.append("```bash")
    lines.append(f"cd {report.get('workspace', '.')}")
    lines.append("git log --format='%h %s' | head -20")
    lines.append("```")
    lines.append("")
    lines.append("### 3. 手动查询")
    lines.append("")
    lines.append("```python")
    lines.append("from debugging import DebugSession")
    lines.append("from pathlib import Path")
    lines.append("")
    lines.append(f"session = DebugSession.open(workspace=Path('{report.get('workspace', '.')}'))")
    lines.append("events = list(session.logs())")
    lines.append("for event in events:")
    lines.append("    print(f'{event.timestamp}: {event.message}')")
    lines.append("```")

    # Save to file
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text("\n".join(lines), encoding="utf-8")
