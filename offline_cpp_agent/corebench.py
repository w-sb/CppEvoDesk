"""Synthetic pairwise ranking checks. No project files, prompts or solutions."""
from random import Random
from . import corecode as cc

SIZES = dict(dev=100, validation=30, regression=30, final=20)
FEATURES = {"file": ("live_def", "stem"), "context": ("included", "test_file"),
            "feedback": ("specific", "summary")}


def measure(root, split, seed, programs):
    rng = Random(f"{split}:{seed}")
    pairs = []
    for i in range(SIZES[split]):
        role = tuple(FEATURES)[i % len(FEATURES)]
        signal, distractor = FEATURES[role]
        shared = {k: rng.randrange(2) for k in cc.ARGS[role].split()}
        shared[signal] = shared[distractor] = 0
        target, other = shared.copy(), shared.copy()
        target[signal] = 1
        if split == "regression":
            if role == "file":
                target["definitions"] += 1
        else:
            other[distractor] = 1
        pairs.append((f"{split}-{i}", role, target, other, split == "regression"))

    def evaluate(code):
        program = cc.Program(code)
        good, counts, missed, gaps = [], dict.fromkeys(FEATURES, 0), {}, {}
        for key, role, target, other, first in pairs:
            margin = program.score(role, target) - program.score(role, other)
            if margin > 0 or (first and margin == 0):
                good.append(key)
                counts[role] += 1
            elif split == "dev":
                missed.setdefault(role, {"ordering": 0})["ordering"] += 1
                delta = gaps.setdefault(role, dict.fromkeys(target, 0))
                for k in target:
                    delta[k] += target[k] - other[k]
        return dict(total=len(pairs), passed=len(good), good=good,
                    by_module=counts, failures=missed, gaps=gaps)

    return [evaluate(c) for c in programs]
