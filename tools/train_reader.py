"""Train the model of learned.py. Needs lightgbm and scikit-learn, which PageLamp itself does not.

    python tools/train_reader.py look WMB.jsonl... --wcxb WCXB/dev --to WORK    pages -> numbers and labels
    python tools/train_reader.py train --work WORK [--hold 0] --to reader.npz   numbers -> model
    python tools/train_reader.py there WMB.jsonl... --model held.npz --to reader.npz
                                          adds the trees that say whether a page has its content at all

WMB: the files of WebMainBench (opendatalab, Apache-2.0), where people marked the content in the
page itself. WCXB: the development pages of WCXB (CC BY 4.0) with the content as text. The test
pages of WCXB and a fifth of WebMainBench were never given to this program.
--hold leaves out one of five groups of sites, to see how good the model is on sites it has not seen.
"""
from __future__ import annotations

import argparse
import gzip
import json
import pickle
import re
import sys
import zlib
from collections import Counter
from multiprocessing import Pool
from pathlib import Path
from urllib.parse import urlsplit

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
from pagelamp import core, learned  # noqa: E402

FOLDS = 5
WRAPPERS = ("marked-tail", "marked-text")
TREES = dict(objective="binary", num_leaves=95, max_depth=14, learning_rate=.08, min_data_in_leaf=60, feature_fraction=.4,
             bagging_fraction=.7, bagging_freq=1, verbose=-1, max_bin=127, num_threads=4, seed=7)


def plain(markdown: str) -> list[str]:
    return learned.words(re.sub(r"https?://\S+", " ", learned._ADDRESS.sub("] ", markdown)))


def site(url: str) -> str:
    host = (urlsplit(url).hostname or url).split(".")
    return ".".join(host[-3 if len(host) > 2 and len(host[-1]) == 2 and len(host[-2]) <= 3 else -2:])


def unmark(html: str) -> tuple[str, dict]:
    """The page without the marks of the people who labelled it, every element numbered; and for each number how many
    letters of its text and of the text after it were marked, and how many there are."""
    import lxml.html

    doc = lxml.html.document_fromstring(re.sub(r'<style\b[^>]*id="cc-extraStyle".*?</style>', "", html, flags=re.S))
    marked = set()
    for el in doc.iter():
        if el.get("cc-select") is not None or el.getparent() in marked:
            marked.add(el)
    counts: dict = {}

    def add(key, text, on) -> None:
        if text and text.strip():
            have = counts.setdefault(key, [0, 0])
            size = len("".join(text.split()))
            have[0] += size * on
            have[1] += size

    def home(el):
        """Where the text of a wrapper stands once the wrapper is gone."""
        while True:
            before = el.getprevious()
            while before is not None and before.tag in WRAPPERS:
                inner = [k for k in before if k.tag not in WRAPPERS]
                if inner:
                    return inner[-1], "after"
                before = before.getprevious()
            if before is not None:
                return before, "after"
            el = el.getparent()
            if el is None or el.tag not in WRAPPERS:
                return el, "text"

    for el in doc.iter():
        up = el.getparent()
        if el.tag in WRAPPERS:
            key = home(el)
            add(key, el.text, el in marked)
            inner = [k for k in el if k.tag not in WRAPPERS]
            add((inner[-1], "after") if inner else key, el.tail, up in marked)
        else:
            if isinstance(el.tag, str):
                add((el, "text"), el.text, el in marked)
            if up is not None:
                add((el, "after"), el.tail, up in marked)
    for el in list(doc.iter(*WRAPPERS)):
        el.drop_tag()
    numbered = {}
    for n, el in enumerate(e for e in doc.iter() if isinstance(e.tag, str)):
        for name in list(el.attrib):
            if name.startswith(("cc-", "data-anno", "data-cc")):
                del el.attrib[name]
        if "mark-selected" in (el.get("class") or ""):
            el.set("class", el.get("class").replace("mark-selected", "").strip())
        if el.get("style") == "user-select: none;":
            del el.attrib["style"]
        numbered[str(n)] = counts.get((el, "text")), counts.get((el, "after"))
        el.set("data-y", str(n))
    return lxml.html.tostring(doc, encoding="unicode", doctype="<!DOCTYPE html>"), numbered


