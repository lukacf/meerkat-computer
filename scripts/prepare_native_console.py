#!/usr/bin/env python3
"""Stage exact native Console sources without changing a neighboring checkout.

This prepares test inputs only. Rust compilation is a separate explicit step.
"""

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import tomllib
from pathlib import Path

# Core and Meta ship in the same workspace as of this release.
META_RELEASE = "v0.9.33"
META_REV = "7f28d1791b5353e4929d625337019bc0c17e3ed2"
CORE_REV = "7f28d1791b5353e4929d625337019bc0c17e3ed2"
CORE_VERSION = "0.9.33"
REQUIRED_CORE_VERSION = "0.9.33"
ROOT = Path(__file__).resolve().parents[1]


def require_compatible_release():
    if not re.fullmatch(r"v[0-9]+\.[0-9]+\.[0-9]+", META_RELEASE):
        raise ValueError("Native qualification requires an exact stable release tag")
    if CORE_VERSION != REQUIRED_CORE_VERSION:
        raise ValueError(
            f"No compatible released Meta consumer: {META_RELEASE} uses Meerkat "
            f"{CORE_VERSION}; this candidate requires {REQUIRED_CORE_VERSION}. "
            "Wait for a compatible stable Meta release with native MCP Apps; "
            "unreleased source and historical receipts do not qualify this candidate."
        )
    if META_REV != CORE_REV or META_RELEASE != "v" + CORE_VERSION:
        raise ValueError("Core and Meta must come from the same release")


def validate_release_source(source):
    workspace = tomllib.loads((source / "Cargo.toml").read_text())
    if workspace.get("workspace", {}).get("package", {}).get("version") != META_RELEASE[1:]:
        raise ValueError("Native source has a different release version")
    manifest = tomllib.loads((source / "meta/crates/meerkat-meta/Cargo.toml").read_text())
    if manifest.get("package", {}).get("version") != CORE_VERSION:
        raise ValueError("Native crate has a different release version")
    # Core and Meta now ship in one pinned workspace. Only workspace-local
    # bindings to the exact Core crates in that release are accepted.
    dependencies = manifest["dependencies"]
    if "meerkat" not in dependencies:
        raise ValueError("Missing released Meerkat dependency")
    for name, binding in dependencies.items():
        if name != "meerkat" and not name.startswith("meerkat-"):
            continue
        dep = workspace["workspace"].get("dependencies", {}).get(name, {})
        if (
            not isinstance(binding, dict)
            or binding.get("workspace") is not True
            or {"git", "path", "version"}.intersection(binding)
            or not isinstance(dep, dict)
            or dep.get("version") != "=" + CORE_VERSION
            or dep.get("path") != f"crates/{name}"
            or {"git", "package", "registry"}.intersection(dep)
        ):
            raise ValueError("Native source must use the exact released Meerkat crate versions")
    for name in ("meta/console/mcp-apps-sandbox.cjs", "meta/crates/meerkat-meta/src/http_console/mcp_apps.rs"):
        if not (source / name).is_file():
            raise ValueError("Released Meta source does not include the native MCP Apps host")


def run(command, cwd, env):
    subprocess.run(command, cwd=cwd, env=env, check=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", default="https://github.com/lukacf/meerkat.git")
    parser.add_argument("--output", type=Path, default=ROOT / ".state/native-console-inputs/meta")
    args = parser.parse_args()
    require_compatible_release()
    output = args.output.resolve()
    env = {key: os.environ[key] for key in ("PATH", "HOME", "TMPDIR", "LANG") if key in os.environ}
    if output.exists():
        parser.error("Output already exists; choose a fresh path to preserve prior evidence")
    output.mkdir(parents=True)
    run(["git", "init", "--quiet"], output, env)
    run(["git", "fetch", "--quiet", "--depth=1", args.source, f"refs/tags/{META_RELEASE}"], output, env)
    run(["git", "checkout", "--quiet", "--detach", "FETCH_HEAD"], output, env)
    actual = subprocess.check_output(
        ["git", "rev-parse", "HEAD"], cwd=output, env=env, text=True
    ).strip()
    if actual != META_REV:
        raise RuntimeError("Native Console source revision did not match")
    validate_release_source(output)
    source = ROOT / "tests/native-console/consumer.rs"
    destination = output / "meta/crates/meerkat-meta/examples/computer_native_acceptance.rs"
    shutil.copyfile(source, destination)
    run(["npm", "ci", "--ignore-scripts", "--no-audit", "--no-fund"], output / "meta/console", env)
    run(["node", "node_modules/playwright/cli.js", "install", "chromium"], output / "meta/console", env)
    receipt = {
        "meta_release": META_RELEASE,
        "meta_revision": actual,
        "core_revision": CORE_REV,
        "core_version": CORE_VERSION,
        "consumer_sha256": hashlib.sha256(source.read_bytes()).hexdigest(),
        "source": str(output),
        "rust_build_started": False,
        "build_command": "./scripts/repo-cargo build --locked -p meerkat-meta --example computer_native_acceptance",
    }
    (output.parent / "inputs.json").write_text(json.dumps(receipt, indent=2) + "\n")
    print(json.dumps(receipt, indent=2))


if __name__ == "__main__":
    main()
