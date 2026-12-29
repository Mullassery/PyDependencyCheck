"""PyDependencyCheck CLI: Command-line interface for dependency analysis"""

import json
import os
import sys
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Tuple

import click
from rich.console import Console
from rich.table import Table

from . import _family
from .git_integration import GitIntegration
from .github_actions import GitHubActionsReporter
from .health import HealthAnalyzer, PackageStalenessChecker
from .licenses import LicenseAnalyzer
from .reporters import HtmlReporter, JsonReporter, MarkdownReporter
from .sbom import SBOMGenerator, SBOMSigner
from .scanner import DependencyScanner, ScanResult
from .storage import SnapshotStorage
from .telemetry import TelemetryConfig, TelemetryManager

console = Console()

# The CI exit-code contract shared by the family's gate tools (see "CI Exit
# Codes & Failure Modes" in the README). 0 and 1 are verdicts; 2 means there is
# none, so an incomplete run exits 2 even when it also found a violation.
EXIT_PASS = 0
EXIT_VIOLATION = 1
EXIT_ERROR = 2
EXIT_INTERRUPTED = 130


def _deprecated(owner_cmd: str) -> None:
    """Point users at the family's owner of this capability (on stderr, so piped output stays clean)."""
    click.echo(
        f"Deprecated: PyDeepMesh owns vulnerability matching and SBOMs for every ecosystem, "
        f"Python included. Use `{owner_cmd}`. This command keeps working for now.",
        err=True,
    )


def _error(message: str) -> None:
    click.echo(f"error: {message}", err=True)


def _exit_if_incomplete(errors: Iterable[str]) -> None:
    """Exit 2 when any step could not run: a partial result is not a pass."""
    errors = [*errors]
    for message in errors:
        _error(message)
    if errors:
        sys.exit(EXIT_ERROR)


def _print_notes(scanner: DependencyScanner) -> None:
    for message in scanner.notes:
        click.echo(f"note: {message}", err=True)


def _scan(path: str) -> Tuple[DependencyScanner, ScanResult]:
    """Scan ``path``, or exit 2 when its dependency files are missing or unreadable."""
    scanner = DependencyScanner(path)
    with Console(stderr=True).status("[bold]Scanning project...[/bold]"):
        result = scanner.scan()
    _print_notes(scanner)
    _exit_if_incomplete(scanner.errors)
    return scanner, result


def _lookup_error(what: str, failures: Dict[str, str]) -> List[str]:
    if not failures:
        return []
    names = [*failures]
    shown = ", ".join(names[:5]) + (", ..." if len(names) > 5 else "")
    return [f"{what} (PyPI) failed for {len(names)} packages ({shown}): {failures[names[0]]}"]


@click.group()
@click.version_option()
def cli():
    """PyDependencyCheck - Dependency Intelligence Platform

    Scan dependencies, analyze usage, detect vulnerabilities, and track supply chain.

    Examples:
        pydependencycheck scan
        pydependencycheck why requests
        pydependencycheck trace urllib3
        pydependencycheck list --path /myproject
    """
    pass


@cli.command()
@click.option("--path", "-p", type=click.Path(exists=True), default=".", help="Project path to scan")
@click.option("--output", "-o", type=click.Path(), help="Output file path (optional)")
@click.option(
    "--format", "-f", type=click.Choice(["json", "html", "markdown", "table"]), default="table", help="Output format"
)
@click.option("--save-snapshot", is_flag=True, help="Save scan result to cache")
def scan(path: str, output: Optional[str], format: str, save_snapshot: bool):
    """Scan a project for dependencies"""
    _scanner, result = _scan(path)

    # Save snapshot if requested
    if save_snapshot:
        storage = SnapshotStorage()
        storage.save_snapshot(path, result.to_dict())
        console.print("[green]✓[/green] Snapshot saved")

    # Generate report
    if format == "json":
        from .imports import FileUsage
        from .paif_report import project_name

        # Who imports each package: files and the Airflow DAGs defined in
        # them, so a dependency graph can say what a bad package reaches.
        usage = FileUsage(path)
        dependencies = [
            {
                **dep,
                "used_by": {
                    "files": usage.files_using(dep["name"]),
                    "dags": usage.dags_using(dep["name"]),
                },
            }
            for dep in result.dependencies
        ]
        output_data = JsonReporter().generate(
            dependencies,
            project={
                "name": project_name(path),
                "path": str(Path(path).resolve()),
                "unparsed_files": sorted(usage.unparsed),
            },
        )
    elif format == "html":
        output_data = HtmlReporter().generate(result.dependencies)
    elif format == "markdown":
        output_data = MarkdownReporter().generate(result.dependencies)
    else:
        # Table format (default)
        output_data = _format_table_report(result)

    if output:
        Path(output).write_text(output_data)
        console.print(f"[green]✓[/green] Report saved to [bold]{output}[/bold]")
    else:
        # soft_wrap=True: this can be JSON/HTML/markdown -- Rich's default
        # word-wrapping would inject real newlines into long unbroken
        # tokens (e.g. a single long line of minified JSON), corrupting
        # the output when piped to a file or another tool.
        console.print(output_data, soft_wrap=True)