class _Watch:
    """Stands in for the model and keeps what it would have been asked."""

    def chances(self, look, kept, article):
        self.seen = look, look.table(kept, article)


def look_at(job) -> dict | None:
    kind, key, url, html, truth = job
    marks = None
    if kind == "wmb":
        html, marks = unmark(html)
    watch = _Watch()
    learned.model = lambda: watch
    try:
        ready, found, notes = core._prepare_html(html, False)
        page = core.Reader._to_page(ready, url, "http", core.Want(), found=found, notes=notes)
        look, table = watch.seen
    except Exception as error:
        print(kind, key, repr(error)[:200], flush=True)
        return None
    labels = []
    want = plain(truth)
    runs = set(zip(*(want[i:] for i in range(4))))
    line = f" {' '.join(want)} "
    for p in look.pieces:
        said = learned.words(p.text)
        if marks is not None:
            have = [marks.get(el.get("data-y") or "", (None, None))[after] for el, after, _ in p.places]
            all_ = sum(h[1] for h in have if h)
            labels.append(sum(h[0] for h in have if h) / all_ if all_ else -1)
        elif len(said) < 4:
            labels.append(float(f" {' '.join(said)} " in line) if said else -1)
        else:
            own = list(zip(*(said[i:] for i in range(4))))
            labels.append(sum(run in runs for run in own) / len(own))
    names, own = learned.named(look.pieces)
    return dict(kind=kind, key=key, url=url, fold=zlib.crc32(site(url).encode()) % FOLDS, table=table.astype(np.float32),
                boxes=np.array(look.boxes, np.int32), names=names, own=own, y=np.array(labels, np.float32),
                size=np.array([p.size for p in look.pieces], np.float32), said=[" ".join(learned.words(p.text)) for p in look.pieces],
                truth=" ".join(want), now=" ".join(plain(page.markdown)))


def jobs(wmb: list[str], wcxb: str | None):
    for name in wmb:
        with (gzip.open if name.endswith(".gz") else open)(name, "rt", encoding="utf-8") as f:
            for line in f:
                row = json.loads(line)
                yield "wmb", row.get("track_id") or name, row["url"], row["html"], row["convert_main_content"]
    for path in sorted(Path(wcxb).glob("html/*.html.gz")) if wcxb else ():
        about = json.loads((Path(wcxb) / "ground-truth" / path.name.replace(".html.gz", ".json")).read_text())
        if about.get("url") and about["ground_truth"].get("main_content") and path.name != "0283.html.gz":  # one page of 25 MB
            yield "wcxb", path.name[:4], about["url"], gzip.open(path, "rt", errors="replace", newline="").read(), about["ground_truth"]["main_content"]


class Data:
    def __init__(self, work: str):
        import scipy.sparse as sp

        rows = []
        for path in sorted(Path(work).glob("look-*.pkl")):
            with path.open("rb") as f:
                while True:
                    try:
                        rows.append(pickle.load(f))
                        for name in ("names", "own"):  # as numbers they take a tenth of the memory
                            rows[-1][name] = [np.array(row, np.int32) for row in rows[-1][name]]
                    except EOFError:
                        break
        self.pages = [{k: r[k] for k in ("kind", "key", "url", "fold", "said", "truth", "now")} for r in rows]
        many = np.array([len(r["y"]) for r in rows])
        self.start = np.r_[0, np.cumsum(many)]
        self.page = np.repeat(np.arange(len(rows)), many)
        self.fold = np.array([r["fold"] for r in rows])[self.page]
        self.y = np.concatenate([r["y"] for r in rows])
        self.size = np.concatenate([r["size"] for r in rows])
        self.boxes = np.vstack([r["boxes"] for r in rows])
        self.table = np.vstack([r.pop("table") for r in rows])
        self.known = self.y >= 0
        weight = np.sqrt(np.minimum(self.size, 400))
        weight = weight / np.bincount(self.page, weight)[self.page] * 20
        self.weight = weight * np.where(np.array([r["kind"] == "wcxb" for r in rows])[self.page], .7, 1)

        def matrix(name):
            lists = [row for r in rows for row in r[name]]
            long = np.array([len(row) for row in lists])
            values = np.repeat(1 / np.sqrt(np.maximum(long, 1)), long).astype(np.float32)
            return sp.csr_matrix((values, np.concatenate(lists), np.r_[0, np.cumsum(long)]), (len(lists), learned.SLOTS))

        self.names, self.own = matrix("names"), matrix("own")

    def by_page(self, make, *values):
        return np.vstack([make(np, *(v[a:b] for v in values), self.size[a:b], self.boxes[a:b]) for a, b in zip(self.start, self.start[1:])])


