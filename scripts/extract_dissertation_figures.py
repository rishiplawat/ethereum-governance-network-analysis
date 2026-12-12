"""Verify or restore the selected embedded raster images from the final PDF."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="Verify existing files without writing.")
    args = parser.parse_args()
    try:
        import pymupdf
    except ImportError as exc:
        raise SystemExit("Optional review dependency missing: python -m pip install PyMuPDF==2.2") from exc
    folder = ROOT / "docs/figures"
    manifest = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
    pdf = ROOT / "docs/dissertation.pdf"
    if hashlib.sha256(pdf.read_bytes()).hexdigest() != manifest["source_sha256"]:
        raise SystemExit("Dissertation PDF differs from the reviewed source hash.")
    with pymupdf.open(pdf) as document:
        for spec in manifest["figures"]:
            page = document[spec["pdf_page"] - 1]
            if spec["image_xref"] not in {item[0] for item in page.get_images()}:
                raise SystemExit(f"Figure {spec['figure']} is not on the recorded PDF page.")
            extracted = document.extract_image(spec["image_xref"])
            data = extracted["image"]
            if hashlib.sha256(data).hexdigest() != spec["sha256"]:
                raise SystemExit(f"Extracted figure {spec['figure']} differs from the reviewed hash.")
            target = folder / spec["file"]
            if args.check:
                if not target.exists() or target.read_bytes() != data:
                    raise SystemExit(f"Published figure {spec['figure']} differs from the PDF extract.")
            else:
                target.write_bytes(data)
            print(f"Verified dissertation Figure {spec['figure']}, PDF page {spec['pdf_page']}.")


if __name__ == "__main__":
    main()