@cli.command()
@click.argument("package")
@click.option("--path", "-p", type=click.Path(exists=True), default=".", help="Project path")
def why(package: str, path: str):
    """Explain why a dependency is installed"""
    _scanner, result = _scan(path)

    # Find the package in results
    dep = next((d for d in result.dependencies if d["name"].lower() == package.lower()), None)
    if not dep:
        _error(f"package '{package}' is not declared in this project")
        sys.exit(EXIT_ERROR)

    git = GitIntegration(path)
    blame_info = git.get_blame(package)

    console.print(f"\n[bold]{package}[/bold]")
    console.print(f"  Version: {dep.get('version', 'unknown')}")
    console.print(f"  Source: {dep.get('source', 'unknown')}")

    if git.is_git_repo() and blame_info.commit_hash:
        console.print("\n[bold]Introduced by:[/bold]")
        console.print(f"  Commit: {blame_info.commit_short}")
        console.print(f"  Author: {blame_info.author}")
        console.print(f"  Date: {blame_info.timestamp.strftime('%Y-%m-%d %H:%M:%S')}")
        console.print(f"  Message: {blame_info.message}")
    else:
        console.print("\n[dim]Git history not available[/dim]")


@cli.command()
@click.argument("package")
@click.option("--path", "-p", type=click.Path(exists=True), default=".", help="Project path")
def trace(package: str, path: str):
    """Trace dependency lineage: current status plus its full git history

    Shows whether the package is direct/transitive today, and (when the
    project is a git repository) every commit across the project's history
    that introduced, upgraded, downgraded, or removed it -- reconstructed
    from real git history, not simulated data.
    """
    _scanner, result = _scan(path)

    dep = next((d for d in result.dependencies if d["name"].lower() == package.lower()), None)

    console.print(f"\n[bold]Dependency Lineage: {package}[/bold]")

    if dep:
        dep_type = "direct" if dep.get("direct") else "transitive"
        console.print(f"  Current version: {dep.get('version') or 'unpinned'}")
        console.print(f"  Type: {dep_type}")
        console.print(f"  Declared in: {dep.get('source', 'unknown')}")
    else:
        console.print("  [yellow]Not currently declared in this project[/yellow]")

    git = GitIntegration(path)
    if not git.is_git_repo():
        console.print("\n[dim]Git history not available (not a git repository)[/dim]")
        return

    history = git.get_history(package)
    if not history:
        console.print("\n[dim]No history found for this package in tracked dependency files[/dim]")
        return

    table = Table(title=f"History for {package}")
    table.add_column("Date", style="cyan")
    table.add_column("Commit", style="magenta")
    table.add_column("Version", style="green")
    table.add_column("Author", style="blue")
    table.add_column("File", style="dim")
    table.add_column("Message")

    # get_history() walks commits newest-first; show oldest-first so the
    # lineage reads chronologically (introduced -> upgraded -> ... -> today).
    for entry in reversed(history):
        table.add_row(
            entry["timestamp"][:10],
            entry["commit"],
            entry.get("version") or "—",
            entry["author"],
            entry["file"],
            entry["message"],
        )

    console.print()
    console.print(table)


@cli.command()
@click.option("--path", "-p", type=click.Path(exists=True), default=".", help="Project path")
@click.option("--limit", "-l", type=int, default=20, help="Maximum packages to show")
def list(path: str, limit: int):
    """List all dependencies"""
    _scanner, result = _scan(path)

    if not result.dependencies:
        console.print("[yellow]No dependencies found[/yellow]")
        return

    table = Table(title="Dependencies")
    table.add_column("Package", style="cyan")
    table.add_column("Version", style="magenta")
    table.add_column("Type", style="green")
    table.add_column("Source", style="blue")

    for i, dep in enumerate(result.dependencies):
        if i >= limit:
            table.add_row("[dim]...[/dim]", "", "", "")
            break
        dep_type = "direct" if dep.get("direct") else "transitive"
        table.add_row(dep["name"], dep.get("version") or "—", dep_type, Path(dep.get("source", "")).name)

    console.print(table)
    console.print(f"\n[bold]Total:[/bold] {result.direct_count} direct, {result.transitive_count} transitive")


