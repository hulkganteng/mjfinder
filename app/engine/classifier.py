"""Rule-based (Layer 1) classification.

Why this is not "keyword matching"
----------------------------------
A single keyword never decides a category. The engine:

* requires **at least two distinct indicator groups**,
* requires at least one **strong** group (weight ≥ threshold),
* subtracts weighted **negative indicators** (news, government, education,
  anti-gambling campaigns, advisories) before deciding,
* reports ``UNKNOWN`` when the evidence is thin instead of guessing,
* returns the matched terms **with excerpts and offsets** so a reviewer can
  trace every point of the score back to page text.

Confidence is a triage score, not a calibrated probability.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ..config import load_classification_rules
from ..constants import Category
from ..models import RuleClassification


@dataclass
class IndicatorHit:
    group_id: str
    label: str
    term: str
    count: int
    weight: float
    score: float
    category: str = ""
    excerpts: list[dict[str, Any]] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return {
            "group": self.group_id,
            "label": self.label,
            "term": self.term,
            "count": self.count,
            "weight": self.weight,
            "score": round(self.score, 2),
            "category": self.category,
            "excerpts": self.excerpts[:3],
        }


def _excerpt(text: str, start: int, end: int, pad: int = 90) -> dict[str, Any]:
    left = max(0, start - pad)
    right = min(len(text), end + pad)
    return {
        "excerpt": re.sub(r"\s+", " ", text[left:right]).strip()[:300],
        "offset": start,
    }


class RuleClassifier:
    def __init__(self, rules: dict[str, Any] | None = None, *, rules_path: Path | None = None) -> None:
        payload = rules if rules is not None else load_classification_rules()
        if not payload and rules_path is not None and rules_path.exists():
            payload = json.loads(rules_path.read_text(encoding="utf-8"))
        self.rules: dict[str, Any] = payload or {}
        self.version: str = str(self.rules.get("version", "rules-unversioned"))
        thresholds = self.rules.get("thresholds", {})
        self.report_min_score = float(thresholds.get("report_min_score", 6.0))
        self.report_min_score_non_gambling = float(
            thresholds.get("report_min_score_non_gambling", 4.0)
        )
        self.high_confidence = float(thresholds.get("high_confidence_score", 12.0))
        self.uncertain_below = float(thresholds.get("uncertain_below_score", 3.0))
        self.min_distinct_groups = int(thresholds.get("min_distinct_groups", 2))
        self.min_distinct_groups_non_gambling = int(
            thresholds.get("min_distinct_groups_non_gambling", 1)
        )
        self.strong_weight = float(thresholds.get("strong_group_weight", 4.0))
        self.negative_ratio = float(thresholds.get("negative_dominance_ratio", 1.5))
        self.confidence_floor = float(thresholds.get("confidence_floor", 0.2))
        self.confidence_cap = float(thresholds.get("confidence_cap", 0.9))
        self.positive_groups: list[dict[str, Any]] = self.rules.get("positive_groups", [])
        self.negative_groups: list[dict[str, Any]] = self.rules.get("negative_groups", [])
        self.parked_markers: list[str] = self.rules.get("parked_markers", [])

    # ------------------------------------------------------------------
    def _scan(self, text: str, groups: list[dict[str, Any]]) -> list[IndicatorHit]:
        hits: list[IndicatorHit] = []
        lowered = text.lower()
        for group in groups:
            weight = float(group.get("weight", 1.0))
            best: IndicatorHit | None = None
            for term in group.get("terms", []):
                needle = str(term).lower().strip()
                if len(needle) < 3:
                    continue
                count = lowered.count(needle)
                if not count:
                    continue
                first = lowered.find(needle)
                hit = IndicatorHit(
                    group_id=str(group.get("id", "")),
                    label=str(group.get("label", "")),
                    term=needle,
                    count=count,
                    weight=weight,
                    score=weight * (1.0 + min(count - 1, 4) * 0.1),
                    category=str(group.get("category", "")),
                    excerpts=[_excerpt(text, first, first + len(needle))],
                )
                if best is None or hit.score > best.score:
                    if best is not None:
                        hit.score += 0.05 * (len(best.excerpts) - 1)
                    best = hit
                elif len(best.excerpts) < 3:
                    best.excerpts.append(_excerpt(text, first, first + len(needle)))
                    best.count += 1
            if best is not None:
                hits.append(best)
        return hits

    # ------------------------------------------------------------------
    def classify_text(
        self,
        text: str,
        *,
        title: str = "",
        meta_description: str = "",
        http_status: int | None = None,
        outcome: str | None = None,
        host: str = "",
        url: str = "",
    ) -> RuleClassification:
        unreachable_outcomes = set(self.rules.get("unreachable_outcomes", ["ERROR", "UNREACHABLE", "BLOCKED"]))
        if outcome and outcome.upper() in unreachable_outcomes:
            return RuleClassification(
                category=Category.UNREACHABLE,
                confidence=0.9,
                reason=f"Situs tidak dapat diverifikasi ({outcome}). Bukan bukti ilegal.",
                scores={"unreachable": 1.0},
            )

        haystack = " ".join(part for part in (title, meta_description, text) if part)
        if not haystack.strip():
            return RuleClassification(
                category=Category.UNKNOWN,
                confidence=self.confidence_floor,
                reason="Tidak ada konten publik yang dapat dianalisis.",
                scores={},
            )

        positive = self._scan(haystack, self.positive_groups)
        negative = self._scan(haystack, self.negative_groups)
        parked_hits = [
            marker
            for marker in self.parked_markers
            if marker.lower() in haystack.lower()
        ]

        positive_score = sum(hit.score for hit in positive)
        negative_score = sum(hit.score for hit in negative)
        distinct_groups = len({hit.group_id for hit in positive})
        strong_groups = [hit for hit in positive if hit.weight >= self.strong_weight]
        scores = {
            "positive": round(positive_score, 2),
            "negative": round(negative_score, 2),
            "distinct_positive_groups": float(distinct_groups),
            "strong_groups": float(len(strong_groups)),
            "parked_markers": float(len(parked_hits)),
        }

        parked = [
            {"group": "parked", "label": "Domain parkir", "term": marker, "count": 1, "weight": 6.0, "score": 6.0}
            for marker in parked_hits
        ]

        # Parked domains outrank weak positive noise.
        if parked_hits and positive_score < self.report_min_score:
            return RuleClassification(
                category=Category.PARKED_DOMAIN,
                confidence=round(min(self.confidence_cap, 0.55 + 0.08 * len(parked_hits)), 2),
                reason=(
                    "Konten menunjukkan domain parkir/dijual dan tidak ada indikasi promosi "
                    "judi yang memadai."
                ),
                positive=[],
                negative=parked,
                scores=scores,
            )

        non_gambling_hits = [h for h in positive if h.category != Category.ONLINE_GAMBLING.value]
        gambling_hits = [h for h in positive if h.category == Category.ONLINE_GAMBLING.value]
        has_strong_non_gambling = any(h.weight >= self.strong_weight for h in non_gambling_hits)
        has_strong_gambling = any(h.weight >= self.strong_weight for h in gambling_hits)

        anti_or_advisory = any(h.group_id in {"anti_gambling", "cyber_advisory", "news"} for h in negative)
        salient_haystack = " ".join(part for part in (title, meta_description, url) if part).lower()
        salient_gambling = any(
            str(term).lower().strip() in salient_haystack
            for group in self.positive_groups
            if group.get("category") == Category.ONLINE_GAMBLING.value and float(group.get("weight", 0)) >= self.strong_weight
            for term in group.get("terms", [])
        )
        suspected_injection = (
            bool(gambling_hits)
            and has_strong_gambling
            and distinct_groups >= self.min_distinct_groups
            and positive_score >= self.report_min_score
            and not anti_or_advisory
            and (salient_gambling or positive_score >= self.report_min_score * 1.3)
        )

        negative_dominant = (
            negative_score >= self.report_min_score * 0.8
            and negative_score >= positive_score * self.negative_ratio
            and not suspected_injection
        )
        if negative_dominant:
            return RuleClassification(
                category=Category.LEGITIMATE,
                confidence=round(min(self.confidence_cap, 0.45 + 0.05 * len(negative)), 2),
                reason=(
                    "Indikator negatif (berita/pemerintah/edukasi/kampanye anti-judi/advisori) "
                    "mendominasi dan menurunkan skor positif."
                ),
                positive=[hit.as_dict() for hit in positive],
                negative=[hit.as_dict() for hit in negative],
                scores=scores,
            )

        # Tentukan berapa banyak kelompok positif yang dibutuhkan. Judi memerlukan
        # >=2 kelompok berbeda agar satu kata (mis. "slot") tidak langsung dianggap judi.
        # Kategori lain (fraud, phishing, lending) cukup satu kelompok kuat dengan
        # ambang batas lebih rendah.
        required_groups = self.min_distinct_groups_non_gambling

        if non_gambling_hits:
            min_score = self.report_min_score_non_gambling
        elif gambling_hits:
            min_score = self.report_min_score
        else:
            min_score = self.report_min_score

        if (
            positive_score >= min_score
            and distinct_groups >= required_groups
            and (
                (has_strong_non_gambling and len(non_gambling_hits) >= 1)
                or (gambling_hits and distinct_groups >= self.min_distinct_groups and has_strong_gambling)
            )
            and not negative_dominant
        ):
            top = max(positive, key=lambda hit: hit.score)
            category = top.category or Category.ONLINE_GAMBLING.value
            span = max(self.high_confidence - min_score, 0.01)
            ratio = min(1.0, (positive_score - min_score) / span)
            confidence = self.confidence_floor + (self.confidence_cap - self.confidence_floor) * (
                0.45 + 0.55 * ratio
            )
            if negative_score and not suspected_injection:
                confidence *= max(0.6, 1.0 - negative_score / (positive_score + negative_score + 1e-9) * 0.4)
            host_lower = (host or "").lower()
            is_inst = host_lower.endswith((".ac.id", ".go.id", ".sch.id", ".or.id", ".desa.id", ".mil.id", ".edu"))
            inst_note = " Terindikasi injeksi/deface konten judi pada domain institusi." if (suspected_injection and is_inst) else ""
            return RuleClassification(
                category=Category(category),
                confidence=round(max(self.confidence_floor, min(self.confidence_cap, confidence)), 2),
                reason=(
                    f"Skor indikator positif {positive_score:.1f} dari {distinct_groups} kelompok "
                    f"({len(strong_groups)} kuat), indikator negatif {negative_score:.1f}. "
                    f"Kategori dominan: {top.label}.{inst_note}"
                ),
                positive=[hit.as_dict() for hit in positive],
                negative=[hit.as_dict() for hit in negative],
                scores=scores,
            )

        if positive_score >= self.uncertain_below:
            return RuleClassification(
                category=Category.UNKNOWN,
                confidence=round(self.confidence_floor + 0.05, 2),
                reason=(
                    f"Indikasi lemah (skor {positive_score:.1f}, {distinct_groups} kelompok). "
                    "Bukti belum memadai untuk kategori apa pun; perlu review manusia."
                ),
                positive=[hit.as_dict() for hit in positive],
                negative=[hit.as_dict() for hit in negative],
                scores=scores,
            )

        return RuleClassification(
            category=Category.UNKNOWN,
            confidence=self.confidence_floor,
            reason="Tidak ada indikator yang cukup kuat.",
            positive=[hit.as_dict() for hit in positive],
            negative=[hit.as_dict() for hit in negative],
            scores=scores,
        )
