"""Stima IRT per capitolo e argomento mediante quadratura su due griglie."""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from functools import lru_cache
from math import exp, sqrt

CHAPTER_GRID = tuple(i / 2 for i in range(-10, 11))
TOPIC_GRID = tuple(i / 2 for i in range(-5, 6))
REFERENCE_GUESS = 0.25
MAX_QUESTIONS = 30
STOP_SD = 0.09


@dataclass(frozen=True)
class Evidence:
    topic_id: int
    difficulty: int
    guess: float
    score: float


@dataclass(frozen=True)
class TopicEstimate:
    ability: float
    variance: float
    probability: float


@dataclass(frozen=True)
class Readiness:
    mean: float
    variance: float
    weight: int

    def public(self) -> dict:
        margin = 1.645 * sqrt(self.variance)
        return {
            "percent": round(100 * self.mean),
            "low": round(100 * max(0, self.mean - margin)),
            "high": round(100 * min(1, self.mean + margin)),
        }


def probability(ability: float, difficulty: int = 2, guess: float = REFERENCE_GUESS) -> float:
    return guess + (1 - guess) / (1 + exp(difficulty - 2 - ability))


@lru_cache(maxsize=256)
def _conditional(prior: float, observations: tuple, chapter: float) -> tuple:
    mass = moment = second = expected = expected_square = 0.0
    for delta in TOPIC_GRID:
        ability = chapter + delta + prior
        weight = exp(-0.5 * (delta / 0.65) ** 2)
        for difficulty, guess, score in observations:
            p = probability(ability, difficulty, guess)
            weight *= p if score else (1 - p)
        mass += weight
        moment += weight * ability
        second += weight * ability**2
        p = probability(ability)
        expected += weight * p
        expected_square += weight * p**2
    return mass, moment / mass, second / mass, expected / mass, expected_square / mass


def estimate(topics: list[dict], evidence: list[Evidence]) -> tuple[dict[int, TopicEstimate], dict[str, Readiness]]:
    chapters = defaultdict(list)
    history = defaultdict(list)
    for topic in topics:
        chapters[topic["chapter"]].append(topic)
    for answer in evidence:
        history[answer.topic_id].append((answer.difficulty, answer.guess, answer.score))

    estimates = {}
    readiness = {}
    for chapter, members in chapters.items():
        by_topic = [
            [_conditional(topic["prior"], tuple(history[topic["id"]]), x) for x in CHAPTER_GRID]
            for topic in members
        ]
        posterior = [exp(-0.5 * (x / 1.65) ** 2) for x in CHAPTER_GRID]
        for conditional in by_topic:
            for i, (mass, *_) in enumerate(conditional):
                posterior[i] *= mass / conditional[len(CHAPTER_GRID) // 2][0]
            normalizer = sum(posterior)
            posterior = [weight / normalizer for weight in posterior]

        total_weight = sum(topic["weight"] for topic in members)
        chapter_mean = [0.0] * len(CHAPTER_GRID)
        chapter_variance = [0.0] * len(CHAPTER_GRID)
        for topic, conditional in zip(members, by_topic, strict=True):
            ability = second = expected = 0.0
            share = topic["weight"] / total_weight
            for i, (_, mean, m2, p, p2) in enumerate(conditional):
                ability += posterior[i] * mean
                second += posterior[i] * m2
                expected += posterior[i] * p
                chapter_mean[i] += share * p
                chapter_variance[i] += share**2 * max(0, p2 - p**2)
            estimates[topic["id"]] = TopicEstimate(ability, max(0, second - ability**2), expected)

        mean = sum(weight * p for weight, p in zip(posterior, chapter_mean, strict=True))
        variance = sum(weight * (var + (p - mean)**2)
                       for weight, p, var in zip(posterior, chapter_mean, chapter_variance, strict=True))
        readiness[chapter] = Readiness(mean, variance, total_weight)
    return estimates, readiness


def select_question(items: list[dict], topics: list[dict], evidence: list[Evidence],
                    estimates: dict[int, TopicEstimate], chapters: dict[str, Readiness]) -> dict | None:
    if len(evidence) >= MAX_QUESTIONS:
        return None
    last_topic = evidence[-1].topic_id if evidence else None
    by_id = {topic["id"]: topic for topic in topics}
    if len(evidence) >= 12:
        available_chapters = {by_id[item["group"]]["chapter"] for item in items}
        if all(chapters[name].variance <= STOP_SD**2 for name in available_chapters):
            return None

    def priority(item):
        topic_id = item["group"]
        estimate = estimates[topic_id]
        return (-by_id[topic_id]["weight"] * estimate.variance,
                abs(item["difficulty"] - 2 - estimate.ability), item["id"])

    return min((item for item in items if item["group"] != last_topic), key=priority, default=None)


def course_readiness(chapters: dict[str, Readiness]) -> Readiness:
    if not chapters:
        return Readiness(0.0, 0.0, 0)
    total = sum(chapter.weight for chapter in chapters.values())
    return Readiness(
        sum(chapter.weight * chapter.mean for chapter in chapters.values()) / total,
        sum((chapter.weight / total)**2 * chapter.variance for chapter in chapters.values()),
        total,
    )