def _compute_health(path: str, offline: bool, telemetry_mgr: Optional[TelemetryManager] = None):
    """Shared health computation used by both `health` and `gate`.

    Returns (scanner, ScanResult, HealthScore, vulnerabilities, dead_deps) so
    callers can both display and act on (e.g. exit-code gate) the same real
    data. ``scanner.errors`` lists every step that could not run; callers must
    turn a non-empty list into exit code 2, because the score leaves them out.
    """
    scanner = DependencyScanner(path)

    if telemetry_mgr:
        with telemetry_mgr.trace_scan(path):
            result = scanner.scan()
    else:
        result = scanner.scan()

    if offline:
        vulns: List[Dict] = []
        stale: List[str] = []
    else:
        vulns = scanner.check_vulnerabilities()
        checker = PackageStalenessChecker()
        stale = checker.find_stale_packages(result.dependencies)
        scanner.errors.extend(_lookup_error("release-date lookup", checker.failures))

    dead = scanner.find_dead_dependencies()
    dead_names = [d["name"] for d in dead]

    vulns_by_pkg: Dict[str, List[Dict]] = {}
    for v in vulns:
        vulns_by_pkg.setdefault(v["package_name"], []).append(v)

    analyzer = HealthAnalyzer()
    score = analyzer.compute_health_score(
        dependencies=result.dependencies,
        vulnerabilities_by_pkg=vulns_by_pkg,
        dead_deps=dead_names,
        stale_packages=stale,
    )

    if telemetry_mgr:
        telemetry_mgr.record_scan_metric(len(result.dependencies), result.direct_count, score.score)
        critical = sum(1 for v in vulns if v.get("severity") == "CRITICAL")
        high = sum(1 for v in vulns if v.get("severity") == "HIGH")
        medium = sum(1 for v in vulns if v.get("severity") == "MEDIUM")
        low = sum(1 for v in vulns if v.get("severity") == "LOW")
        telemetry_mgr.record_vulnerability_metric(critical, high, medium, low)

    return scanner, result, score, vulns, dead_names


@cli.command()
@click.option("--path", "-p", type=click.Path(exists=True), default=".", help="Project path")
@click.option(
    "--offline",
    is_flag=True,
    help="Skip network calls (OSV vulnerability lookup, PyPI staleness check) for a fully local score",
)
@click.option("--save-snapshot", is_flag=True, help="Save this scan and health score to history")
@click.option("--otel", is_flag=True, help="Emit real OpenTelemetry traces/metrics for this run")
@click.option(
    "--otel-exporter",
    type=click.Choice(["console", "otlp", "jaeger", "prometheus"]),
    default="console",
    help="OTEL exporter to use with --otel (default: console, no collector required)",
)
def health(path: str, offline: bool, save_snapshot: bool, otel: bool, otel_exporter: str):
    """Show a real, computed dependency health score

    Combines live OSV.dev vulnerability data, PyPI release staleness,
    AST-detected dead dependencies, and dependency graph complexity into a
    single weighted score (see HealthAnalyzer.compute_health_score).
    """
    telemetry_mgr = None
    if otel:
        telemetry_mgr = TelemetryManager(TelemetryConfig(enabled=True, exporter=otel_exporter))

    with console.status("[bold]Computing dependency health (scan, vulnerabilities, staleness)...[/bold]"):
        scanner, result, score, vulns, dead_names = _compute_health(path, offline, telemetry_mgr)

    from .dashboard import CLIDashboard

    dashboard = CLIDashboard(path)
    console.print(f"\n[bold]Dependency Health Score:[/bold] {score.score}/100 ({score.rating})")
    dashboard.show_health_details(score)

    console.print(f"\n  Direct dependencies: {result.direct_count}")
    console.print(f"  Transitive dependencies: {result.transitive_count}")
    console.print(f"  Total: {len(result.dependencies)}")

    if result.cycles:
        console.print(f"\n[yellow]⚠ {len(result.cycles)} cycles detected[/yellow]")
    else:
        console.print("\n[green]✓ No circular dependencies[/green]")

    if offline:
        console.print("\n[dim]--offline: vulnerability and staleness checks skipped[/dim]")

    if save_snapshot:
        storage = SnapshotStorage()
        storage.save_snapshot(path, result.to_dict(), health_score=score.score)
        console.print("\n[green]✓[/green] Snapshot saved with health score")

    if telemetry_mgr:
        telemetry_mgr.shutdown()

    _print_notes(scanner)
    _exit_if_incomplete(scanner.errors)


