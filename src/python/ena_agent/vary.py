"""Split per-sample free text into SHARED text (identical in every sample) and the part that
VARIES per sample. Deterministic, no LLM.

Many submitters paste the same protocol paragraph into every sample and change only a few
words (genotype, time point, replicate). The LLM gets confused by the many numbers in the
shared paragraph, so experimental factors are extracted from the varying part only, and
constants are extracted once from the shared part.
"""
from __future__ import annotations

import re
from difflib import SequenceMatcher

KEEP_CONTEXT = 5   # shared runs up to this many tokens are kept as context in the varying view


def _tokens(text: str) -> list[str]:
    # Keep line breaks as tokens so "field: value" lines survive the round trip.
    # Punctuation is its own token, so "22C." and "22C and" still share "22C".
    return re.findall(r"\n|[\w\-/%°µ×½+]+|[^\w\s]", text)


def _join(tokens: list[str]) -> str:
    s = " ".join(tokens)
    s = re.sub(r" ([.,;:)\]}?!])", r"\1", s)
    s = re.sub(r"([(\[{]) ", r"\1", s)
    return re.sub(r" ?\n ?", "\n", s).strip()


def common_template(texts: list[str]) -> list[str]:
    """Approximate token LCS of all texts (progressive pairwise matching)."""
    if not texts:
        return []
    template = _tokens(texts[0])
    for t in texts[1:]:
        toks = _tokens(t)
        sm = SequenceMatcher(None, template, toks, autojunk=False)
        template = [tok for a, _, n in sm.get_matching_blocks() for tok in template[a:a + n]]
    return template


def varying_view(text: str, template: list[str]) -> str:
    """The sample's text with long shared runs replaced by '…'."""
    toks = _tokens(text)
    sm = SequenceMatcher(None, template, toks, autojunk=False)
    shared = [False] * len(toks)
    for _, b, n in sm.get_matching_blocks():
        for i in range(b, b + n):
            shared[i] = True
    out, run = [], []

    def flush():
        if run:
            out.extend(run if len(run) <= KEEP_CONTEXT else ["…"])
            run.clear()

    for tok, sh in zip(toks, shared):
        if sh and tok != "\n":
            run.append(tok)
        else:
            flush()
            out.append(tok)
    flush()
    view = _join(out)
    # Drop lines that are now only an ellipsis.
    return "\n".join(l for l in view.split("\n") if l.strip(" …")).strip()


def split(texts: dict[str, str]) -> tuple[str, dict[str, str]]:
    """-> (shared_text, {sample: varying_text}). With a single sample nothing can be called
    shared, so the whole text counts as varying."""
    if len(texts) < 2:
        return "", dict(texts)
    template = common_template(list(texts.values()))
    return shared_view(next(iter(texts.values())), template), \
        {k: varying_view(v, template) for k, v in texts.items()}


def shared_view(text: str, template: list[str]) -> str:
    """The long shared passages (the copy-pasted protocol), taken from one sample, so they
    read as real sentences. Short shared fragments ("replicate") are left out."""
    toks = _tokens(text)
    sm = SequenceMatcher(None, template, toks, autojunk=False)
    runs = [_join(toks[b:b + n]) for _, b, n in sm.get_matching_blocks()
            if len([t for t in toks[b:b + n] if t != "\n"]) > KEEP_CONTEXT]
    return "\n…\n".join(r for r in runs if r)
