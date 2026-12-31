"""CPU integration check with random weights and a synthetic alphabet."""
import math
import torch
from tokenizers import Tokenizer, models, pre_tokenizers
from transformers import Qwen2Config, Qwen2ForCausalLM, PreTrainedTokenizerFast
from .train import attach, optimize
from . import algorithms as alg


def tiny():
    vocab = {str(i): i for i in range(32)}
    raw = Tokenizer(models.WordLevel(vocab))
    raw.pre_tokenizer = pre_tokenizers.Whitespace()
    tok = PreTrainedTokenizerFast(tokenizer_object=raw, eos_token="1", pad_token="0")
    model = Qwen2ForCausalLM(Qwen2Config(vocab_size=32, hidden_size=16,
        intermediate_size=32, num_hidden_layers=1, num_attention_heads=2,
        num_key_value_heads=1, max_position_embeddings=64,
        eos_token_id=1, pad_token_id=0, bos_token_id=2))
    return model, tok


def main():
    torch.manual_seed(42)
    torch.set_num_threads(1)
    base, tok = tiny()
    model = attach(base)
    scores, mask = alg.logps(model, [([4], [3, 1]), ([6, 7], [8, 9, 1])], 0)
    assert mask.tolist() == [[True, True, False, False], [False, True, True, True]]
    assert not scores[~mask].any()
    assert alg.advantages([1, 1], "cpu") is None
    states = {k: p.detach().clone() for k, p in model.named_parameters() if not p.requires_grad}
    for stage in ("sft", "paired", "repair", "dpo", "grpo"):
        row = dict(prompt="2 3", answer="4", chosen="5 6", rejected="7")
        params = [p for p in model.parameters() if p.requires_grad]
        before = [p.detach().clone() for p in params]
        def reward(row, answer):
            return sum(int(token) for token in answer.split())
        result = optimize(model, tok, {stage: [row]}, reward, limit=32, tokens=6)[stage]
        assert result["steps"] == (2 if stage == "grpo" else 1)
        assert math.isfinite(result["mean_loss"])
        assert any(not torch.equal(a, b) for a, b in zip(before, params))
        print(stage, "OK", result["steps"])
    assert all(torch.equal(states[k], p) for k, p in model.named_parameters() if k in states)
    print("Frozen base OK")


if __name__ == "__main__":
    main()
