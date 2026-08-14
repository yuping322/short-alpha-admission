from __future__ import annotations

import argparse
import json
import os
from pathlib import Path

from short_alpha_admission.artifacts.baseline import compare_baseline, register_baseline
from short_alpha_admission.infrastructure.paths import canonical_output_root, resolve_project_path
from short_alpha_admission.plugins.resources import extension_resource
from short_alpha_admission.reporting.builder import build_views
from short_alpha_admission.reporting.renderer import render_packet
from short_alpha_admission.reporting.server import serve
from short_alpha_admission.reporting.source import RunSource
from short_alpha_admission.review.longitudinal import build_longitudinal_review


def _build(args: argparse.Namespace, project: Path) -> int:
    source = RunSource.open(resolve_project_path(project, args.run_dir), verify_hashes=not args.skip_hashes)
    paper = RunSource.open(resolve_project_path(project, args.paper_dir), verify_hashes=not args.skip_hashes) if args.paper_dir else None
    views = build_views(source, paper, extension_resource("strategy_cards"))
    output = resolve_project_path(project, args.output_dir) if args.output_dir else canonical_output_root(project) / "reviews" / source.run_id
    if output.exists() and any(output.iterdir()) and not args.overwrite:
        raise FileExistsError(f"review packet exists; use --overwrite: {output}")
    if output.exists() and args.overwrite:
        for child in output.iterdir():
            if child.is_dir():
                import shutil
                shutil.rmtree(child)
            else:
                child.unlink()
    render_packet(views, output)
    print(output)
    return 0


def main(argv: list[str] | None = None) -> int:
    project = Path(os.environ.get("SAA_PROJECT_ROOT", Path.cwd())).expanduser().resolve()
    parser = argparse.ArgumentParser(description="Build and serve a read-only human review packet")
    sub = parser.add_subparsers(dest="command", required=True)
    build = sub.add_parser("build", help="build static HTML review packet")
    build.add_argument("--run-dir", required=True)
    build.add_argument("--paper-dir")
    build.add_argument("--output-dir")
    build.add_argument("--overwrite", action="store_true")
    build.add_argument("--skip-hashes", action="store_true")
    build.set_defaults(func=lambda args: _build(args, project))
    serve_parser = sub.add_parser("serve", help="serve a packet and append local review notes")
    serve_parser.add_argument("--packet", required=True)
    serve_parser.add_argument("--host", default="127.0.0.1")
    serve_parser.add_argument("--port", type=int, default=8765)
    serve_parser.set_defaults(func=lambda args: serve(resolve_project_path(project, args.packet), args.host, args.port))
    baseline = sub.add_parser("baseline", help="register or compare immutable run identity")
    baseline_sub = baseline.add_subparsers(dest="baseline_command", required=True)
    register = baseline_sub.add_parser("register")
    register.add_argument("--run-dir", required=True)
    register.add_argument("--registry", required=True)
    register.add_argument("--name", default="current")
    register.set_defaults(func=lambda args: (print(json.dumps(register_baseline(
        resolve_project_path(project, args.run_dir), resolve_project_path(project, args.registry), args.name,
    ), indent=2, ensure_ascii=False)) or 0))
    compare = baseline_sub.add_parser("compare")
    compare.add_argument("--run-dir", required=True)
    compare.add_argument("--registry", required=True)
    compare.add_argument("--name", default="current")
    compare.set_defaults(func=lambda args: (print(json.dumps(compare_baseline(
        resolve_project_path(project, args.run_dir), resolve_project_path(project, args.registry), args.name,
    ), indent=2, ensure_ascii=False)) or 0))
    longitudinal = sub.add_parser("longitudinal", help="merge completed runs without regenerating signals")
    longitudinal.add_argument("--run-dir", action="append", required=True, dest="run_dirs")
    longitudinal.add_argument("--output-dir", required=True)
    longitudinal.add_argument("--paper-dir")
    longitudinal.add_argument("--activation-policy")
    longitudinal.add_argument("--overwrite", action="store_true")
    longitudinal.set_defaults(func=lambda args: (print(build_longitudinal_review(
        [resolve_project_path(project, item) for item in args.run_dirs],
        resolve_project_path(project, args.output_dir),
        resolve_project_path(project, args.paper_dir) if args.paper_dir else None,
        resolve_project_path(project, args.activation_policy) if args.activation_policy else None,
        overwrite=args.overwrite,
    )) or 0))
    args = parser.parse_args(argv)
    return int(args.func(args) or 0)


if __name__ == "__main__":
    raise SystemExit(main())