@cli.command()
@click.option("--path", "-p", type=click.Path(exists=True), default=".", help="Project path")
@click.option("--save", is_flag=True, help="Save current scan as baseline")
def snapshot(path: str, save: bool):
    """Manage dependency snapshots"""
    from .storage import SnapshotStorage

    _scanner, result = _scan(path)

    storage = SnapshotStorage()

    if save:
        with console.status("[bold]Saving snapshot...[/bold]"):
            snapshot_id = storage.save_snapshot(path, result.to_dict())
            storage.set_baseline(path)
        console.print(f"[green]✓[/green] Snapshot saved (ID: {snapshot_id})")
    else:
        # Show latest snapshot info
        latest = storage.get_latest_snapshot(path)
        if latest:
            console.print("[bold]Latest Snapshot:[/bold]")
            console.print(f"  Time: {latest.timestamp.strftime('%Y-%m-%d %H:%M:%S')}")
            console.print(f"  Dependencies: {latest.dependencies.get('total_count', 'unknown')}")
            console.print(f"  Health: {latest.health_score or 'unknown'}/100")
        else:
            console.print("[yellow]No snapshots found[/yellow]")


@cli.command()
@click.option("--path", "-p", type=click.Path(exists=True), default=".", help="Project path")
@click.option("--days", "-d", type=int, default=30, help="Number of days to show")
def history(path: str, days: int):
    """Show dependency history and trends"""
    from .dashboard import CLIDashboard

    dashboard = CLIDashboard(path)

    dashboard.show_timeline(path, days=days)


@cli.command()
@click.option("--path", "-p", type=click.Path(exists=True), default=".", help="Project path")
@click.option("--baseline", "-b", type=str, default="main", help="Baseline name")
def drift(path: str, baseline: str):
    """Detect dependency drift since baseline"""
    from .dashboard import CLIDashboard
    from .storage import SnapshotStorage

    storage = SnapshotStorage()
    dashboard = CLIDashboard(path)

    latest = storage.get_latest_snapshot(path)
    if not latest:
        _error("no current snapshot, so there is nothing to compare; run 'scan --save-snapshot' first")
        sys.exit(EXIT_ERROR)

    baseline_snap = storage.get_baseline(path)
    if not baseline_snap:
        _error(f"no baseline '{baseline}' set, so there is nothing to compare; run 'snapshot --save' first")
        sys.exit(EXIT_ERROR)

    drift_info = storage._compute_drift(baseline_snap.dependencies, latest.dependencies)

    if not drift_info["changed"]:
        console.print("[green]✓ No drift detected - dependency set stable[/green]")
    else:
        console.print("[yellow]⚠ Drift detected:[/yellow]")
        if drift_info["added"]:
            console.print(f"  [green]Added:[/green] {', '.join(drift_info['added'])}")
        if drift_info["removed"]:
            console.print(f"  [red]Removed:[/red] {', '.join(drift_info['removed'])}")
        if drift_info["upgraded"]:
            console.print(f"  [cyan]Upgraded:[/cyan] {len(drift_info['upgraded'])} packages")
        if drift_info["downgraded"]:
            console.print(f"  [magenta]Downgraded:[/magenta] {len(drift_info['downgraded'])} packages")

    dashboard.show_drift_report(path)


