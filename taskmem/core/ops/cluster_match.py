"""Cluster matching (B21): an English and a Lithuanian keyword set per subject, matched against waves.

Task titles in this vault are mixed Lithuanian and English while memory trunks are written in English, so
plain token overlap misses most matches (B20's cluster_suggest proposed weak tags for the MD waves). Each
trunk (and branch) now carries two sets:
  keywords     English routing words (the existing field)
  keywords_lt  Lithuanian words for the same subject
Both are compared as stems: ASCII-folded, lower-cased, one Lithuanian/English ending stripped, cut to
STEM letters, so inflections fold together (efektai / efektų → "efekt", garso / garsų → "gars",
animacija / animacijos → "animac", effects → "effect").

cluster_match(realm) scores every open wave against every tagged trunk. A wave's texts are its title and
its task titles; a text hits a trunk when it shares a stem with the trunk's keyword sets (its branches'
included), or two stems with its titles and purposes. coverage = texts hit / texts. The advice per wave:
  keep    its cluster is the best fit
  tag     no cluster yet, one trunk fits    → cluster_tag(wave, cluster)
  retag   tagged, another trunk fits better → check, then cluster_tag / wave_move
  no_fit  no trunk covers it                → extend a trunk's keyword sets, or open a trunk for the subject
Each row lists the LT and EN stems that hit, so the advice can be checked by eye.
"""
from __future__ import annotations

import re

from ..errors import TmError
from ..ids import ascii_fold
from ..store import Store
from .memory import _STOP, find_memory

STEM = 6
FIT = 0.5             # best coverage a fit needs
MARGIN = 0.2          # and its lead over the second trunk
LT_STOP = set("""ir su be is iš į per nuo ant del dėl kaip vietoj prie po apie arba bet kad tik dar jau
naujas nauja nauji visi visiems kiekviena atskira tikras tikra tikri tikru tikrais etapas""".split())
_ENDINGS = sorted("""iuose uose omis imis ijos ijai ija ams oms ems iai ius ios ose ese ai os as is ys us iu ui
io ei a e i o u s""".split(), key=len, reverse=True)
_CODE = re.compile(r"^[A-Z][A-Z0-9]{0,5}-W\d{1,3}\s*")


def stem(word: str) -> str:
    for end in _ENDINGS:
        if word.endswith(end) and len(word) - len(end) >= 3:
            return word[: len(word) - len(end)][:STEM]
    return word[:STEM]


def stems(text: str) -> set[str]:
    words = re.findall(r"[a-z0-9]+", ascii_fold(text or "").lower())
    stop = _STOP | {ascii_fold(w) for w in LT_STOP}
    return {stem(w) for w in words if len(w) >= 3 and w not in stop and not w.isdigit() and
            not re.fullmatch(r"v\d+", w)}


def _sets(meta: dict) -> tuple[set, set, set]:
    en = stems(" ".join(meta.get("keywords") or []))
    lt = stems(" ".join(meta.get("keywords_lt") or []))
    return en, lt, stems(f"{meta.get('title')} {meta.get('purpose')}")


def profiles(store: Store, nodes: dict) -> dict[str, dict]:
    """{trunk ref: {cluster, title, en, lt, other}} for every labelled trunk, its branches folded in."""
    out = {}
    for n in nodes.values():
        if n.kind != "trunk" or not n.label:
            continue
        en, lt, other = _sets(find_memory(store, n.ref, kinds=("trunk",)).meta)
        for k in n.kids:
            if nodes[k].kind == "branch":
                b_en, b_lt, b_other = _sets(find_memory(store, nodes[k].ref, kinds=("branch",)).meta)
                en, lt, other = en | b_en, lt | b_lt, other | b_other
        out[n.ref] = {"cluster": n.label, "title": n.title, "en": en, "lt": lt, "other": other - en - lt}
    return out


