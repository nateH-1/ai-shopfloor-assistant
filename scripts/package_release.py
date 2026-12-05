"""Build and bundle the Docker images and configuration for a recipient."""

import argparse
from pathlib import Path
import shutil
import subprocess
import tempfile
import zipfile


ROOT = Path(__file__).resolve().parents[1]
OUTPUT = ROOT / "dist" / "shopfloor-assistant.zip"
BACKEND = "shopfloor-assistant-backend:local"
FRONTEND = "shopfloor-assistant-frontend:local"
CADDY = "caddy:2-alpine"

# Only these files accompany the images. A publisher's .env and data stay local.
BUNDLE_FILES = (
    "compose.images.yaml",
    "compose.caddy.yaml",
    "Caddyfile",
    ".env.images.example",
    "docs/DISTRIBUTION.md",
    "docs/DEPLOYMENT.md",
    "docs/LOCAL_SPEECH.md",
)


def build_images(platform):
    build = ["docker", "buildx", "build", "--load", "--platform", platform]
    subprocess.run([*build, "--tag", BACKEND, "backend"], cwd=ROOT, check=True)
    subprocess.run(
        [*build, "--tag", FRONTEND, "--build-arg", "FLASK_URL=http://backend:5000", "frontend"],
        cwd=ROOT,
        check=True,
    )
    subprocess.run(["docker", "pull", "--platform", platform, CADDY], check=True)


def write_bundle(platform):
    OUTPUT.parent.mkdir(exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=OUTPUT.parent, suffix=".zip.tmp", delete=False) as staging:
        pending = Path(staging.name)
    try:
        with zipfile.ZipFile(pending, "w", zipfile.ZIP_DEFLATED) as bundle:
            bundle.write(ROOT / "docs/QUICKSTART.txt", "START-HERE.txt")
            for name in BUNDLE_FILES:
                bundle.write(ROOT / name, name)
            # Stream the image tar so packaging needs disk space for only the ZIP.
            command = ["docker", "image", "save", "--platform", platform, BACKEND, FRONTEND, CADDY]
            with bundle.open("shopfloor-images.tar", "w", force_zip64=True) as images:
                with subprocess.Popen(command, stdout=subprocess.PIPE) as save:
                    with save.stdout:
                        shutil.copyfileobj(save.stdout, images, length=1024 * 1024)
                    if save.wait():
                        raise subprocess.CalledProcessError(save.returncode, command)
        # A failed build or interrupted export leaves the previous ZIP usable.
        pending.replace(OUTPUT)
    finally:
        pending.unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--platform", choices=["linux/amd64", "linux/arm64"],
        help="Recipient's Linux platform (default: Docker server platform)",
    )
    args = parser.parse_args()
    if not shutil.which("docker"):
        parser.exit(1, "Docker CLI is required to build the release.\n")
    version_format = "{{.Client.APIVersion}} {{.Server.APIVersion}} {{.Server.Os}}/{{.Server.Arch}}"
    client_api, server_api, native_platform = subprocess.check_output(
        ["docker", "version", "--format", version_format], text=True
    ).split()
    if any(tuple(map(int, api.split("."))) < (1, 48) for api in (client_api, server_api)):
        parser.exit(1, "A single-platform export requires Docker CLI and Engine 28+ (API 1.48+).\n")
    if not native_platform.startswith("linux/"):
        parser.exit(1, "Switch Docker to Linux containers before building the release.\n")
    platform = args.platform or native_platform
    print(f"Building release for {platform}", flush=True)
    build_images(platform)
    print("Compressing images and host configuration...", flush=True)
    write_bundle(platform)
    print(f"Created {OUTPUT} for {platform}")


if __name__ == "__main__":
    try:
        main()
    except (OSError, subprocess.CalledProcessError) as error:
        raise SystemExit(f"Release failed: {error}") from None
