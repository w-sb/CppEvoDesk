"""Response-only objectives shared by supervised and preference training."""
import torch
from torch.nn import functional as F


def logps(model, pairs, pad):
    """Pairs contain (prompt ids, completion ids). EOS is scored, padding isn't."""
    if not pairs or any(not p or not c for p, c in pairs):
        raise ValueError("Each sequence needs context and a response")
    device = model.device
    length = max(len(p) + len(c) for p, c in pairs)
    ids = torch.full((len(pairs), length), pad, device=device, dtype=torch.long)
    attention = torch.zeros_like(ids)
    mask = torch.zeros_like(ids[:, 1:], dtype=torch.bool)
    for i, (prompt, answer) in enumerate(pairs):
        end = len(prompt) + len(answer)
        ids[i, :end] = torch.tensor(prompt + answer, device=device)
        attention[i, :end] = 1
        mask[i, len(prompt)-1:end-1] = True
    logits = model(input_ids=ids, attention_mask=attention, use_cache=False).logits
    scores = -F.cross_entropy(logits[:, :-1][mask].float(), ids[:, 1:][mask], reduction="none")
    return scores.new_zeros(mask.shape).masked_scatter(mask, scores), mask


def supervised(model, pairs, pad):
    scores, mask = logps(model, pairs, pad)
    return -scores.sum() / mask.sum()


def preference(model, pairs, pad):
    # Interleave chosen and rejected responses for each context.
    a, b = logps(model, pairs, pad)[0].sum(1).reshape(-1, 2).unbind(1)
    return a - b


def dpo(margin, reference, beta=0.1):
    return -F.logsigmoid(beta * (margin - reference.detach())).mean()


def advantages(rewards, device):
    r = torch.tensor(rewards, dtype=torch.float32, device=device)
    if r.numel() < 2 or r.ndim != 1 or not torch.isfinite(r).all():
        raise ValueError("Expected at least two finite scalar rewards")
    if r.max() == r.min():
        return None
    return (r - r.mean()) / (r.std(unbiased=False) + 1e-6)


def grpo(current, old, mask, advantage, clip=0.2):
    ratio = (current - old.detach()).clamp(-10, 10).exp()
    a = advantage.detach()[:, None]
    objective = torch.minimum(ratio * a, ratio.clamp(1 - clip, 1 + clip) * a)
    return -((objective * mask).sum(1) / mask.sum(1)).mean()


def step(loss, model, optimizer):
    optimizer.zero_grad(set_to_none=True)
    loss.backward()
    torch.nn.utils.clip_grad_norm_(model.parameters(), 1.0, error_if_nonfinite=True)
    optimizer.step()
    return loss.detach().item()