def _score(texts: list[set], prof: dict) -> dict:
    hit, lt_hits, en_hits = 0, set(), set()
    for s in texts:
        lt, en = s & prof["lt"], s & prof["en"]
        if lt or en or len(s & prof["other"]) >= 2:
            hit += 1
        lt_hits |= lt
        en_hits |= en
    return {"trunk": None, "cluster": prof["cluster"], "coverage": round(hit / max(len(texts), 1), 2),
            "lt_hits": sorted(lt_hits), "en_hits": sorted(en_hits)}


def _advice(label: str | None, best: dict | None, second: dict | None) -> tuple[str, str | None]:
    if best and best["cluster"] == label and best["coverage"] >= FIT:
        return "keep", None                 # its own cluster is the best match: no lead needed to keep it
    lead = best["coverage"] - (second["coverage"] if second else 0) if best else 0
    fit = best["cluster"] if best and best["coverage"] >= FIT and lead >= MARGIN else None
    if fit and fit == label:
        return "keep", None
    if fit and label is None:
        return "tag", fit
    if fit:
        return "retag", fit
    return "no_fit", None


def wave_texts(nodes: dict, wave_key: str) -> list[set]:
    out, stack = [stems(_CODE.sub("", nodes[wave_key].title))], list(nodes[wave_key].kids)
    while stack:
        k = stack.pop()
        out.append(stems(nodes[k].title))
        stack.extend(nodes[k].kids)
    return [s for s in out if s]


def cluster_match(store: Store, client, realm: str, nodes: dict | None = None) -> list[dict]:
    """Per open wave of the realm: the best and second-best trunk by LT/EN keyword stems, and the advice."""
    from .clusters import realm_tree

    nodes = nodes or realm_tree(store, client, realm)
    profs = profiles(store, nodes)
    out = []
    for n in nodes.values():
        if n.kind != "wave":
            continue
        texts = wave_texts(nodes, n.key)
        ranked = sorted(({**_score(texts, p), "trunk": ref, "title": p["title"]} for ref, p in profs.items()),
                        key=lambda r: -r["coverage"])
        best, second = (ranked + [None, None])[:2]
        advice, cluster = _advice(n.label, best, second)
        out.append({"wave": n.title, "wave_id": n.ref, "label": n.label, "advice": advice, "cluster": cluster,
                    "best": best, "second": second, "texts": len(texts),
                    "action": _action(advice, n, cluster, best)})
    return out


def _action(advice: str, n, cluster: str | None, best: dict | None) -> str | None:
    if advice == "tag":
        return f"cluster_tag({n.ref!r}, {cluster!r})"
    if advice == "retag":
        return (f"check the wave: it reads as {best['title']!r}; if so cluster_tag({n.ref!r}, {cluster!r}) "
                "and move it with cluster_topology's wave_move")
    if advice == "no_fit":
        return ("no trunk covers it: add the subject's words to a trunk with cluster_keywords(trunk, en, lt), "
                "or create a trunk for it (branch_create kind='trunk') and tag that")
    return None


def cluster_keywords(store: Store, target: str, en: list[str] | None = None, lt: list[str] | None = None,
                     replace: bool = False) -> dict:
    """Add (or with replace=True set) a trunk's or branch's English `keywords` and Lithuanian `keywords_lt`."""
    note = find_memory(store, target, kinds=("trunk", "branch"))
    if en is None and lt is None:
        raise TmError("E_SCHEMA", "give en and/or lt keywords")
    with store.lock():
        n = store.read(note.path)
        meta = dict(n.meta)
        for key, words in (("keywords", en), ("keywords_lt", lt)):
            if words is None:
                continue
            clean = [w.strip().lower() for w in words if w and w.strip()]
            old = [] if replace else list(meta.get(key) or [])
            meta[key] = list(dict.fromkeys(old + clean))
        store.write(note.path, meta, n.body, expected_rev=n.meta.get("rev"))
    return {"target": note.basename, "keywords": meta.get("keywords") or [],
            "keywords_lt": meta.get("keywords_lt") or []}
