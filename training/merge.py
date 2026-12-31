"""Merge a trusted, compatible adapter into its own local base in float32."""
import argparse
import os
from pathlib import Path

os.environ["HF_HUB_OFFLINE"] = "1"
from peft import PeftModel
from transformers import AutoModelForCausalLM, AutoTokenizer


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("base", "adapter", "out"):
        parser.add_argument("--"+key, type=Path, required=True)
    args = parser.parse_args()
    if args.out.exists():
        parser.error("--out must be new")
    path = args.base.resolve(strict=True)
    adapter = args.adapter.resolve(strict=True)
    if not (adapter / "adapter_model.safetensors").is_file():
        parser.error("Local safetensors adapter required")
    base = AutoModelForCausalLM.from_pretrained(path, use_safetensors=True, local_files_only=True)
    model = PeftModel.from_pretrained(base, str(adapter), local_files_only=True)
    merged = model.merge_and_unload(safe_merge=True)
    tok = AutoTokenizer.from_pretrained(path, local_files_only=True)
    args.out.mkdir(parents=True, exist_ok=False)
    merged.save_pretrained(args.out, safe_serialization=True)
    tok.save_pretrained(args.out)


if __name__ == "__main__":
    main()
