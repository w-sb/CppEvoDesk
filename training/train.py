"""Offline LoRA training. Supply your own local model, data and optional reward."""
import argparse
import importlib
import json
import os
from pathlib import Path

os.environ["HF_HUB_OFFLINE"] = "1"
import torch
from peft import LoraConfig, PeftModel, get_peft_model
from transformers import AutoModelForCausalLM, AutoTokenizer, GenerationConfig, set_seed
from . import algorithms as alg

RATES = {"sft": 6e-5, "paired": 3e-5, "repair": 2e-5, "dpo": 4e-6, "grpo": 2e-6}


def attach(model, adapter=None):
    if adapter:
        return PeftModel.from_pretrained(model, str(adapter.resolve(strict=True)),
                                         is_trainable=True, local_files_only=True)
    config = LoraConfig(r=8, lora_alpha=16, lora_dropout=0.05,
                        target_modules=["q_proj", "v_proj"], task_type="CAUSAL_LM")
    return get_peft_model(model, config)


def exact(row, response):
    return float(response.strip() == row["expected"].strip())


def optimize(model, tok, data, reward=exact, limit=1024, tokens=96, group=4):
    if group < 2 or not 0 < tokens < limit:
        raise ValueError("Check group size and context budget")
    eos = tok.eos_token_id
    if eos is None:
        raise ValueError("Tokenizer must have EOS")
    pad = eos if tok.pad_token_id is None else tok.pad_token_id

    def prompt(row):
        ids = tok.encode(row["prompt"], add_special_tokens=False)
        if not ids or len(ids) >= limit:
            raise ValueError("Empty or oversized prompt")
        return ids

    def example(row, *fields):
        p = prompt(row)
        pairs = []
        for field in fields:
            c = tok.encode(row[field], add_special_tokens=False)
            if not c:
                raise ValueError("Empty response")
            if c[-1] != eos:
                c.append(eos)
            if len(p) + len(c) > limit:
                raise ValueError("Example exceeds --limit")
            pairs.append((p, c))
        return pairs

    summary = {}
    for stage, lr in RATES.items():
        rows = data.get(stage)
        if not rows:
            continue
        model.train(stage not in ("dpo", "grpo"))
        opt = torch.optim.AdamW([p for p in model.parameters() if p.requires_grad], lr=lr)
        losses = []
        skipped = 0
        if stage == "dpo":
            pairs = [example(row, "chosen", "rejected") for row in rows]
            # Snapshot once before the first update. Keep only scalar differences.
            with torch.no_grad():
                refs = [alg.preference(model, pair, pad).cpu() for pair in pairs]
            for pair, ref in zip(pairs, refs):
                margin = alg.preference(model, pair, pad)
                losses.append(alg.step(alg.dpo(margin, ref.to(model.device)), model, opt))
        elif stage == "grpo":
            for row in rows:
                p = prompt(row)
                ids = torch.tensor([p], device=model.device)
                cfg = GenerationConfig(do_sample=True, temperature=1.0, top_k=0, top_p=1.0,
                    max_new_tokens=min(tokens, limit - len(p)), num_return_sequences=group,
                    eos_token_id=eos, pad_token_id=pad)
                with torch.no_grad():
                    samples = model.generate(ids, attention_mask=torch.ones_like(ids),
                                             generation_config=cfg)[:, len(p):].tolist()
                    completions = [c[:c.index(eos)+1] if eos in c else c for c in samples]
                    rewards = [float(reward(row, tok.decode(c, skip_special_tokens=True)))
                               for c in completions]
                    adv = alg.advantages(rewards, model.device)
                    if adv is None:
                        skipped += 1
                        continue
                    batch = [(p, c) for c in completions]
                    old, mask = alg.logps(model, batch, pad)
                for _ in range(2):
                    current, _ = alg.logps(model, batch, pad)
                    losses.append(alg.step(alg.grpo(current, old, mask, adv), model, opt))
        else:
            for row in rows:
                loss = alg.supervised(model, example(row, "answer"), pad)
                losses.append(alg.step(loss, model, opt))
        summary[stage] = {"steps": len(losses), "skipped": skipped,
                          "mean_loss": sum(losses)/len(losses) if losses else None}
        del opt
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("base", "data", "out", "adapter"):
        parser.add_argument("--"+key, type=Path, required=key != "adapter")
    parser.add_argument("--limit", type=int, default=1024)
    parser.add_argument("--tokens", type=int, default=96)
    parser.add_argument("--group", type=int, default=4)
    parser.add_argument("--reward", help="Trusted local Python module:function")
    parser.add_argument("--seed", type=int, default=42)
    args = parser.parse_args()
    if args.out.exists():
        parser.error("--out must be new")
    data = json.loads(args.data.read_text(encoding="utf-8-sig"))
    if (not isinstance(data, dict) or set(data) - set(RATES)
            or not all(isinstance(v, list) for v in data.values()) or not any(data.values())):
        parser.error("Supply at least one nonempty list of training rows under known stage names")
    reward = exact
    if args.reward:
        module, name = args.reward.split(":")
        reward = getattr(importlib.import_module(module), name)
    set_seed(args.seed)
    path = args.base.resolve(strict=True)
    tok = AutoTokenizer.from_pretrained(path, local_files_only=True)
    device = "cuda" if torch.cuda.is_available() else "cpu"
    dtype = torch.bfloat16 if device == "cuda" and torch.cuda.is_bf16_supported() else torch.float32
    base = AutoModelForCausalLM.from_pretrained(path, local_files_only=True,
                                               use_safetensors=True, dtype=dtype)
    model = attach(base, args.adapter).to(device)
    stats = optimize(model, tok, data, reward, args.limit, args.tokens, args.group)
    if not any(v["steps"] for v in stats.values()):
        raise SystemExit("No update. Check reward diversity.")
    args.out.mkdir(parents=True, exist_ok=False)
    model.save_pretrained(args.out, safe_serialization=True)
    tok.save_pretrained(args.out)
    report = json.dumps(stats, indent=2, allow_nan=False)
    (args.out / "stats.json").write_text(report, encoding="utf8")
    print(report)


if __name__ == "__main__":
    main()
