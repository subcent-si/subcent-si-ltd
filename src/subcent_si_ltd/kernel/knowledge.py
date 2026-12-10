"""Knowledge loop: turn recorded failures into lessons that shape the next attempt.

This is the "Act" half of the PDCA cycle made concrete. Induction is *statistical, not
speculative*: a lesson is only proposed once the same ``(role, error_class)`` signature
has repeated enough times to be a pattern rather than one bad day, and the lesson body
is derived from what was actually observed (the recorded detail), never invented.

Lessons are credited with outcomes via :meth:`KnowledgeService.credit`, and
:func:`retire_ineffective_lessons` drops ones that have been applied often enough to
judge and never helped — knowledge that cannot be shown to work is not kept.
"""

from __future__ import annotations

from dataclasses import dataclass

from .envelope import Outcome, signature_for
from .store import KernelStore

GLOBAL_ROLE = "global"


@dataclass(frozen=True)
class Lesson:
    """An induced, currently-active lesson."""

    lesson_id: int
    role: str
    body: str


class KnowledgeService:
    """Records outcomes and induces/retires lessons on top of :class:`KernelStore`."""

    def __init__(
        self,
        store: KernelStore,
        *,
        min_occurrences: int = 3,
        min_applications: int = 5,
        max_success_rate: float = 0.2,
    ) -> None:
        if min_occurrences < 1:
            raise ValueError("min_occurrences must be >= 1")
        if min_applications < 1:
            raise ValueError("min_applications must be >= 1")
        if not 0.0 <= max_success_rate <= 1.0:
            raise ValueError("max_success_rate must be within [0, 1]")
        self._store = store
        self._min_occurrences = min_occurrences
        self._min_applications = min_applications
        self._max_success_rate = max_success_rate

    def record_attempt(
        self,
        *,
        role: str,
        outcome: Outcome,
        error_class: str = "",
        detail: str = "",
        guidance_applied: bool = False,
    ) -> None:
        """Record one attempt as a fact; success and failure both count."""
        succeeded = outcome is Outcome.SUCCESS
        signature = "" if succeeded else signature_for(role, error_class)
        self._store.knowledge.record(
            role=role,
            succeeded=succeeded,
            error_class=error_class,
            signature=signature,
            detail=detail,
        )
        if guidance_applied:
            self._store.knowledge.mark_applied(role=role, succeeded=succeeded)

    def guidance_for(self, role: str) -> str:
        """Current lesson text for ``role`` (empty when nothing has been learned)."""
        return self._store.knowledge.active_lesson_for(role)

    def induce_lessons(self, *, max_new: int = 3) -> tuple[Lesson, ...]:
        """Propose a lesson per signature that crossed the repetition threshold.

        A signature already covered by an active lesson is skipped, so repeated runs are
        idempotent and never pile up duplicates of the same knowledge.
        """
        created: list[Lesson] = []
        for signature, occurrences in self._store.knowledge.top_signatures(limit=max(1, max_new) * 4):
            if len(created) >= max(1, max_new):
                break
            if occurrences < self._min_occurrences:
                continue
            role, _, error_class = signature.partition("|")
            if not role or not error_class:
                continue
            if self._covered(role, error_class):
                continue
            body = (
                f"role={role} failed {occurrences}x with {error_class}; "
                f"before retrying, check the last failure detail and change the approach "
                f"rather than repeating it."
            )
            lesson_id = self._store.knowledge.add_lesson(role=role, body=body)
            created.append(Lesson(lesson_id=lesson_id, role=role, body=body))
        return tuple(created)

    def _covered(self, role: str, error_class: str) -> bool:
        marker = f"with {error_class};"
        for _, lesson_role, body, status in self._store.knowledge.all_lessons():
            if status == "active" and lesson_role == role and marker in body:
                return True
        return False

    def retire_ineffective(self) -> tuple[int, ...]:
        """Retire lessons applied enough times to judge that never produced success."""
        return self._store.knowledge.retire_ineffective_lessons(
            min_applications=self._min_applications,
            max_success_rate=self._max_success_rate,
        )

    def active_lessons(self) -> tuple[Lesson, ...]:
        return tuple(
            Lesson(lesson_id=lesson_id, role=role, body=body)
            for lesson_id, role, body, status in self._store.knowledge.all_lessons()
            if status == "active"
        )