@cli.command()
@click.option("--path", "-p", type=click.Path(exists=True), default=".", help="Project path")
@click.option(
    "--format", "-f", "sbom_format", type=click.Choice(["cyclonedx", "spdx"]), default="cyclonedx", help="SBOM format"
)
@click.option("--output", "-o", type=click.Path(), help="Output file path (defaults to stdout)")
@click.option("--sign", is_flag=True, help="Sign the SBOM with a private key (requires --key)")
@click.option("--key", "key_path", type=click.Path(exists=True), help="Path to a PEM RSA private key for --sign")
def export(path: str, sbom_format: str, output: Optional[str], sign: bool, key_path: Optional[str]):
    """Export a Software Bill of Materials (SBOM) for the project

    Supports CycloneDX 1.4 and SPDX 2.3 JSON, the two SBOM formats required
    by most supply-chain-security policies (e.g. US EO 14028). Every SBOM
    also carries a SHA-256 integrity hash; pass --sign with an RSA private
    key to additionally attach a cryptographic signature.

    Deprecated: use `pydeepmesh sbom` (all ecosystems).
    """
    _deprecated("pydeepmesh sbom PATH --format cyclonedx")
    _scanner, result = _scan(path)

    project_name = Path(path).resolve().name

    if sbom_format == "cyclonedx":
        sbom = SBOMGenerator.generate_cyclonedx(result.dependencies, project_name=project_name)
    else:
        sbom = SBOMGenerator.generate_spdx(result.dependencies, project_name=project_name)

    sbom["integrityHash"] = SBOMGenerator.compute_integrity_hash(sbom)

    if sign:
        if not key_path:
            _error("--sign requires --key <path-to-private-key.pem>")
            sys.exit(EXIT_ERROR)
        signer = SBOMSigner(private_key_path=key_path)
        if not signer.private_key:
            _error("failed to load signing key (see logs); SBOM not signed")
            sys.exit(EXIT_ERROR)
        sbom = signer.sign_sbom(sbom)

    output_data = json.dumps(sbom, indent=2)

    if output:
        Path(output).write_text(output_data)
        console.print(
            f"[green]✓[/green] {sbom_format.upper()} SBOM ({len(result.dependencies)} components) saved to [bold]{output}[/bold]"
        )
    else:
        # soft_wrap=True: SBOM signatures/integrity hashes are long,
        # unbroken tokens -- Rich's default wrapping would inject real
        # newlines into them and produce invalid JSON when piped/redirected.
        console.print(output_data, soft_wrap=True)


@cli.command(name="licenses")
@click.option("--path", "-p", type=click.Path(exists=True), default=".", help="Project path")
@click.option(
    "--project-license", type=str, default=None, help="Your project's license (e.g. MIT) for compatibility check"
)
@click.option("--fail-on-restricted", is_flag=True, help="Exit 1 if any restricted/copyleft license is found")
def licenses_cmd(path: str, project_license: Optional[str], fail_on_restricted: bool):
    """Analyze dependency licenses for supply-chain compliance risk

    Fetches license metadata from PyPI for every declared dependency,
    classifies each as permissive/copyleft/restricted/unknown, and
    optionally checks compatibility against your project's own license.
    """
    _scanner, result = _scan(path)

    analyzer = LicenseAnalyzer()
    with console.status("[bold]Fetching license metadata from PyPI...[/bold]"):
        report = analyzer.analyze_project_licenses(result.dependencies)

    risk_styles = {"permissive": "green", "copyleft": "yellow", "restricted": "red", "unknown": "dim"}

    table = Table(title="License Compliance Report")
    table.add_column("Package", style="cyan")
    table.add_column("License(s)")
    table.add_column("Risk")

    for pkg in report["packages"]:
        style = risk_styles.get(pkg["risk"], "white")
        table.add_row(pkg["name"], ", ".join(pkg["licenses"]) or "Unknown", f"[{style}]{pkg['risk']}[/{style}]")

    console.print(table)
    console.print(
        f"\n[bold]Summary:[/bold] {report['permissive']} permissive, {report['copyleft']} copyleft, "
        f"{report['restricted']} restricted, {report['unknown']} unknown (of {report['total']} total)"
    )

    conflicts: List[str] = []
    if project_license:
        all_licenses = [lic for pkg in report["packages"] for lic in pkg["licenses"]]
        compatible, conflicts = analyzer.check_compatibility(project_license, all_licenses)
        if compatible:
            console.print(f"\n[green]✓[/green] All dependency licenses compatible with {project_license}")
        else:
            console.print(f"\n[red]✗[/red] License conflicts detected against {project_license}:")
            for conflict in conflicts:
                console.print(f"  - {conflict}")

    _exit_if_incomplete(_lookup_error("licence lookup", analyzer.failures))
    if fail_on_restricted and (report["restricted"] > 0 or conflicts):
        sys.exit(EXIT_VIOLATION)


