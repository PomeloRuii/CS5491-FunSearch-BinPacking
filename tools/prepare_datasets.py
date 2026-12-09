"""Dataset requirements checker and acquisition helper for OR-Library and Weibull 5k.

The public repository omits raw benchmark literals so upstream data terms are
respected. This script inspects frozen dataset requirements offline and helps
users independently download OR-Library ``binpack3`` or generate synthetic
Weibull 5k streams for fresh experiments.
"""

import argparse
import hashlib
import json
from pathlib import Path
import urllib.request

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
REQUIREMENTS_PATH = ROOT / "data/DATA_REQUIREMENTS.json"
MANIFEST_PATH = ROOT / "phase2/data/manifest.json"
OR3_URL = "https://people.brunel.ac.uk/~mastjjb/jeb/orlib/files/binpack3.txt"


def canonical_sha256(value):
    """Compute canonical SHA-256 hex digest matching frozen dataset contracts.

    Args:
        value: JSON-serializable object containing no NaN or Inf floats.

    Returns:
        Lowercase 64-character hexadecimal SHA-256 digest string.
    """
    encoded = json.dumps(
        value, sort_keys=True, separators=(",", ":"), allow_nan=False
    )
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def load_requirements():
    """Load dataset provenance requirements and split manifest metadata.

    Returns:
        Tuple ``(requirements_dict, manifest_dict)`` parsed from JSON.
    """
    requirements = json.loads(REQUIREMENTS_PATH.read_text(encoding="utf-8"))
    manifest = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
    return requirements, manifest


def check_requirements():
    """Print frozen dataset split counts and expected SHA-256 hashes offline.

    Returns:
        Summary dictionary describing frozen splits and hash expectations.
    """
    requirements, manifest = load_requirements()
    summary = {
        "inputs_in_public_release": not requirements["inputs_are_not_in_public_release"],
        "or3_splits": {
            split: len(ids)
            for split, ids in manifest["instance_ids"]["OR3"].items()
        },
        "weibull_splits": {
            split: len(ids)
            for split, ids in manifest["instance_ids"]["Weibull 5k"].items()
        },
        "partition_hashes": manifest["partition_hashes"],
        "required_inputs": requirements["required_inputs"],
    }
    print(json.dumps(summary, indent=2))
    return summary


def parse_or3_text(raw_text):
    """Parse OR-Library ``binpack3.txt`` text into structured bin-packing instances.

    Args:
        raw_text: Raw ASCII text downloaded from OR-Library ``binpack3.txt``.

    Returns:
        Dictionary mapping instance IDs (e.g., ``u500_00``) to capacity, item
        count, and integer item size lists.

    Raises:
        ValueError: If header counts or item counts do not match the file body.
    """
    tokens = raw_text.split()
    if not tokens:
        raise ValueError("Empty OR-Library binpack3 payload")
    idx = 0
    num_instances = int(tokens[idx])
    idx += 1
    instances = {}
    for _ in range(num_instances):
        name = tokens[idx].strip()
        capacity = int(tokens[idx + 1])
        num_items = int(tokens[idx + 2])
        # Fourth token on each instance header line is the best-known bin count.
        idx += 4
        items = [int(x) for x in tokens[idx : idx + num_items]]
        if len(items) != num_items:
            raise ValueError(f"Truncated items for instance {name}")
        idx += num_items
        instances[name] = {
            "capacity": capacity,
            "num_items": num_items,
            "items": items,
        }
    return instances


def download_or3(output_dir):
    """Download OR-Library ``binpack3.txt`` and save parsed JSON to disk.

    Args:
        output_dir: Destination directory path for ``or3_binpack3.json``.

    Returns:
        Path to the written JSON file.
    """
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    with urllib.request.urlopen(OR3_URL, timeout=30) as response:
        raw_text = response.read().decode("utf-8")
    instances = parse_or3_text(raw_text)
    out_path = output_dir / "or3_binpack3.json"
    out_path.write_text(json.dumps(instances, indent=2), encoding="utf-8")
    print(f"Saved {len(instances)} OR3 instances to {out_path}")
    return out_path


def generate_weibull(seed, output_dir, count=5, num_items=5000, capacity=100):
    """Generate synthetic Weibull 5k online bin-packing instances.

    Note that the upstream FunSearch archive did not publish its exact Weibull
    PRNG seed; instances generated here follow the published methodology
    (shape k=3, scale=45, capacity=100) for new runs rather than matching the
    archival SHA-256 split byte-for-byte.

    Args:
        seed: Integer PRNG seed for ``numpy.random.default_rng``.
        output_dir: Destination directory path for ``weibull_5k.json``.
        count: Number of instances to generate.
        num_items: Items per instance (default 5,000).
        capacity: Bin capacity (default 100).

    Returns:
        Path to the written JSON file.
    """
    rng = np.random.default_rng(seed)
    instances = {}
    for i in range(count):
        # Sample Weibull(shape=3) scaled by 45 and clip to valid integer sizes.
        samples = np.rint(rng.weibull(3.0, size=num_items) * 45.0).astype(int)
        clipped = np.clip(samples, 1, capacity).tolist()
        instances[f"test_{i}"] = {
            "capacity": capacity,
            "num_items": num_items,
            "items": clipped,
        }
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    out_path = output_dir / "weibull_5k.json"
    out_path.write_text(json.dumps(instances, indent=2), encoding="utf-8")
    print(f"Generated {count} Weibull instances (seed={seed}) at {out_path}")
    return out_path


def verify_dataset_file(path):
    """Verify a JSON dataset file against frozen canonical partition hashes.

    Args:
        path: Path to a JSON dataset file to hash.

    Returns:
        Dictionary with computed canonical SHA-256 and matching split name if any.
    """
    _, manifest = load_requirements()
    payload = json.loads(Path(path).read_text(encoding="utf-8"))
    digest = canonical_sha256(payload)
    matched = [
        name
        for name, expected in manifest["partition_hashes"].items()
        if expected == digest
    ]
    result = {
        "path": str(path),
        "canonical_sha256": digest,
        "matched_split": matched[0] if matched else None,
    }
    print(json.dumps(result, indent=2))
    return result


def main():
    """Parse CLI arguments and run the requested dataset helper action."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--check-only",
        action="store_true",
        help="Print frozen split counts and expected hashes offline.",
    )
    parser.add_argument(
        "--download-or3",
        action="store_true",
        help="Download official OR-Library binpack3.txt to --output-dir.",
    )
    parser.add_argument(
        "--generate-weibull",
        action="store_true",
        help="Generate synthetic Weibull 5k instances to --output-dir.",
    )
    parser.add_argument(
        "--seed",
        type=int,
        default=5491,
        help="PRNG seed for synthetic Weibull generation.",
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=ROOT / "data/local_prepared",
        help="Destination directory for downloaded/generated JSON files.",
    )
    parser.add_argument(
        "--verify",
        type=Path,
        help="Verify a local JSON dataset against frozen partition hashes.",
    )
    args = parser.parse_args()

    if args.check_only or not any(
        [args.download_or3, args.generate_weibull, args.verify]
    ):
        check_requirements()
    if args.download_or3:
        download_or3(args.output_dir)
    if args.generate_weibull:
        generate_weibull(args.seed, args.output_dir)
    if args.verify:
        verify_dataset_file(args.verify)


if __name__ == "__main__":
    main()
