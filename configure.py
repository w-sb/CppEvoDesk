"""Import one trusted local GGUF and pin its SHA-256 for subsequent integrity checks."""
import argparse
import hashlib
import os
from pathlib import Path
import re
import shutil
import tempfile

RUNTIME = Path(__file__).resolve().parent / "runtime"


def install(source, expected=None, replace=False, runtime=RUNTIME):
    source = source.expanduser().resolve(strict=True)
    dest = runtime / "qwen.gguf"
    pin = runtime / "qwen.sha256"
    if not source.is_file() or source.suffix.lower() != ".gguf":
        raise ValueError("Select a regular .gguf file.")
    if expected and not re.fullmatch("[a-fA-F0-9]{64}", expected):
        raise ValueError("Expected a SHA-256 value in hexadecimal.")
    if dest.is_symlink() or pin.is_symlink() or dest.resolve() == source:
        raise ValueError("Use a separate source file and regular destinations.")
    if (dest.exists() or pin.exists()) and not replace:
        raise FileExistsError("A model is already configured. Back it up before using --replace.")
    with tempfile.TemporaryDirectory(dir=runtime) as stage:
        target = Path(stage) / "new.gguf"
        with source.open("rb") as src:
            if src.read(4) != b"GGUF":
                raise ValueError("Invalid GGUF header.")
            src.seek(0)
            with target.open("xb") as out:
                shutil.copyfileobj(src, out, length=4 * 1024 * 1024)
        with target.open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
        if expected and digest != expected.lower():
            raise ValueError("SHA-256 mismatch. No change made.")
        manifest = Path(stage) / "digest"
        manifest.write_text(digest + "\n", encoding="ascii")
        os.replace(target, dest)
        os.replace(manifest, pin)
        return digest


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("file", type=Path, nargs="?")
    parser.add_argument("--sha256", help="expected digest from your trusted provider")
    parser.add_argument("--replace", action="store_true")
    args = parser.parse_args()
    if not args.file:
        from tkinter import Tk, filedialog
        app = Tk()
        app.withdraw()
        selected = filedialog.askopenfilename(title="Choose a trusted local GGUF", filetypes=[("GGUF", "*.gguf")])
        app.destroy()
        if not selected:
            raise SystemExit("Cancelled.")
        args.file = Path(selected)
    try:
        print("Installed. SHA-256:", install(args.file, args.sha256, args.replace))
    except (OSError, ValueError) as exc:
        raise SystemExit(str(exc)) from exc