@cli.command()
@click.option("--path", "-p", type=click.Path(exists=True), default=".", help="Project path")
@click.option("--min-health", type=int, default=50, help="Minimum acceptable health score (0-100)")
@click.option("--max-dead-deps", type=int, default=10, help="Maximum acceptable count of unused dependencies")
@click.option("--offline", is_flag=True, help="Skip network calls (OSV/PyPI) for a fully local gate check")
def gate(path: str, min_health: int, max_dead_deps: int, offline: bool):
    """CI gate: exit 1 if the project fails dependency health criteria

    Exit codes: 0 passed, 1 a criterion failed, 2 the check could not complete
    (no readable dependency file, a parse error, a failed OSV or PyPI lookup).

    Designed for GitHub Actions (and any other CI): computes the same real
    health score as `health`, emits GitHub Actions ::error/::warning/::notice
    annotations when running inside a GitHub Actions job (detected via the
    GITHUB_ACTIONS env var), and always sets the process exit code so the
    step (and therefore the job) fails correctly on either platform.
    """
    with console.status("[bold]Computing dependency health for CI gate...[/bold]"):
        scanner, _result, score, vulns, dead_names = _compute_health(path, offline)

    critical_vulns = sum(1 for v in vulns if v.get("severity") == "CRITICAL")

    reporter = GitHubActionsReporter()
    vulns_by_pkg: Dict[str, List[Dict]] = {}
    for v in vulns:
        vulns_by_pkg.setdefault(v["package_name"], []).append(v)
    reporter.report_vulnerabilities(vulns_by_pkg)
    reporter.report_dead_dependencies(dead_names)
    reporter.report_health_score(score.score, score.issues)

    should_fail = reporter.fail_if_criteria_met(
        health_score=score.score,
        critical_vulns=critical_vulns,
        dead_deps_threshold=max_dead_deps,
        dead_deps_count=len(dead_names),
    )

    # fail_if_criteria_met() only checks health_score < 50 internally; honor
    # a stricter caller-provided --min-health too.
    if score.score < min_health:
        should_fail = True

    console.print(f"\n[bold]Health Score:[/bold] {score.score}/100 ({score.rating})")
    console.print(f"[bold]Critical vulnerabilities:[/bold] {critical_vulns}")
    console.print(f"[bold]Unused dependencies:[/bold] {len(dead_names)}")

    _print_notes(scanner)
    if scanner.errors:
        console.print("\n[red]✗ Gate could not complete[/red]: the numbers above leave out the steps that failed")
        if reporter.in_ci:
            for message in scanner.errors:
                reporter._output_annotation("error", f"Gate could not complete: {message}")
        _exit_if_incomplete(scanner.errors)
    if should_fail:
        console.print("\n[red]✗ Gate FAILED[/red]")
        sys.exit(EXIT_VIOLATION)
    console.print("\n[green]✓ Gate PASSED[/green]")


@cli.command()
@click.option("--path", "-p", type=click.Path(exists=True), default=".", help="Project path")
@click.option(
    "--apply", "apply_", is_flag=True, help="Write the fixed versions to disk (default: dry-run, prints diffs only)"
)
@click.option(
    "--pr",
    is_flag=True,
    help="Create a real git branch + commit for the fix, push it, and open a GitHub PR via the "
    "`gh` CLI if it's installed and authenticated (implies --apply)",
)
@click.option("--branch", default=None, help="Branch name to use with --pr (default: auto-generated)")
@click.option("--base-branch", default=None, help="PR base branch with --pr (default: current branch)")
@click.option("--remote", default="origin", help="Git remote to push to with --pr")
def remediate(path: str, apply_: bool, pr: bool, branch: Optional[str], base_branch: Optional[str], remote: str):
    """Generate real patches that bump vulnerable dependencies to their fixed
    version (OSV.dev `fix_version`), and optionally apply them, or create a
    branch/commit/PR for them.

    Without --apply/--pr this only prints the unified diff for each affected
    file and makes no changes -- safe to run against any project.
    """
    from .remediate import RemediationError, RemediationRunner, build_remediation_plan

    scanner, result = _scan(path)
    with console.status("[bold]Checking vulnerabilities...[/bold]"):
        vulns = scanner.check_vulnerabilities()
        _exit_if_incomplete(scanner.errors)
        plan = build_remediation_plan(path, result.dependencies, vulns)

    if not plan.has_fixes:
        console.print("[green]✓ No fixable vulnerabilities found[/green] (nothing with a known fix_version)")
        return

    console.print(f"\n[bold]{len(plan.fixes)} fixable vulnerable package(s):[/bold]")
    for fix in plan.fixes:
        ids = ", ".join(fix.vulnerability_ids)
        console.print(f"  {fix.name}: {fix.current_version} -> {fix.fix_version}  [{ids}]")

    if not plan.patches:
        console.print(
            "\n[yellow]⚠ No dependency file could be patched automatically[/yellow] "
            "(only requirements.txt/constraints.txt/pyproject.toml `==` pins are supported)"
        )
        return

    for file_path in plan.patches:
        console.print(f"\n[bold]--- {file_path} ---[/bold]")
        console.print(plan.diff(file_path))

    if not (apply_ or pr):
        console.print("\n[dim]Dry run: no files changed. Re-run with --apply to write these changes.[/dim]")
        return

    if pr:
        try:
            runner = RemediationRunner(path)
            resolved_base = base_branch or runner.repo.active_branch.name
            branch_name = runner.create_branch_and_commit(plan, branch_name=branch)
            console.print(f"\n[green]✓[/green] Created branch '{branch_name}' with the fix committed")

            runner.push_branch(branch_name, remote_name=remote)
            console.print(f"[green]✓[/green] Pushed '{branch_name}' to '{remote}'")

            title = "fix: bump vulnerable dependencies to their patched versions"
            body = "\n".join(
                f"- `{fix.name}`: `{fix.current_version}` -> `{fix.fix_version}` ({', '.join(fix.vulnerability_ids)})"
                for fix in plan.fixes
            )
            pr_url = runner.create_pull_request(branch_name, resolved_base, title, body)
            if pr_url:
                console.print(f"[green]✓[/green] Opened PR: {pr_url}")
            else:
                console.print(
                    "[yellow]⚠[/yellow] `gh` CLI not available/authenticated -- branch was pushed, "
                    f"open a PR from '{branch_name}' into '{resolved_base}' manually"
                )
        except RemediationError as e:
            _error(f"remediation failed: {e}")
            sys.exit(EXIT_ERROR)
    else:
        from .remediate import apply_plan

        written = apply_plan(path, plan)
        console.print(f"\n[green]✓[/green] Applied fixes to {len(written)} file(s): {', '.join(written)}")