def word_model(data: Data, matrix, rows, alpha: float):
    from sklearn.linear_model import SGDClassifier

    model = SGDClassifier(loss="log_loss", alpha=alpha, max_iter=5, tol=None, random_state=0, average=True)
    return model.fit(matrix[rows], data.y[rows] >= .5, sample_weight=data.weight[rows] * 9)


def tree_model(data: Data, table, rows, many: int):
    import lightgbm as lgb

    return lgb.train(TREES, lgb.Dataset(table[rows], (data.y[rows] >= .5).astype(int), weight=data.weight[rows]), many)


def pack_words(name: str, model) -> dict:
    weights = model.coef_[0]
    scale = np.abs(weights).max() / 32000
    return {name: np.round(weights / scale).astype(np.int16), name + ".scale": np.array([scale, model.intercept_[0]], np.float64)}


def pack_trees(name: str, model) -> dict:
    feature, limit, left, right, value, roots = [], [], [], [], [], []

    def add(node) -> int:
        if "leaf_value" in node:
            value.append(node["leaf_value"])
            return -len(value)
        at = len(feature)
        feature.append(node["split_feature"])
        limit.append(node["threshold"])
        left.append(0)
        right.append(0)
        assert node["decision_type"] == "<="
        left[at], right[at] = add(node["left_child"]), add(node["right_child"])
        return at

    for tree in model.dump_model()["tree_info"]:
        roots.append(add(tree["tree_structure"]))
    # Rounded down, so that a number of 32 bits falls on the same side as before.
    limit32 = np.array(limit, np.float32)
    limit32 = np.where(limit32 > np.array(limit), np.nextafter(limit32, np.float32(-np.inf)), limit32)
    return {f"{name}.feature": np.array(feature, np.int16), f"{name}.limit": limit32, f"{name}.left": np.array(left, np.int32),
            f"{name}.right": np.array(right, np.int32), f"{name}.value": np.array(value, np.float32), f"{name}.roots": np.array(roots, np.int32)}


def train(data: Data, hold: int | None, trees: tuple[int, int]) -> dict:
    """Every stage learns from what the stage before says about sites that it has not seen."""
    use = data.known & (data.fold != (-1 if hold is None else hold))
    folds = [f for f in range(FOLDS) if f != hold]
    out: dict = {}
    scores = {}
    for name, matrix, alpha in (("names", data.names, 3e-7), ("words", data.own, 1e-6)):
        scores[name] = np.zeros(len(data.y), np.float32)
        for f in folds:
            these = data.fold == f
            scores[name][these] = word_model(data, matrix, np.flatnonzero(use & ~these), alpha).decision_function(matrix[these])
        out |= pack_words(name, word_model(data, matrix, np.flatnonzero(use), alpha))
    table = data.by_page(learned.with_words, data.table, scores["names"], scores["words"])
    print("word models done", table.shape, flush=True)
    chance = np.zeros(len(data.y), np.float32)
    for f in folds:
        these = data.fold == f
        chance[these] = tree_model(data, table, use & ~these, trees[0]).predict(table[these])
    out |= pack_trees("first", tree_model(data, table, use, trees[0]))
    print("first trees done", flush=True)
    table = data.by_page(learned.with_neighbours, table, chance)
    out |= pack_trees("second", tree_model(data, table, use, trees[1]))
    return out


def emptied(html: str, marks: dict, titles: bool) -> str:
    """The page without its content, as a reader without JavaScript gets it from some sites. titles: they stay."""
    import lxml.html

    doc = lxml.html.document_fromstring(html)
    for el in doc.iter():
        if isinstance(el.tag, str):
            text, after = marks.get(el.get("data-y") or "", (None, None))
            if text and text[0] * 2 > text[1] and not (titles and any(up.tag in ("h1", "h2", "title") for up in (el, *el.iterancestors()))):
                el.text = None
            if after and after[0] * 2 > after[1]:
                el.tail = None
    return lxml.html.tostring(doc, encoding="unicode", doctype="<!DOCTYPE html>")


