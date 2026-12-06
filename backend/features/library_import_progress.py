# -*- coding: utf-8 -*-

"""Live progress for Library Import scans and imports.

A scan or import runs inside one long API request. While it runs, the page
polls ``GET /api/libraryimport/progress`` and gets a snapshot of this tracker:
which step is running, how far along each step is, and which file, folder or
series is being handled right now. The tracker only holds plain counters and
strings, so updating it is cheap enough to do for every file.
"""

from __future__ import annotations

from threading import Lock
from time import monotonic
from typing import Any, Dict, List, Optional, Sequence, Tuple

PENDING = 'pending'
ACTIVE = 'active'
DONE = 'done'
SKIPPED = 'skipped'

SCAN_STEPS: Tuple[Tuple[str, str], ...] = (
    ('find', 'Finding comic files'),
    ('read', 'Reading filenames and ComicInfo.xml'),
    ('existing', 'Checking series already in your library'),
    ('comicvine', 'Looking up the rest on ComicVine'),
    ('preview', 'Building the review list')
)

IMPORT_STEPS: Tuple[Tuple[str, str], ...] = (
    ('volumes', 'Importing matched series'),
)

_MAX_ID_LENGTH = 64


def clean_progress_id(value: Any) -> Optional[str]:
    """Accept a short client-chosen id made of letters, digits, - and _."""
    if not isinstance(value, str) or not value:
        return None
    value = value[:_MAX_ID_LENGTH]
    if not all(c.isalnum() or c in '-_' for c in value):
        return None
    return value


