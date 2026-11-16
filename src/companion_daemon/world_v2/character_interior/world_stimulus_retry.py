from __future__ import annotations
from collections import OrderedDict
from dataclasses import dataclass
from datetime import datetime, timedelta
import json
import logging
from ..contextual_life_retry import CONTEXTUAL_LIFE_RETRY_DELAYS_SECONDS
from ..errors import LedgerIntegrityError
_LOG = logging.getLogger(__name__)
@dataclass(frozen=True)
class _FailedAttempt:
    opportunity_ref: str
    attempt_id: str
    failed_at: datetime
class WorldStimulusRetrySchedule:
    def __init__(self, *, ledger, identity_for_audit):
        self._ledger = ledger
        self._identity_for_audit = identity_for_audit
        self._failures: OrderedDict[str, _FailedAttempt] = OrderedDict()
        self._unreadable_event_refs: set[str] = set()
        self._reported_unresolved: set[str] = set()
        self._history_generation = None
    def retry_deadlines(self, projection, *, attempt_ids: frozenset[str], model_audits=None):
        generation = getattr(self._ledger, "verified_history_generation", lambda: None)()
        if generation != self._history_generation:
            self._failures.clear()
            self._unreadable_event_refs.clear()
            self._reported_unresolved.clear()
            self._history_generation = generation
        attempts: dict[str, dict[str, datetime]] = {}
        unresolved: set[str] = set()
        for item in projection.model_result_audits if model_audits is None else model_audits:
            if item.attempt_id not in attempt_ids:
                continue
            if item.event_ref in self._unreadable_event_refs:
                unresolved.add(item.attempt_id)
                continue
            audit = json.loads(item.audit_json)
            if (
                audit.get("route", {}).get("reason_code")
                != "world_stimulus_appraisal.technical_failure"
                or audit.get("failure_code") is None
            ):
                continue
            try:
                failed = self._failure(item, projection)
            except LedgerIntegrityError:
                self._unreadable_event_refs.add(item.event_ref)
                unresolved.add(item.attempt_id)
                if item.event_ref not in self._reported_unresolved:
                    _LOG.warning(
                        "world stimulus retry_identity_unavailable event=%s attempt=%s",
                        item.event_ref, item.attempt_id,
                    )
                    self._reported_unresolved.add(item.event_ref)
                continue
            except (ValueError, KeyError):
                unresolved.add(item.attempt_id)
                if item.event_ref not in self._reported_unresolved:
                    _LOG.warning(
                        "world stimulus retry_identity_unavailable event=%s attempt=%s",
                        item.event_ref, item.attempt_id,
                    )
                    self._reported_unresolved.add(item.event_ref)
                continue
            self._reported_unresolved.discard(item.event_ref)
            group = attempts.setdefault(failed.opportunity_ref, {})
            group[failed.attempt_id] = max(
                group.get(failed.attempt_id, failed.failed_at), failed.failed_at
            )
        deadlines = {
            opportunity_ref: max(failures.values()) + timedelta(
                seconds=CONTEXTUAL_LIFE_RETRY_DELAYS_SECONDS[
                    min(len(failures), len(CONTEXTUAL_LIFE_RETRY_DELAYS_SECONDS)) - 1
                ]
            )
            for opportunity_ref, failures in attempts.items()
        }
        return deadlines, frozenset(unresolved)
    def _failure(self, item, projection) -> _FailedAttempt:
        cached = self._failures.get(item.event_ref)
        if cached is not None:
            self._failures.move_to_end(item.event_ref)
            return cached
        located = self._ledger.lookup_event_commit(item.event_ref)
        if located is None:
            raise ValueError("world stimulus retry lacks its immutable failure event")
        event, _commit = located
        if event.event_type != "ModelResultRecorded" or event.event_id != item.event_ref:
            raise ValueError("world stimulus retry failure reference is not a model audit")
        identity = self._identity_for_audit(item)
        if identity is None or item.trigger_ref not in identity.source_refs:
            raise ValueError("world stimulus retry lacks its audited causal opportunity")
        process = next((
            process for process in projection.trigger_processes
            if process.source_evidence_ref == item.trigger_ref
            and item.attempt_id in process.attempt_ids
        ), None)
        if process is None:
            raise ValueError("world stimulus retry lacks its exact source process")
        failed = _FailedAttempt(identity.opportunity_ref, item.attempt_id, event.logical_time)
        self._failures[item.event_ref] = failed
        while len(self._failures) > 1024:
            self._failures.popitem(last=False)
        return failed
