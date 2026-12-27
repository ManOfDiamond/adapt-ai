#!/usr/bin/env python3
"""Check that every model tag in Adapt AI's catalog still resolves on Ollama.

Reads AVAILABLE_MODELS and VRAM_RECOMMENDATION_BANDS straight out of
backend/models.py (parsed with `ast`, so none of the app's dependencies need
to be installed) and asks the Ollama registry for each tag's manifest. A tag
that Ollama has renamed or retired returns 404 here long before a user's
`ollama pull` fails.

It also sanity-checks the bands: every band must point at a catalog model,
the bands must be contiguous, and a band's model must fit in the band's
lower bound (its `min_gb` <= the band's `min_gb`; the first band is the
fallback floor and is exempt).

Usage:
    python tools/check_model_tags.py            # check, exit 1 on any problem
    python tools/check_model_tags.py --sizes    # also print a size table

Needs only the standard library and internet access. Ollama does not need to
be installed (`ollama show <tag>` only works for models already pulled, so
it can't tell whether a tag is still available upstream).
"""

import argparse
import ast
import json
import sys
import urllib.error
import urllib.request
from pathlib import Path

CATALOG_PY = Path(__file__).resolve().parent.parent / "backend" / "models.py"
REGISTRY = "https://registry.ollama.ai/v2/library/{name}/manifests/{tag}"
ACCEPT = "application/vnd.docker.distribution.manifest.v2+json"


def load_catalog(path: Path):
    """Return (models, bands) as plain Python data from the catalog module."""
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    found = {}
    for node in tree.body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1:
            target = node.targets[0]
            if isinstance(target, ast.Name) and target.id in ("AVAILABLE_MODELS", "VRAM_RECOMMENDATION_BANDS"):
                found[target.id] = node.value
    missing = {"AVAILABLE_MODELS", "VRAM_RECOMMENDATION_BANDS"} - found.keys()
    if missing:
        sys.exit(f"error: could not find {', '.join(sorted(missing))} in {path}")

    def value(node):
        # Literals, plus the one non-literal the bands use: float("inf").
        if isinstance(node, ast.Call) and getattr(node.func, "id", None) == "float":
            return float(ast.literal_eval(node.args[0]))
        if isinstance(node, ast.Dict):
            return {value(k): value(v) for k, v in zip(node.keys, node.values)}
        if isinstance(node, ast.List):
            return [value(e) for e in node.elts]
        return ast.literal_eval(node)

    return value(found["AVAILABLE_MODELS"]), value(found["VRAM_RECOMMENDATION_BANDS"])


def fetch_manifest(model_tag: str, timeout: float = 15.0):
    """Return (status, size_bytes or None, error message or None)."""
    name, _, tag = model_tag.partition(":")
    url = REGISTRY.format(name=name, tag=tag or "latest")
    request = urllib.request.Request(url, headers={"Accept": ACCEPT, "User-Agent": "adapt-ai-model-check"})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            manifest = json.load(response)
    except urllib.error.HTTPError as e:
        return e.code, None, f"HTTP {e.code}"
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        return None, None, f"network error: {e}"
    size = sum(layer.get("size", 0) for layer in manifest.get("layers", []))
    return 200, size, None


def check_bands(models, bands):
    problems = []
    by_id = {m["id"]: m for m in models}
    previous_max = 0.0
    for band in bands:
        label = f"band {band['min_gb']}-{band['max_gb']} GB"
        if band["min_gb"] != previous_max:
            problems.append(f"{label}: gap/overlap (previous band ended at {previous_max} GB)")
        previous_max = band["max_gb"]
        model = by_id.get(band["model_id"])
        if model is None:
            problems.append(f"{label}: '{band['model_id']}' is not in AVAILABLE_MODELS")
        elif band is not bands[0] and model["min_gb"] > band["min_gb"]:
            # The first band is the floor/fallback for machines below every
            # model's comfort zone, so it is exempt from the fit check.
            problems.append(
                f"{label}: '{model['id']}' needs {model['min_gb']} GB, more than the band's lower bound"
            )
    if bands and bands[-1]["max_gb"] != float("inf"):
        problems.append("last band should extend to float('inf')")
    return problems


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--sizes", action="store_true", help="print each tag's download size")
    parser.add_argument("--app", type=Path, default=CATALOG_PY, help="path to the file that defines the catalog")
    args = parser.parse_args()

    models, bands = load_catalog(args.app)
    problems = check_bands(models, bands)
    network_errors = 0

    print(f"Checking {len(models)} catalog tags against the Ollama registry...")
    for model in models:
        status, size, error = fetch_manifest(model["id"])
        if status == 200:
            size_text = f"{size / 1e9:.2f} GB" if args.sizes else ""
            print(f"  ok       {model['id']:<20} {size_text}")
        elif status is None:
            network_errors += 1
            print(f"  ERROR    {model['id']:<20} {error}")
        else:
            problems.append(f"'{model['id']}' no longer resolves on Ollama ({error})")
            print(f"  MISSING  {model['id']:<20} {error}")

    if network_errors:
        problems.append(f"{network_errors} tag(s) could not be checked (network error)")

    if problems:
        print("\nProblems found:")
        for problem in problems:
            print(f"  - {problem}")
        return 1
    print("\nAll catalog tags resolve and the VRAM bands are consistent.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
