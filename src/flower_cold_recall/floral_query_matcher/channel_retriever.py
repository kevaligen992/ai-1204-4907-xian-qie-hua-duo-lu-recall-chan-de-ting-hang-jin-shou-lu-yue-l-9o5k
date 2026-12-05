"""Point-in-time multi-channel fresh-cut flower retriever with strict future-leakage isolation."""

from __future__ import annotations

import math
import re
from collections import Counter
from typing import Iterable, Sequence

from ..core.coldchain_db import parse_iso_utc_epoch
from .contracts import (
    CHANNEL_FLORIST_REPURCHASE,
    CHANNEL_VARIETY_BM25,
    CHANNEL_VASE_SEMANTIC,
    ChannelHit,
    FloralLotProfile,
    FloristOrderHistory,
    FloristSearchQuery,
)

_TOKEN_SPLIT_RE = re.compile(r"[\s,，、;/|]+")


def tokenize_floral_terms(text: str, extra_tokens: Iterable[str] = ()) -> list[str]:
    """Extract normalized botanical tokens including Chinese 2-char bigrams for recall coverage."""
    tokens: list[str] = []
    raw_parts = [part.strip().lower() for part in _TOKEN_SPLIT_RE.split(text) if part.strip()]
    for extra in extra_tokens:
        cleaned = str(extra).strip().lower()
        if cleaned:
            raw_parts.append(cleaned)
    for part in raw_parts:
        tokens.append(part)
        if len(part) >= 3 and any("\u4e00" <= ch <= "\u9fff" for ch in part):
            for idx in range(len(part) - 1):
                tokens.append(part[idx : idx + 2])
    return tokens


def filter_point_in_time_lots(
    lots: Sequence[FloralLotProfile],
    query_ts: str,
) -> tuple[list[FloralLotProfile], list[str]]:
    """ guard: keep ONLY lots harvested strictly before query_ts to prevent future leakage."""
    query_epoch = parse_iso_utc_epoch(query_ts)
    eligible: list[FloralLotProfile] = []
    excluded_future: list[str] = []
    for lot in lots:
        harvest_epoch = parse_iso_utc_epoch(lot.harvest_ts)
        if harvest_epoch < query_epoch:
            eligible.append(lot)
        else:
            excluded_future.append(lot.lot_id)
    eligible.sort(key=lambda item: item.lot_id)
    excluded_future.sort()
    return eligible, excluded_future


def filter_point_in_time_orders(
    orders: Sequence[FloristOrderHistory],
    query_ts: str,
) -> tuple[list[FloristOrderHistory], int]:
    """ guard: fit repurchase collaborative signals exclusively on past orders (< query_ts)."""
    query_epoch = parse_iso_utc_epoch(query_ts)
    past_orders: list[FloristOrderHistory] = []
    excluded_count = 0
    for order in orders:
        if parse_iso_utc_epoch(order.order_ts) < query_epoch:
            past_orders.append(order)
        else:
            excluded_count += 1
    return past_orders, excluded_count


def _lot_document_terms(lot: FloralLotProfile) -> list[str]:
    corpus_text = " ".join(
        [lot.cultivar_name, lot.cultivar_code, lot.color, lot.grade, *lot.tags]
    )
    return tokenize_floral_terms(corpus_text)


def compute_past_only_bm25_channel(
    query: FloristSearchQuery,
    eligible_lots: Sequence[FloralLotProfile],
    *,
    k1: float = 1.4,
    b: float = 0.65,
    top_n: int = 20,
) -> tuple[list[ChannelHit], dict[str, float]]:
    """Inverted cultivar/color/grade BM25 retrieval using IDF fitted solely on historical lots."""
    if not eligible_lots:
        return [], {}

    query_terms = tokenize_floral_terms(query.query_text, query.preferred_colors)
    if not query_terms:
        return [], {}

    doc_term_counts: dict[str, Counter[str]] = {}
    doc_lengths: dict[str, int] = {}
    doc_freq: Counter[str] = Counter()

    for lot in eligible_lots:
        terms = _lot_document_terms(lot)
        counter = Counter(terms)
        doc_term_counts[lot.lot_id] = counter
        doc_lengths[lot.lot_id] = max(1, len(terms))
        for unique_term in counter:
            doc_freq[unique_term] += 1

    corpus_size = len(eligible_lots)
    avg_dl = sum(doc_lengths.values()) / float(corpus_size)
    idf_map: dict[str, float] = {}
    for term in sorted(set(query_terms)):
        df = doc_freq.get(term, 0)
        idf_map[term] = math.log(1.0 + (corpus_size - df + 0.5) / (df + 0.5))

    scored: list[tuple[float, str, tuple[str, ...], str]] = []
    preferred_set = {c.strip().lower() for c in query.preferred_colors if c.strip()}

    for lot in eligible_lots:
        tf_map = doc_term_counts[lot.lot_id]
        dl = doc_lengths[lot.lot_id]
        bm25_sum = 0.0
        matched: list[str] = []
        for term in sorted(set(query_terms)):
            tf = tf_map.get(term, 0)
            if tf <= 0:
                continue
            matched.append(term)
            denom = tf + k1 * (1.0 - b + b * (dl / avg_dl))
            bm25_sum += idf_map[term] * ((tf * (k1 + 1.0)) / denom)

        color_bonus = 1.15 if lot.color.strip().lower() in preferred_set else 0.0
        stem_fit_ratio = min(1.0, lot.available_stems / max(1.0, float(query.requested_stems)))
        total_score = bm25_sum + color_bonus + 0.35 * stem_fit_ratio
        if bm25_sum > 0.0 or color_bonus > 0.0:
            note = f"bm25={bm25_sum:.4f},color_bonus={color_bonus:.2f},stem_fit={stem_fit_ratio:.2f}"
            scored.append((total_score, lot.lot_id, tuple(matched), note))

    scored.sort(key=lambda item: (-item[0], item[1]))
    hits = [
        ChannelHit(
            lot_id=lot_id,
            channel_name=CHANNEL_VARIETY_BM25,
            raw_score=score,
            channel_rank=rank,
            matched_terms=matched_terms,
            diagnostic_note=note,
        )
        for rank, (score, lot_id, matched_terms, note) in enumerate(scored[:top_n], start=1)
    ]
    return hits, idf_map


