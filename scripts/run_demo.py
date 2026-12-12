"""Offline entry point: Markdown -> collectors -> SQLite -> research analyses."""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

from sample_pipeline import ROOT, build_demo_database


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", default="outputs/demo", help="Fresh directory for generated files.")
    parser.add_argument("--ingest-only", action="store_true", help="Build only the sample database.")
    args = parser.parse_args()
    output_dir = Path(args.output_dir).resolve()
    output_dir.mkdir(parents=True, exist_ok=True)
    db = output_dir / "sample.db"
    summary = build_demo_database(db, output_dir / "raw_data")
    env = os.environ.copy()
    env["MPLBACKEND"] = "Agg"
    env["MPLCONFIGDIR"] = str(output_dir / "matplotlib-cache")

    def run(script, *options):
        subprocess.run([sys.executable, str(ROOT / "src" / script), "--db-path", str(db), *options],
                       cwd=ROOT, env=env, check=True)

    run("build_identity_links.py", "--skip-backup", "--qa-output-dir", str(output_dir / "identity"))
    run("validate_data_quality.py", "--strict")
    if not args.ingest_only:
        run("build_analysis_views.py", "--output-dir", str(output_dir / "rq1"), "--compute-girvan")
        run("analyze_nakamoto_cohort_influence.py", "--output-dir", str(output_dir / "cohorts"))
        run("analyze_rq2_network_structure.py", "--output-dir", str(output_dir / "rq2"))
        run("analyze_rq3_temporal.py", "--output-dir", str(output_dir / "rq3"))
        run("analyze_rq3_governance_dynamics.py", "--output-dir", str(output_dir / "rq3"))
    (output_dir / "demo_summary.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(summary, indent=2))
    print(f"Synthetic demo complete: {output_dir}")


if __name__ == "__main__":
    main()