class _Asked(learned.Model):
    """The model without the sites of the first group; keeps what it is asked about the page."""
    path = ""

    def __init__(self):
        self.np, self.w = np, dict(np.load(self.path))

    def there(self, look, chances, kept, article):
        self.row = learned.of_page(np, look, chances, kept, article)[0]
        return 1.0


def _start(path: str) -> None:
    _Asked.path = path
    model = _Asked()
    learned.model = lambda: model


def whole_and_emptied(job) -> list:
    kind, key, url, html, truth = job
    html, marks = unmark(html)
    out = []
    for state, text in enumerate((html, emptied(html, marks, False), emptied(html, marks, True))):
        try:
            learned.model().row = None
            ready, found, notes = core._prepare_html(text, False)
            core.Reader._to_page(ready, url, "http", core.Want(), found=found, notes=notes)
        except Exception:
            continue
        if learned.model().row is not None:
            out.append((site(url), state, len(plain(truth)), learned.model().row))
    return out


def train_there(rows: list) -> dict:
    import lightgbm as lgb

    x, y = np.array([r[3] for r in rows]), np.array([r[1] == 0 for r in rows])
    group = np.array([zlib.crc32(r[0].encode()) % 6 for r in rows])
    how = dict(objective="binary", num_leaves=8, learning_rate=.06, min_data_in_leaf=25, feature_fraction=.5, bagging_fraction=.8,
               bagging_freq=1, verbose=-1, num_threads=4, seed=7)

    def fit(use):
        return lgb.train(how, lgb.Dataset(x[use], y[use].astype(int), weight=np.where(y, 2, 1)[use]), 120)

    said = np.zeros(len(y))
    for g in range(6):
        said[group == g] = fit(group != g).predict(x[group == g])
    state = np.array([r[1] for r in rows])
    real = y & (np.array([r[2] for r in rows]) >= 40)
    for limit in (.05, .08, .1, .12, .15, .2):
        print(f"limit {limit}: whole pages doubted {(said[real] < limit).mean():.3f}, emptied ones noticed {(said[state == 1] < limit).mean():.3f}, "
              f"with their titles {(said[state == 2] < limit).mean():.3f}")
    return pack_trees("page", fit(np.ones(len(y), bool)))


def f1(text: str, truth: str) -> tuple[float, float, float]:
    a, b = Counter(text.split()), Counter(truth.split())
    both, n, m = (a & b).total(), a.total(), b.total()
    if not both:
        return (float(n == m),) * 3
    return 2 * both / (n + m), both / n, both / m


def main() -> None:
    ask = argparse.ArgumentParser()
    ask.add_argument("what", choices=("look", "train", "there"))
    ask.add_argument("wmb", nargs="*")
    ask.add_argument("--wcxb")
    ask.add_argument("--work", default="work")
    ask.add_argument("--hold", type=int)
    ask.add_argument("--model")
    ask.add_argument("--to", required=True)
    given = ask.parse_args()
    if given.what == "look":
        Path(given.to).mkdir(parents=True, exist_ok=True)
        done = 0
        with Pool(4, maxtasksperchild=200) as pool, open(Path(given.to) / "look-0.pkl", "wb") as f:
            for row in pool.imap_unordered(look_at, jobs(given.wmb, given.wcxb), chunksize=4):
                if row is not None:
                    pickle.dump(row, f)
                    done += 1
        print(done, "pages")
    elif given.what == "there":
        rows = []
        with Pool(4, _start, (given.model,)) as pool:
            for some in pool.imap_unordered(whole_and_emptied, (job for job in jobs(given.wmb, None) if zlib.crc32(site(job[2]).encode()) % FOLDS == 0), chunksize=4):
                rows += some
        np.savez_compressed(given.to, **dict(np.load(given.to)) | train_there(rows))
    else:
        np.savez_compressed(given.to, **train(Data(given.work), given.hold, (170, 120)))


if __name__ == "__main__":
    main()