def compute_vase_semantic_channel(
    query: FloristSearchQuery,
    eligible_lots: Sequence[FloralLotProfile],
    *,
    top_n: int = 20,
) -> list[ChannelHit]:
    """Cosine similarity over botanical/bloom-stage embedding plus vase-life margin alignment."""
    if not eligible_lots or not query.query_vec:
        return []
    q_norm = math.sqrt(sum(v * v for v in query.query_vec))
    if q_norm <= 1e-12:
        return []

    scored: list[tuple[float, str, str]] = []
    for lot in eligible_lots:
        if len(lot.semantic_vec) != len(query.query_vec):
            continue
        d_norm = math.sqrt(sum(v * v for v in lot.semantic_vec))
        if d_norm <= 1e-12:
            continue
        cosine = sum(a * b for a, b in zip(query.query_vec, lot.semantic_vec)) / (q_norm * d_norm)
        vase_margin = (lot.base_vase_hours - query.min_vase_hours) / max(24.0, query.min_vase_hours)
        vase_factor = max(-0.25, min(0.25, 0.12 * vase_margin))
        combined = cosine + vase_factor
        note = f"cosine={cosine:.4f},vase_margin={vase_margin:.2f}"
        scored.append((combined, lot.lot_id, note))

    scored.sort(key=lambda item: (-item[0], item[1]))
    return [
        ChannelHit(
            lot_id=lot_id,
            channel_name=CHANNEL_VASE_SEMANTIC,
            raw_score=score,
            channel_rank=rank,
            matched_terms=(),
            diagnostic_note=note,
        )
        for rank, (score, lot_id, note) in enumerate(scored[:top_n], start=1)
    ]


def compute_repurchase_collab_channel(
    query: FloristSearchQuery,
    eligible_lots: Sequence[FloralLotProfile],
    past_orders: Sequence[FloristOrderHistory],
    *,
    half_life_days: float = 21.0,
    top_n: int = 20,
) -> list[ChannelHit]:
    """Time-decayed florist repurchase and cultivar collaborative affinity fitted only on past orders."""
    if not eligible_lots or not past_orders:
        return []
    query_epoch = parse_iso_utc_epoch(query.query_ts)
    decay_lambda = math.log(2.0) / max(1.0, half_life_days * 86400.0)

    florist_cultivar_weight: dict[str, float] = {}
    global_cultivar_weight: dict[str, float] = {}

    for order in past_orders:
        age_sec = max(0.0, query_epoch - parse_iso_utc_epoch(order.order_ts))
        recency_weight = math.exp(-decay_lambda * age_sec)
        stem_weight = math.log1p(max(0, order.stems))
        contribution = recency_weight * stem_weight
        global_cultivar_weight[order.cultivar_code] = (
            global_cultivar_weight.get(order.cultivar_code, 0.0) + contribution
        )
        if order.florist_id == query.florist_id:
            florist_cultivar_weight[order.cultivar_code] = (
                florist_cultivar_weight.get(order.cultivar_code, 0.0) + 2.4 * contribution
            )

    scored: list[tuple[float, str, str]] = []
    for lot in eligible_lots:
        direct = florist_cultivar_weight.get(lot.cultivar_code, 0.0)
        global_pop = global_cultivar_weight.get(lot.cultivar_code, 0.0)
        total = direct + 0.35 * global_pop
        if total > 0.0:
            note = f"florist_affinity={direct:.4f},global_pop={global_pop:.4f}"
            scored.append((total, lot.lot_id, note))

    scored.sort(key=lambda item: (-item[0], item[1]))
    return [
        ChannelHit(
            lot_id=lot_id,
            channel_name=CHANNEL_FLORIST_REPURCHASE,
            raw_score=score,
            channel_rank=rank,
            matched_terms=(lot_id,),
            diagnostic_note=note,
        )
        for rank, (score, lot_id, note) in enumerate(scored[:top_n], start=1)
    ]