def _format_table_report(result: ScanResult) -> str:
    """Format scan result as a table"""
    lines = [
        "Dependency Scan Report",
        f"{'=' * 60}",
        f"Total dependencies: {len(result.dependencies)}",
        f"  Direct: {result.direct_count}",
        f"  Transitive: {result.transitive_count}",
        "",
    ]

    if result.dependencies:
        lines.append("Top 10 Dependencies:")
        lines.append(f"{'Name':<25} {'Version':<15} {'Type':<12}")
        lines.append("-" * 60)

        for i, dep in enumerate(result.dependencies[:10]):
            dep_type = "direct" if dep.get("direct") else "transitive"
            version = dep.get("version") or "—"
            lines.append(f"{dep['name']:<25} {version:<15} {dep_type:<12}")

        if len(result.dependencies) > 10:
            lines.append(f"... and {len(result.dependencies) - 10} more")

    return "\n".join(lines)


@cli.command()
@click.argument("path", type=click.Path(exists=True), default=".")
@click.option("--output", "-o", type=click.Path(), required=True)
@click.option(
    "--state",
    type=click.Choice(["under_investigation", "affected", "not_affected", "fixed"]),
    default="under_investigation",
)
def vex(path: str, output: str, state: str):
    """Export OSV findings as a CycloneDX VEX document.

    Deprecated: vulnerability matching belongs to `pydeepmesh audit`.
    """
    _deprecated("pydeepmesh audit PATH")
    from pathlib import Path as _Path

    from .vex import write_vex

    scanner, _result = _scan(path)
    with console.status("[bold]Checking advisories...[/bold]"):
        vulnerabilities = scanner.check_vulnerabilities()
    _exit_if_incomplete(scanner.errors)
    write_vex(
        vulnerabilities,
        output,
        project_name=_Path(path).resolve().name,
        state=state,
    )
    console.print(f"[green]✓[/green] VEX written to [bold]{output}[/bold]")


