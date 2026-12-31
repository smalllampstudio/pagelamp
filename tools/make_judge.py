"""Pack the small language models of judge.py. Needs NumPy only.

    python tools/make_judge.py FOLDER HEADS src/pagelamp/models/NAME.npz [--pieces 150000]

FOLDER holds model.safetensors and vocab.txt or tokenizer.json from Hugging Face:

    first    cross-encoder/ms-marco-TinyBERT-L2-v2            2 heads   Apache-2.0
    second   cross-encoder/ms-marco-MiniLM-L6-v2             12 heads   Apache-2.0
    every    cross-encoder/mmarco-mMiniLMv2-L12-H384-v1      12 heads   Apache-2.0   --pieces 150000
    span     deepset/minilm-uncased-squad2                   12 heads   CC BY 4.0

The matrices are kept with 4 bits a number and one scale a row, which costs next to nothing in the
scores and an eighth of the size. --pieces keeps the most frequent pieces of words, and all single signs.
"""
import argparse
import json
import struct
from pathlib import Path

import numpy as np

LAYER = {"attention.self.query": "query", "attention.self.key": "key", "attention.self.value": "value",
         "attention.output.dense": "joined", "intermediate.dense": "wide", "output.dense": "narrow"}
LAST = {"bert.pooler.dense": "pool", "classifier": "last", "classifier.dense": "pool", "classifier.out_proj": "last", "qa_outputs": "ends"}


def tensors(path: Path) -> dict:
    raw = path.read_bytes()
    head = struct.unpack("<Q", raw[:8])[0]
    out = {}
    for name, at in json.loads(raw[8:8 + head]).items():
        if name != "__metadata__" and at["dtype"] == "F32":
            start, end = at["data_offsets"]
            out[name] = np.frombuffer(raw, np.float32, (end - start) // 4, 8 + head + start).reshape(at["shape"])
    return out


def small(matrix):
    """Two numbers from -7 to 7 in every byte, and the scale of each row that loses least."""
    if matrix.shape[1] % 2:
        matrix = np.pad(matrix, ((0, 0), (0, 1)))
    most = np.abs(matrix).max(1, keepdims=True) + 1e-9
    best, least, scales = np.zeros(matrix.shape, np.int8), np.full((len(matrix), 1), np.inf), np.zeros((len(matrix), 1), np.float32)
    for share in (1, .92, .85, .78, .7, .6, .5):
        scale = most * share / 7
        whole = np.clip(np.round(matrix / scale), -7, 7)
        lost = ((whole * scale - matrix) ** 2).sum(1, keepdims=True)
        better = lost < least
        best, least, scales = np.where(better, whole, best).astype(np.int8), np.where(better, lost, least), np.where(better, scale, scales)
    best = (best + 8).astype(np.uint8)
    return best[:, ::2] << 4 | best[:, 1::2], scales[:, 0].astype(np.float32)


ask = argparse.ArgumentParser()
ask.add_argument("folder", type=Path)
ask.add_argument("heads", type=int)
ask.add_argument("to")
ask.add_argument("--pieces", type=int, default=1 << 40)
given = ask.parse_args()
found = tensors(given.folder / "model.safetensors")
keep: dict = {"heads": np.array(given.heads)}
rows = slice(None)
if (given.folder / "vocab.txt").exists():
    vocab = (given.folder / "vocab.txt").read_text(encoding="utf-8").split("\n")[:30522]
else:
    pieces = json.loads((given.folder / "tokenizer.json").read_text(encoding="utf-8"))["model"]["vocab"]
    rows = np.array([i for i, (piece, _) in enumerate(pieces) if i < given.pieces or len(piece.replace("▁", "")) <= 1 and i < len(pieces)])
    vocab = [pieces[i][0] for i in rows]
    keep["worth"] = np.array([pieces[i][1] for i in rows], np.float32)
keep["vocab"] = np.frombuffer("\n".join(vocab).encode(), np.uint8)
for name, value in found.items():
    base, kind = name.rsplit(".", 1)
    if ".encoder.layer." in name:
        number, part = base.split(".encoder.layer.")[1].split(".", 1)
        if part in LAYER:
            new = f"{number}.{LAYER[part]}"
            if kind == "bias":
                keep[new + ".bias"] = value
            else:
                keep[new], keep[new + ".scale"] = small(value)
        elif kind == "weight":  # a LayerNorm
            keep[f"{number}.{'norm1' if part.startswith('attention') else 'norm2'}"] = np.stack([value, found[base + ".bias"]])
    elif base.endswith("LayerNorm") and kind == "weight":
        keep["norm"] = np.stack([value, found[base + ".bias"]])
    elif base.endswith("word_embeddings"):
        keep["words"], keep["words.scale"] = small(value[rows])
    elif base.endswith("position_embeddings"):
        keep["places"] = value[2 if "worth" in keep else 0:].astype(np.float16)  # XLM-R counts its places from 2
    elif base.endswith("token_type_embeddings"):
        keep["sides"] = value
    elif base in LAST and not (base == "bert.pooler.dense" and "qa_outputs.weight" in found):
        keep[LAST[base] + (".bias" if kind == "bias" else "")] = value if kind == "bias" else value.T.astype(np.float16)
np.savez_compressed(given.to, **keep)
print(given.to, Path(given.to).stat().st_size, len(vocab), "pieces")
