"""Record or verify the exact pair of client images reused by a Harbor study."""

import argparse
import json
import os
import subprocess
from pathlib import Path

PACKAGES = {
    "qwen": ("@qwen-code/qwen-code", "qwen", "0.29.0"),
    "codex": ("@openai/codex", "codex", "0.172.0"),
    "claude": ("@anthropic-ai/claude-code", "claude", "2.1.332"),
    "deepseek": ("@deepseek-ai/dsh", "dsh", "0.2.2-rc.5"),
    "opencode": ("opencode-ai", "opencode", "1.18.4"),
}


def image_ids(harness, revision):
    tags = [f"harbor-study-{harness}:{profile}" for profile in ("baseline", "zg")]
    base, zg = json.loads(
        subprocess.check_output(["docker", "image", "inspect", *tags])
    )
    for image in (base, zg):
        if image["Config"]["Labels"]["org.opencontainers.image.revision"] != revision:
            raise ValueError("Image checkout differs from workflow revision")
    layers = base["RootFS"]["Layers"]
    if (
        zg["Config"]["Labels"]["org.zvec.study.source-image"] != base["Id"]
        or zg["RootFS"]["Layers"][: len(layers)] != layers
        or base["Id"] == zg["Id"]
    ):
        raise ValueError("The zg image must extend the exact baseline client image")
    return {"baseline": base["Id"], "zg": zg["Id"]}


def verify_native(harness, ids):
    package, binary, version = PACKAGES[harness]
    # Inspect local package metadata without invoking a client or contacting its provider.
    check = """
        command -v "$1" >/dev/null
        node -e 'const p = require(process.argv[1]); if (p.version !== process.argv[2]) process.exit(1)' \
            "$(npm root -g)/$2/package.json" "$3"
        if [ "$4" = baseline ]; then
            ! command -v zg && test ! -e "$(npm root -g)/@zvec/zvec-grep"
        else
            zg --version
        fi
    """
    for profile, image in ids.items():
        subprocess.run(
            [
                "docker",
                "run",
                "--rm",
                "--network",
                "none",
                "--entrypoint",
                "sh",
                image,
                "-ec",
                check,
                "sh",
                binary,
                package,
                version,
                profile,
            ],
            check=True,
        )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["record", "verify"])
    parser.add_argument("manifest", type=Path)
    args = parser.parse_args()
    harness = os.environ["HARNESS"]
    revision = os.environ["GITHUB_SHA"]
    ids = image_ids(harness, revision)
    if args.command == "record":
        verify_native(harness, ids)
        candidate = json.loads(
            (Path(os.environ["RUNNER_TEMP"]) / "candidate/manifest.json").read_text()
        )
        if candidate["candidate_commit"] != revision:
            raise ValueError("Candidate checkout differs from workflow revision")
        manifest = {
            "pilot_run": os.environ["GITHUB_RUN_ID"],
            "revision": revision,
            "harness": harness,
            "native_package": PACKAGES[harness][0],
            "native_version": PACKAGES[harness][2],
            "harbor_version": "0.18.0",
            "candidate": candidate,
            "images": ids,
        }
        args.manifest.write_text(json.dumps(manifest, indent=2) + "\n")
    else:
        manifest = json.loads(args.manifest.read_text())
        if (
            manifest["images"] != ids
            or manifest["revision"] != revision
            or manifest["harness"] != harness
            or manifest["pilot_run"] != os.environ["IMAGE_RUN"]
            or manifest["candidate"]["candidate_commit"] != revision
            or manifest["native_version"] != PACKAGES[harness][2]
            or manifest["harbor_version"] != "0.18.0"
        ):
            raise ValueError(
                "Loaded images differ from the selected pilot and its revision"
            )


if __name__ == "__main__":
    main()