@cli.command()
@click.option("--path", "-p", type=click.Path(exists=True, file_okay=False), default=".", help="Project path")
@click.option(
    "--format",
    "-f",
    "fmt",
    type=click.Choice(["paif"]),
    default="paif",
    show_default=True,
    help="Output format. PAIF 1.0 is the Data Pipeline Reliability & Quality family's finding format.",
)
@click.option("--output", "-o", type=click.Path(), default=None, help="Write the document here (default: stdout)")
@click.option("--offline", is_flag=True, help="Skip PyPI (licences, staleness) and OSV; check unused packages only")
@click.option("--project-license", default=None, help="Your project's licence (e.g. MIT) for the compatibility check")
@click.option(
    "--min-health",
    type=click.IntRange(0, 100),
    default=50,
    show_default=True,
    help="Report DEPCHECK.HEALTH.LOW under this score",
)
@click.option(
    "--used-by",
    "used_by",
    multiple=True,
    metavar="ID",
    help="A pipeline resource that runs this project, e.g. airflow.dag:orders_daily (repeatable). "
    "Airflow DAGs defined in the project are found automatically.",
)
@click.option(
    "--fail-on",
    type=click.Choice(["critical", "high", "medium", "low", "info", "never"]),
    default="high",
    show_default=True,
    help="Exit 1 when a finding is at least this severe",
)
def check(path, fmt, output, offline, project_license, min_health, used_by, fail_on):
    """Hand this project's dependency findings to the rest of the pipeline (PAIF).

    Unused packages, licence risk, stale packages and the health score, each
    linked to the files and Airflow DAGs that import the package. Vulnerabilities
    come from PyDeepMesh (`pydeepmesh audit`), not from here. Exit codes: 0 ok,
    1 a finding at --fail-on or worse, 2 bad input or a check that could not
    complete (the document is still written, with a DEPCHECK.SCAN.FAILED
    finding per step).
    """
    import re as _re

    from . import _paif, paif_report
    from .health import STALE_THRESHOLD_DAYS
    from .imports import FileUsage

    for rid in used_by:
        if not _re.match(r"^[a-z][a-z0-9_.\-]*:.+$", rid):
            click.echo(
                f"error: --used-by {rid!r} is not a PAIF resource id; use <type>:<name>, e.g. airflow.dag:orders_daily",
                err=True,
            )
            sys.exit(2)
    scanner = DependencyScanner(path)
    scanner.find_dependency_files()
    files = [str(f) for f in scanner.readable_files()]
    if not files:
        scanner.scan()  # words the error
        _exit_if_incomplete(scanner.errors)
    doc = paif_report.new_document(["pydependencycheck", *sys.argv[1:]], path, files)
    with _paif.otel_span("pydependencycheck.check", doc):
        scanner, result, score, _vulns, dead_names = _compute_health(path, offline)
        usage = FileUsage(path)
        builder = paif_report.Builder(doc, path, usage, used_by)
        builder.unused(result.dependencies, scanner.find_dead_dependencies())
        builder.unparsed()
        if offline:
            builder.offline()
        else:
            stale = PackageStalenessChecker().find_stale_packages(result.dependencies)
            builder.stale(result.dependencies, stale, STALE_THRESHOLD_DAYS)
            analyzer = LicenseAnalyzer()
            report = analyzer.analyze_project_licenses(result.dependencies)
            conflicts: List[str] = []
            if project_license:
                all_licenses = [lic for pkg in report["packages"] for lic in pkg["licenses"]]
                _ok, conflicts = analyzer.check_compatibility(project_license, all_licenses)
            builder.licenses(result.dependencies, report, conflicts, project_license)
            scanner.errors.extend(_lookup_error("licence lookup", analyzer.failures))
        builder.scan_errors(scanner.errors)
        builder.health(score, min_health, offline)
        doc.count("python.project:" + paif_report.project_name(path), len(result.dependencies), "input")
    try:
        doc.write(output)
    except OSError as exc:
        _error(str(exc))
        sys.exit(EXIT_ERROR)
    _print_notes(scanner)
    _exit_if_incomplete(scanner.errors)
    sys.exit(paif_report.exit_code(doc, fail_on))


@cli.command("family")
@click.option("--json", "as_json", is_flag=True, help="Print the report as JSON.")
@click.option("--inbox", metavar="DIR", help="Findings inbox to read (default: PAIF_OUTPUT_DIR).")
@click.option(
    "--no-probe",
    is_flag=True,
    help="Do not run '<tool> --version' for tools found only on PATH.",
)
def family_command(as_json: bool, inbox: "str | None", no_probe: bool) -> None:
    """Show which family tools are installed, what they cover, and their latest reports."""
    code = _family.run("PyDependencyCheck", inbox=inbox, as_json=as_json, probe=not no_probe)
    click.get_current_context().exit(code)


def main() -> None:
    """Main entry point.

    Python exits 1 on an uncaught exception and Click exits 1 on some of its
    own errors; both would read as "policy violation", so they become 2 here.
    """
    if len(sys.argv) < 2:
        # Nothing was checked, e.g. an empty variable in a CI script.
        click.echo(cli.get_help(click.Context(cli, info_name="pydependencycheck")), err=True)
        sys.exit(EXIT_ERROR)
    try:
        code = cli(standalone_mode=False)
        sys.stdout.flush()
    except click.ClickException as e:
        e.show()
        code = EXIT_ERROR
    except (KeyboardInterrupt, click.Abort):
        click.echo("Interrupted", err=True)
        code = EXIT_INTERRUPTED
    except BrokenPipeError:
        # The reader went away; stop Python failing again when it flushes at exit.
        os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
        code = EXIT_ERROR
    except Exception as e:
        _error(f"{type(e).__name__}: {e}")
        code = EXIT_ERROR
    sys.exit(code if isinstance(code, int) else EXIT_PASS)


if __name__ == "__main__":
    main()
