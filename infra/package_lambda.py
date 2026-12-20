"""Build Linux x86-64 Python 3.12 Lambda assets without Docker."""
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

root = Path(__file__).resolve().parent
backend = root.parent / "backend"
build = root / "build"
build.mkdir(exist_ok=True)
with tempfile.TemporaryDirectory(dir=build) as tmp:
    package = Path(tmp) / "lambda"
    subprocess.run([
        sys.executable, "-m", "pip", "install", "--no-compile", "--only-binary=:all:",
        "--platform", "manylinux2014_x86_64", "--platform", "manylinux_2_28_x86_64",
        "--platform", "manylinux_2_34_x86_64", "--python-version", "3.12",
        "--implementation", "cp", "--abi", "cp312", "--target", str(package),
        "cedarpy==4.8.7", "boto3==1.42.97", "fastapi==0.128.8", "mangum==0.21.0",
        "pydantic==2.13.5",
    ], check=True)
    for source in backend.glob("*.py"):
        if not source.name.startswith("test_") and source.name != "conftest.py":
            shutil.copy2(source, package / source.name)
    shutil.copy2(backend / "policies.cedar", package / "policies.cedar")
    if "--with-frontend" in sys.argv:
        dist = root.parent / "frontend" / "dist"
        if not (dist / "index.html").exists():
            raise SystemExit("Build the frontend before packaging it")
        shutil.copytree(dist, package / "site")
    destination = build / "lambda"
    if destination.exists():
        shutil.rmtree(destination)
    shutil.move(str(package), destination)
print(f"Lambda package ready at {destination}")
