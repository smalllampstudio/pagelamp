"""Says how well a passage answers a question: four small language models, run with NumPy.

- first (2 MB) is quick and reads every passage of an English page: cross-encoder/ms-marco-TinyBERT-L2-v2, Apache-2.0
- second (11 MB) is better and reads the ones that are left: cross-encoder/ms-marco-MiniLM-L6-v2, Apache-2.0
- every (39 MB) knows about a hundred languages, also when question and page differ: cross-encoder/mmarco-mMiniLMv2-L12-H384-v1, Apache-2.0
- span (15 MB) looks for the very words of the answer, or says that there are none: deepset/minilm-uncased-squad2, CC BY 4.0

tools/make_judge.py packed them.
"""
from __future__ import annotations

import unicodedata
from functools import lru_cache
from importlib.resources import files

_LONGEST = {"first": 160, "second": 256, "every": 200, "span": 384}  # pieces of words of the question and the passage together


class Judge:
    def __init__(self, name: str) -> None:
        import numpy as np

        self.np = np
        self.longest = _LONGEST[name]
        with (files("pagelamp") / "models" / f"{name}.npz").open("rb") as f:
            kept = np.load(f)
            raw = {k: kept[k] for k in kept.files}
        words = raw.pop("vocab").tobytes().decode().split("\n")
        self.vocab = {w: i for i, w in enumerate(words)}
        self.worth = raw.pop("worth").tolist() if "worth" in raw else None  # of each piece, in the models that cut words by it
        self.heads = int(raw.pop("heads"))
        self.layers = sum(k.endswith(".query") for k in raw)
        self.w = {}
        for key, value in raw.items():
            if key.endswith(".scale"):
                continue
            if key == "words":  # large, so its rows are unpacked when they are needed
                self.w[key], self.w["words.scale"] = value, raw["words.scale"][:, None]
            elif key + ".scale" in raw:
                self.w[key] = np.ascontiguousarray((self._open(value) * raw[key + ".scale"][:, None]).T)
            else:
                self.w[key] = value.astype(np.float32)
        if self.worth:
            self.first, self.between, self.end, self.unknown = [0], [2, 2], [2], 3
            self.long, self.least = max(map(len, words)), min(self.worth) - 10
        else:
            self.first, self.between, self.end, self.unknown = [self.vocab["[CLS]"]], [self.vocab["[SEP]"]], [self.vocab["[SEP]"]], self.vocab["[UNK]"]
        self.curve = _curve(np)
        self._known: dict[str, list[int]] = {}

    def _open(self, packed):
        """Two numbers from every byte."""
        np = self.np
        out = np.empty((*packed.shape[:-1], packed.shape[-1] * 2), np.float32)
        out[..., ::2], out[..., 1::2] = packed >> 4, packed & 15
        out -= 8
        return out

    def _pieces(self, word: str) -> list[int]:
        if len(word) > 100 and not self.worth:
            return [self.unknown]
        found = self._known.get(word)
        if found is None:
            found = self._by_worth(word) if self.worth else self._from_the_start(word)
            if len(self._known) < 50_000:
                self._known[word] = found
        return found

    def _from_the_start(self, word: str) -> list[int]:
        """The longest known piece first."""
        found, at = [], 0
        while at < len(word):
            end = len(word)
            while end > at and (("##" if at else "") + word[at:end]) not in self.vocab:
                end -= 1
            if end == at:
                return [self.unknown]
            found.append(self.vocab[("##" if at else "") + word[at:end]])
            at = end
        return found

    def _by_worth(self, word: str) -> list[int]:
        """The pieces that are worth most together."""
        best, back = [0.0] + [-1e18] * len(word), [(0, 0)] * (len(word) + 1)
        for i in range(len(word)):
            for j in range(i + 1, min(len(word), i + self.long) + 1):
                piece = self.vocab.get(word[i:j])
                value = best[i] + (self.worth[piece] if piece is not None else self.least if j == i + 1 else -1e18)
                if value > best[j]:
                    best[j], back[j] = value, (i, self.unknown if piece is None else piece)
        found, at = [], len(word)
        while at:
            at, piece = back[at]
            if not (piece == self.unknown and found and found[-1] == piece):
                found.append(piece)
        return found[::-1]

    def numbers(self, text: str, most: int) -> list[int]:
        """The text as numbers of the model's word list, at most so many."""
        out: list[int] = []
        words = (f"▁{part[at:at + 200]}" if at == 0 else part[at:at + 200] for part in unicodedata.normalize("NFKC", text).split()
                 for at in range(0, len(part), 200)) if self.worth else _words(text)
        for word in words:
            out += self._pieces(word)
            if len(out) >= most:
                return out[:most]
        return out

    def scores(self, question: str, passages: list[str]) -> list[float]:
        """One number for each passage; higher is better. Above 0 it most likely answers."""
        return [float(value) for value in self._each(question, passages, self._worth)]

    def spans(self, question: str, passages: list[str]) -> list[float]:
        """How much more likely each passage holds the words of the answer than that it does not. Only for "span"."""
        return self._each(question, passages, self._best_span)

    def _each(self, question: str, passages: list[str], judge) -> list:
        np = self.np
        ask = [*self.first, *self.numbers(question, 48), *self.between]
        rows = [ask + self.numbers(p, self.longest - len(ask) - 1) + self.end for p in passages]
        out = [None] * len(rows)
        order = sorted(range(len(rows)), key=lambda i: len(rows[i]))
        for at in range(0, len(order), 4):
            group = order[at:at + 4]
            wide = len(rows[group[-1]])
            ids = np.zeros((len(group), wide), np.int64)
            there = np.zeros((len(group), wide), bool)
            for k, i in enumerate(group):
                ids[k, :len(rows[i])] = rows[i]
                there[k, :len(rows[i])] = True
            read = self._run(ids, there, len(ask))
            for k, i in enumerate(group):
                out[i] = judge(read[k, :len(rows[i])], len(ask))
        return out

    def _worth(self, read, asked: int):
        w = self.w
        return ((self.np.tanh(read[0] @ w["pool"] + w["pool.bias"])) @ w["last"] + w["last.bias"])[0]

    def _best_span(self, read, asked: int) -> float:
        ends = read @ self.w["ends"] + self.w["ends.bias"]
        starts, stops = ends[:, 0], ends[:, 1]
        best = max((starts[i] + stops[i:min(i + 30, len(read) - 1)].max() for i in range(asked, len(read) - 1)), default=-99.0)
        return float(best - starts[0] - stops[0])

    def _run(self, ids, there, asked: int):
        np, w = self.np, self.w
        many, wide = ids.shape
        size = w["norm"].shape[1]
        each = size // self.heads
        x = self._open(w["words"][ids]) * w["words.scale"][ids] + w["places"][:wide]
        x = x + w["sides"][np.where(np.arange(wide) < asked, 0, len(w["sides"]) - 1)]
        x = self._even(x, w["norm"])
        away = np.where(there, 0, -1e4).astype(np.float32)[:, None, None, :]
        for layer in range(self.layers):
            def part(name, value):
                flat = value.reshape(-1, value.shape[-1]) @ w[f"{layer}.{name}"] + w[f"{layer}.{name}.bias"]
                return flat.reshape(many, wide, -1)

            q, k, v = (part(n, x).reshape(many, wide, self.heads, each).transpose(0, 2, 1, 3) for n in ("query", "key", "value"))
            a = q @ k.transpose(0, 1, 3, 2) / each ** 0.5 + away
            a -= a.max(-1, keepdims=True)
            np.exp(a, out=a)
            a /= a.sum(-1, keepdims=True)
            x = self._even(x + part("joined", (a @ v).transpose(0, 2, 1, 3).reshape(many, wide, size)), w[f"{layer}.norm1"])
            x = self._even(x + part("narrow", self._bend(part("wide", x))), w[f"{layer}.norm2"])
        return x

    def _bend(self, x):
        """GELU, in place. In parts that fit into the processor's own memory it takes a third of the time."""
        np = self.np
        flat = x.reshape(-1)
        for at in range(0, flat.size, 8192):
            part = flat[at:at + 8192]
            low = np.clip(part, -6, 6)
            low += 6
            low *= 1000
            low += 0.5
            bent = self.curve.take(low.astype(np.int32))
            part[:] = np.where(part > 6, part, bent) if part.max(initial=0) > 6 else bent
        return x

    def _even(self, x, norm):
        x = x - x.mean(-1, keepdims=True)
        x /= self.np.sqrt(self.np.einsum("...i,...i->...", x, x)[..., None] / x.shape[-1] + 1e-12)
        x *= norm[0]
        x += norm[1]
        return x


def _curve(np):
    """GELU at 12,001 places from -6 to 6: looking it up is several times faster than working it out."""
    from math import erf

    return np.array([x * (1 + erf(x / 2 ** 0.5)) / 2 for x in np.linspace(-6, 6, 12_001).tolist()], np.float32)


def _words(text: str):
    """Split the way the model was taught: lower case, no accents, every sign and every Chinese
    character a word of its own."""
    text = "".join(c for c in unicodedata.normalize("NFD", text.lower()) if unicodedata.category(c) != "Mn")
    word = ""
    for c in text:
        if c.isalnum() and not "\u3400" <= c <= "\u9fff":
            word += c
            continue
        if word:
            yield word
            word = ""
        if not c.isspace() and unicodedata.category(c)[0] != "C":
            yield c
    if word:
        yield word


@lru_cache(4)
def judge(name: str) -> Judge | None:
    """One of the models above, or None when NumPy cannot be loaded on this machine."""
    try:
        return Judge(name)
    except (ImportError, OSError):
        return None