class LibraryImportProgress:
    """Thread-safe progress state for the running Library Import job."""

    def __init__(self) -> None:
        self._lock = Lock()
        self._state: Optional[Dict[str, Any]] = None

    # region Writing
    def start(
        self,
        mode: str,
        steps: Sequence[Tuple[str, str]],
        progress_id: Optional[str] = None
    ) -> None:
        now = monotonic()
        with self._lock:
            self._state = {
                'id': progress_id,
                'mode': mode,
                'running': True,
                'error': None,
                'started_at': now,
                'finished_at': None,
                'current': None,
                'current_label': None,
                'current_since': now,
                'notices': [],
                'steps': [
                    {
                        'key': key,
                        'label': label,
                        'status': PENDING,
                        'done': None,
                        'total': None,
                        'unit': None,
                        'fraction': None,
                        'detail': None,
                        'started_at': None,
                        'finished_at': None,
                        'eta_basis': 'count',
                        'phase_started_at': None,
                        'phase_base': 0.0
                    }
                    for key, label in steps
                ]
            }

    def _step(self, key: str) -> Optional[Dict[str, Any]]:
        if self._state is None:
            return None
        return next(
            (s for s in self._state['steps'] if s['key'] == key),
            None
        )

    def _set_current(
        self,
        current: Optional[str],
        label: Optional[str] = None
    ) -> None:
        if self._state is None:
            return
        self._state['current_label'] = label
        if current != self._state['current']:
            self._state['current'] = current
            self._state['current_since'] = monotonic()

    def _close_step(self, step: Dict[str, Any], status: str) -> None:
        step['status'] = status
        step['finished_at'] = monotonic()
        if status == DONE and step['total'] is not None:
            step['done'] = step['total']

    def begin(
        self,
        key: str,
        total: Optional[int] = None,
        detail: Optional[str] = None,
        current: Optional[str] = None,
        eta_basis: str = 'count',
        unit: Optional[str] = None
    ) -> None:
        """Start a step. Steps before it that are still open are closed.

        ``eta_basis`` says what the time-left estimate follows: ``count``
        (done of total, restarting whenever the total changes, as each phase of
        a step has its own total) or ``fraction`` (the fraction given to
        ``update``, for steps that can finish before their total).
        """
        with self._lock:
            step = self._step(key)
            if step is None or self._state is None:
                return
            for other in self._state['steps']:
                if other is step:
                    break
                if other['status'] == ACTIVE:
                    self._close_step(other, DONE)
                elif other['status'] == PENDING:
                    self._close_step(other, SKIPPED)

            now = monotonic()
            step.update({
                'status': ACTIVE,
                'done': 0 if total is not None else None,
                'total': total,
                'unit': unit,
                'fraction': None,
                'detail': detail,
                'started_at': now,
                'finished_at': None,
                'eta_basis': eta_basis,
                'phase_started_at': now,
                'phase_base': 0.0
            })
            self._set_current(current)

    def update(
        self,
        key: str,
        *,
        done: Optional[int] = None,
        total: Optional[int] = None,
        unit: Optional[str] = None,
        fraction: Optional[float] = None,
        detail: Optional[str] = None,
        current: Optional[str] = None,
        current_label: Optional[str] = None,
        clear_current: bool = False
    ) -> None:
        """Update the counters, detail line or current item of a step.

        ``current_label`` names what ``current`` is, such as "Last searched".
        Without it the page labels the current item "Now".
        """
        with self._lock:
            step = self._step(key)
            if step is None:
                return
            if total is not None:
                if total != step['total'] and step['eta_basis'] == 'count':
                    step['phase_started_at'] = monotonic()
                    step['phase_base'] = (
                        (done or 0) / total if total else 0.0
                    )
                step['total'] = total
            if done is not None:
                step['done'] = done
            if unit is not None:
                step['unit'] = unit
            if fraction is not None:
                step['fraction'] = max(0.0, min(1.0, fraction))
            if detail is not None:
                step['detail'] = detail
            if current is not None or clear_current:
                self._set_current(current, current_label)

    def complete(self, key: str, detail: Optional[str] = None) -> None:
        with self._lock:
            step = self._step(key)
            if step is None:
                return
            if step['started_at'] is None:
                step['started_at'] = monotonic()
            if detail is not None:
                step['detail'] = detail
            self._close_step(step, DONE)
            self._set_current(None)

    def skip(self, key: str, detail: Optional[str] = None) -> None:
        with self._lock:
            step = self._step(key)
            if step is None:
                return
            if detail is not None:
                step['detail'] = detail
            self._close_step(step, SKIPPED)

    def notice(self, message: str) -> None:
        """Add a message the person should see, such as a rate limit."""
        with self._lock:
            if self._state is not None and message not in self._state['notices']:
                self._state['notices'].append(message)

    def finish(self, error: Optional[str] = None) -> None:
        with self._lock:
            if self._state is None:
                return
            self._state['running'] = False
            self._state['error'] = error
            self._state['finished_at'] = monotonic()
            self._set_current(None)
            if error is None:
                for step in self._state['steps']:
                    if step['status'] == ACTIVE:
                        self._close_step(step, DONE)
                    elif step['status'] == PENDING:
                        self._close_step(step, SKIPPED)

    # region Reading
    def snapshot(self, progress_id: Optional[str] = None) -> Dict[str, Any]:
        """The current state, with times as seconds since they started.

        When ``progress_id`` is given and the tracked job has another id, the
        job the caller started hasn't begun yet, so ``state`` is ``waiting``.
        """
        with self._lock:
            state = self._state
            if state is None or (
                progress_id is not None and state['id'] != progress_id
            ):
                return {'state': 'waiting', 'id': progress_id}

            now = monotonic()
            end = state['finished_at'] or now
            steps: List[Dict[str, Any]] = []
            for step in state['steps']:
                step_end = step['finished_at'] or now
                steps.append({
                    'key': step['key'],
                    'label': step['label'],
                    'status': step['status'],
                    'done': step['done'],
                    'total': step['total'],
                    'unit': step['unit'],
                    'fraction': _step_fraction(step),
                    'detail': step['detail'],
                    'eta': _step_eta(step, now),
                    'elapsed': (
                        round(step_end - step['started_at'], 1)
                        if step['started_at'] is not None else
                        None
                    )
                })

            return {
                'state': (
                    'running' if state['running'] else
                    'failed' if state['error'] else
                    'finished'
                ),
                'id': state['id'],
                'mode': state['mode'],
                'error': state['error'],
                'elapsed': round(end - state['started_at'], 1),
                'current': state['current'],
                'current_label': state['current_label'],
                'current_for': (
                    round(now - state['current_since'], 1)
                    if state['current'] is not None else
                    None
                ),
                'notices': list(state['notices']),
                'steps': steps
            }


def _step_fraction(step: Dict[str, Any]) -> Optional[float]:
    """How far a step is, from 0 to 1, or None when it can't be known."""
    if step['status'] in (DONE, SKIPPED):
        return 1.0
    if step['status'] == PENDING:
        return 0.0
    if step['fraction'] is not None:
        return round(step['fraction'], 4)
    if step['total']:
        return round(min(1.0, (step['done'] or 0) / step['total']), 4)
    return None


def _step_eta(step: Dict[str, Any], now: float) -> Optional[int]:
    """Seconds left in the step's current phase, once it can be guessed."""
    if step['status'] != ACTIVE or step['phase_started_at'] is None:
        return None

    if step['eta_basis'] == 'fraction':
        measure = step['fraction']
    elif step['total']:
        measure = (step['done'] or 0) / step['total']
    else:
        measure = None
    if measure is None:
        return None

    elapsed = now - step['phase_started_at']
    progressed = measure - step['phase_base']
    if elapsed < 3 or progressed < 0.02:
        return None
    return max(0, round(elapsed / progressed * (1 - measure)))


library_import_progress = LibraryImportProgress()
