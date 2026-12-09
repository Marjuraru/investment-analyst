"""Read-only point-in-time selection of normalized SEC issuer observations."""

import json
from collections import defaultdict
from collections.abc import Mapping
from datetime import UTC, date, datetime
from uuid import UUID

from investment_analyst.core.models import DataFrequency, DataQuality, NormalizedObservation
from investment_analyst.providers.asset_config import (
    SecAccountingStandard,
    SecAssetConfiguration,
)
from investment_analyst.providers.fundamentals.sec_companyfacts_normalizer import (
    SecCompanyFactsNormalizationError,
    sec_expected_observation_transformation_version,
    sec_transformation_version,
)
from investment_analyst.providers.fundamentals.sec_fact_models import (
    REVENUE_ALIAS_TRANSFORMATION_VERSION,
    REVENUE_FIELD_NAME,
    resolve_sec_fact_definition,
)
from investment_analyst.providers.fundamentals.sec_query_models import (
    SecFundamentalAmbiguityPolicy,
    SecFundamentalPeriodView,
    SecFundamentalPointInTimeResult,
    SecFundamentalQuery,
    SecFundamentalRevisionConflict,
    SecSelectedFundamentalFact,
    allowed_sec_fundamental_fields,
)
from investment_analyst.providers.fundamentals.sec_raw_records import (
    aapl_sec_configuration,
)
from investment_analyst.storage import LocalStorage

_ALLOWED_FIELDS = frozenset(allowed_sec_fundamental_fields())
_REQUIRED_RECORD_KEY_FIELDS = frozenset(
    {
        "accession_number",
        "taxonomy",
        "tag",
        "unit",
        "period",
        "companyfacts_record_id",
        "submissions_record_id",
    }
)
_OPTIONAL_RECORD_KEY_FIELDS = frozenset({"form", "fiscal_year", "fiscal_period"})


class SecFundamentalQueryError(RuntimeError):
    """Base error for local SEC fundamental queries."""


class MalformedSecFundamentalObservationError(SecFundamentalQueryError):
    """Raised when an apparent SEC observation has invalid audit metadata."""


class AmbiguousSecFundamentalRevisionError(SecFundamentalQueryError):
    """Raised when equally available revisions disagree semantically."""


class SecFundamentalTraceabilityError(SecFundamentalQueryError):
    """Raised when the selected in-memory view cannot be audited."""


class _ParsedRecordKey:
    """Validated audit metadata decoded from one canonical record key."""

    __slots__ = (
        "accession_number",
        "companyfacts_record_id",
        "fiscal_period",
        "fiscal_year",
        "form",
        "period",
        "submissions_record_id",
        "tag",
        "taxonomy",
        "unit",
    )

    def __init__(
        self,
        *,
        accession_number: str,
        taxonomy: str,
        tag: str,
        unit: str,
        period: date,
        companyfacts_record_id: UUID,
        submissions_record_id: UUID,
        form: str | None,
        fiscal_year: str | None,
        fiscal_period: str | None,
    ) -> None:
        self.accession_number = accession_number
        self.taxonomy = taxonomy
        self.tag = tag
        self.unit = unit
        self.period = period
        self.companyfacts_record_id = companyfacts_record_id
        self.submissions_record_id = submissions_record_id
        self.form = form
        self.fiscal_year = fiscal_year
        self.fiscal_period = fiscal_period


class SecIssuerFundamentalPointInTimeService:
    """Build point-in-time period views for one configured SEC issuer."""

    def __init__(
        self,
        storage: LocalStorage,
        configuration: SecAssetConfiguration | None = None,
    ) -> None:
        self._storage = storage
        self._configuration = configuration or aapl_sec_configuration()
        self._transformation_version = sec_transformation_version(self._configuration)

    @property
    def configuration(self) -> SecAssetConfiguration:
        """Return the immutable SEC issuer configuration used by this service."""
        return self._configuration

    def query(self, request: SecFundamentalQuery) -> SecFundamentalPointInTimeResult:
        """Select the latest publicly available revision for each field and period."""
        self._storage.require_open()
        if request.asset_id != self._configuration.asset_id:
            raise SecFundamentalQueryError(
                "query asset_id does not match the configured SEC issuer"
            )
        observations = self._storage.observations.list(
            asset_id=request.asset_id,
            field_names=_ALLOWED_FIELDS,
            frequency=request.frequency,
            quality=DataQuality.VALID,
            available_to=request.known_at,
            period_end_from=request.start_period_end,
            period_end_to=request.end_period_end,
        )
        candidates = self._eligible_candidates(observations, request)
        selected, superseded, conflicts = self._resolve_revisions(candidates, request)
        periods = self._build_periods(selected, conflicts, request)
        if request.limit is not None:
            periods = periods[-request.limit :]
        result = SecFundamentalPointInTimeResult(
            query=request,
            periods=tuple(periods),
            conflicts=tuple(conflicts),
            has_conflicts=bool(conflicts),
            observations_examined=len(observations),
            observations_eligible=len(candidates),
            observations_selected=sum(len(period.facts) for period in periods),
            observations_superseded=sum(
                fact.superseded_count for period in periods for fact in period.facts
            ),
            periods_returned=len(periods),
            earliest_period_end=periods[0].period_end if periods else None,
            latest_period_end=periods[-1].period_end if periods else None,
            latest_period_complete=periods[-1].is_complete if periods else False,
            traceability_verified=True,
        )
        self._verify_result(result, candidates, superseded)
        return result

    def _eligible_candidates(
        self,
        observations: list[NormalizedObservation],
        request: SecFundamentalQuery,
    ) -> list[SecSelectedFundamentalFact]:
        candidates: list[SecSelectedFundamentalFact] = []
        for observation in observations:
            if not _appears_in_scope(
                observation,
                request,
                configuration=self._configuration,
                transformation_version=self._transformation_version,
            ):
                continue
            if observation.unit != "USD":
                raise MalformedSecFundamentalObservationError(
                    f"SEC observation {observation.observation_id} must use USD"
                )
            if observation.period_end is None:
                raise MalformedSecFundamentalObservationError(
                    f"SEC observation {observation.observation_id} lacks period_end"
                )
            if not _period_in_range(observation.period_end.date(), request):
                continue
            parsed = _parse_record_key(observation)
            _validate_parsed_observation(
                observation,
                parsed,
                configuration=self._configuration,
            )
            candidates.append(_selected_fact(observation, parsed, superseded_count=0))
        return candidates

    def _resolve_revisions(
        self,
        candidates: list[SecSelectedFundamentalFact],
        request: SecFundamentalQuery,
    ) -> tuple[
        list[SecSelectedFundamentalFact],
        int,
        list[SecFundamentalRevisionConflict],
    ]:
        groups: dict[tuple[str, DataFrequency, datetime], list[SecSelectedFundamentalFact]] = (
            defaultdict(list)
        )
        for fact in candidates:
            groups[(fact.field_name, fact.frequency, fact.period_end)].append(fact)

        selected: list[SecSelectedFundamentalFact] = []
        superseded_total = 0
        conflicts: list[SecFundamentalRevisionConflict] = []
        for key in sorted(groups, key=lambda item: (item[2], item[1].value, item[0])):
            if request.ambiguity_policy is SecFundamentalAmbiguityPolicy.REPORT:
                revisions, tied = _partition_equal_availability(groups[key])
                if tied:
                    conflicts.append(_revision_conflict(tied, request))
                    continue
            else:
                revisions = _collapse_equal_availability(groups[key])
            revisions.sort(key=lambda fact: fact.available_at)
            current = revisions[-1]
            superseded_count = len(revisions) - 1
            superseded_total += superseded_count
            selected.append(current.model_copy(update={"superseded_count": superseded_count}))
        if any(fact.available_at > request.known_at for fact in selected):
            raise SecFundamentalTraceabilityError("a selected fact is not known at query time")
        return selected, superseded_total, conflicts

    def _build_periods(
        self,
        selected: list[SecSelectedFundamentalFact],
        conflicts: list[SecFundamentalRevisionConflict],
        request: SecFundamentalQuery,
    ) -> list[SecFundamentalPeriodView]:
        grouped: dict[datetime, list[SecSelectedFundamentalFact]] = defaultdict(list)
        for fact in selected:
            grouped[fact.period_end].append(fact)
        conflicts_by_period: dict[datetime, list[SecFundamentalRevisionConflict]] = defaultdict(
            list
        )
        for conflict in conflicts:
            conflicts_by_period[conflict.period_end].append(conflict)

        all_fields = set(allowed_sec_fundamental_fields())
        periods: list[SecFundamentalPeriodView] = []
        for period_end in sorted(set(grouped) | set(conflicts_by_period)):
            facts = tuple(sorted(grouped.get(period_end, []), key=lambda fact: fact.field_name))
            period_conflicts = conflicts_by_period.get(period_end, [])
            conflict_fields = tuple(sorted({conflict.field_name for conflict in period_conflicts}))
            available = tuple(sorted(fact.field_name for fact in facts))
            missing = tuple(sorted(all_fields - set(available)))
            eligibility_times = [fact.available_at for fact in facts]
            eligibility_times.extend(
                candidate.available_at
                for conflict in period_conflicts
                for candidate in conflict.candidates
            )
            periods.append(
                SecFundamentalPeriodView(
                    period_end=period_end,
                    frequency=request.frequency,
                    facts=facts,
                    conflict_fields=conflict_fields,
                    missing_fields=missing,
                    available_fields=available,
                    is_complete=not missing,
                    latest_available_at=max(eligibility_times),
                )
            )
        return periods

    def _verify_result(
        self,
        result: SecFundamentalPointInTimeResult,
        candidates: list[SecSelectedFundamentalFact],
        superseded_total: int,
    ) -> None:
        candidate_ids = {fact.observation_id for fact in candidates}
        selected_ids: set[UUID] = set()
        for period in result.periods:
            for fact in period.facts:
                if fact.observation_id not in candidate_ids:
                    raise SecFundamentalTraceabilityError(
                        "selected fact is not part of the eligible observation set"
                    )
                if fact.source_id != self._configuration.companyfacts_source_id:
                    raise SecFundamentalTraceabilityError("selected fact has the wrong source")
                if fact.available_at > result.query.known_at:
                    raise SecFundamentalTraceabilityError("selected fact is not point-in-time safe")
                if fact.period_end != period.period_end:
                    raise SecFundamentalTraceabilityError("selected fact period is inconsistent")
                selected_ids.add(fact.observation_id)
        conflict_ids: set[UUID] = set()
        for conflict in result.conflicts:
            if (
                conflict.asset_id != result.query.asset_id
                or conflict.frequency is not result.query.frequency
            ):
                raise SecFundamentalTraceabilityError("conflict does not match the query scope")
            for candidate in conflict.candidates:
                if candidate.observation_id not in candidate_ids:
                    raise SecFundamentalTraceabilityError(
                        "conflict candidate is not part of the eligible observation set"
                    )
                if candidate.source_id != self._configuration.companyfacts_source_id:
                    raise SecFundamentalTraceabilityError("conflict candidate has the wrong source")
                if candidate.available_at > result.query.known_at:
                    raise SecFundamentalTraceabilityError(
                        "conflict candidate is not point-in-time safe"
                    )
                conflict_ids.add(candidate.observation_id)
        if conflict_ids & selected_ids:
            raise SecFundamentalTraceabilityError("conflict candidate was selected as a fact")
        if result.observations_superseded > superseded_total:
            raise SecFundamentalTraceabilityError("superseded count is inconsistent")


def _appears_in_scope(
    observation: NormalizedObservation,
    request: SecFundamentalQuery,
    *,
    configuration: SecAssetConfiguration,
    transformation_version: str,
) -> bool:
    if observation.field_name not in _ALLOWED_FIELDS:
        return False
    if observation.source.source_id != configuration.companyfacts_source_id:
        return False
    if observation.transformation_version == REVENUE_ALIAS_TRANSFORMATION_VERSION:
        if observation.field_name != REVENUE_FIELD_NAME:
            raise MalformedSecFundamentalObservationError(
                "US GAAP revenue alias observation must use fundamental.revenue"
            )
        if configuration.accounting_standard is not SecAccountingStandard.US_GAAP:
            raise MalformedSecFundamentalObservationError(
                "US GAAP revenue alias observation cannot apply to non-US-GAAP issuer"
            )
    elif observation.transformation_version != transformation_version:
        return False
    if observation.quality is not DataQuality.VALID:
        return False
    if observation.frequency is not request.frequency:
        return False
    return observation.available_at <= request.known_at


def _validate_parsed_observation(
    observation: NormalizedObservation,
    parsed: _ParsedRecordKey,
    *,
    configuration: SecAssetConfiguration,
) -> None:
    if parsed.taxonomy != configuration.accounting_standard.value:
        raise MalformedSecFundamentalObservationError(
            "SEC observation taxonomy does not match its configured issuer"
        )
    try:
        definition = resolve_sec_fact_definition(
            observation.field_name,
            taxonomy=parsed.taxonomy,
            tag=parsed.tag,
        )
    except ValueError as error:
        raise MalformedSecFundamentalObservationError(
            f"SEC observation {observation.observation_id} uses an unsupported field"
        ) from error
    if parsed.tag != definition.tag:
        raise MalformedSecFundamentalObservationError(
            f"SEC observation {observation.observation_id} tag does not match its field definition"
        )
    try:
        expected_version = sec_expected_observation_transformation_version(
            taxonomy=parsed.taxonomy,
            field_name=observation.field_name,
            tag=parsed.tag,
            configuration=configuration,
        )
    except SecCompanyFactsNormalizationError as error:
        raise MalformedSecFundamentalObservationError(str(error)) from error
    if observation.transformation_version != expected_version:
        raise MalformedSecFundamentalObservationError(
            f"SEC observation {observation.observation_id} "
            "transformation version does not match its evidence"
        )


SecAaplFundamentalPointInTimeService = SecIssuerFundamentalPointInTimeService


def _period_in_range(period_end: date, request: SecFundamentalQuery) -> bool:
    if request.start_period_end is not None and period_end < request.start_period_end:
        return False
    return request.end_period_end is None or period_end <= request.end_period_end


def _parse_record_key(observation: NormalizedObservation) -> _ParsedRecordKey:
    record_key = observation.source.record_key
    if record_key is None:
        raise MalformedSecFundamentalObservationError("SEC observation record_key is missing")
    try:
        decoded = json.loads(record_key, parse_constant=_reject_json_constant)
    except (json.JSONDecodeError, ValueError) as error:
        raise MalformedSecFundamentalObservationError(
            "SEC observation record_key must be strict JSON"
        ) from error
    if not isinstance(decoded, Mapping) or not all(isinstance(key, str) for key in decoded):
        raise MalformedSecFundamentalObservationError("SEC record_key must be a JSON object")
    fields = frozenset(decoded)
    missing = _REQUIRED_RECORD_KEY_FIELDS - fields
    unknown = fields - _REQUIRED_RECORD_KEY_FIELDS - _OPTIONAL_RECORD_KEY_FIELDS
    if missing:
        names = ", ".join(sorted(missing))
        raise MalformedSecFundamentalObservationError(
            f"SEC record_key is missing required fields: {names}"
        )
    if unknown:
        names = ", ".join(sorted(unknown))
        raise MalformedSecFundamentalObservationError(
            f"SEC record_key contains unsupported fields: {names}"
        )

    companyfacts_record_id = _uuid_value(decoded, "companyfacts_record_id")
    if companyfacts_record_id != observation.raw_record_id:
        raise MalformedSecFundamentalObservationError(
            "companyfacts_record_id does not match observation.raw_record_id"
        )
    period = _date_value(decoded, "period")
    if observation.period_end is None or period != observation.period_end.date():
        raise MalformedSecFundamentalObservationError(
            "record_key period does not match observation.period_end"
        )
    unit = _string_value(decoded, "unit")
    if unit != observation.unit:
        raise MalformedSecFundamentalObservationError(
            "record_key unit does not match observation.unit"
        )
    return _ParsedRecordKey(
        accession_number=_string_value(decoded, "accession_number"),
        taxonomy=_string_value(decoded, "taxonomy"),
        tag=_string_value(decoded, "tag"),
        unit=unit,
        period=period,
        companyfacts_record_id=companyfacts_record_id,
        submissions_record_id=_uuid_value(decoded, "submissions_record_id"),
        form=_optional_string(decoded, "form"),
        fiscal_year=_optional_fiscal_year(decoded.get("fiscal_year")),
        fiscal_period=_optional_string(decoded, "fiscal_period"),
    )


def _selected_fact(
    observation: NormalizedObservation,
    parsed: _ParsedRecordKey,
    *,
    superseded_count: int,
) -> SecSelectedFundamentalFact:
    return SecSelectedFundamentalFact(
        observation_id=observation.observation_id,
        raw_record_id=observation.raw_record_id,
        field_name=observation.field_name,
        value=observation.value,
        unit=observation.unit,
        frequency=observation.frequency,
        period_start=observation.period_start,
        period_end=observation.period_end,
        available_at=observation.available_at,
        normalized_at=observation.normalized_at,
        accession_number=parsed.accession_number,
        taxonomy=parsed.taxonomy,
        tag=parsed.tag,
        form=parsed.form,
        fiscal_year=parsed.fiscal_year,
        fiscal_period=parsed.fiscal_period,
        source_id=observation.source.source_id,
        record_key=observation.source.record_key or "",
        superseded_count=superseded_count,
    )


def _collapse_equal_availability(
    revisions: list[SecSelectedFundamentalFact],
) -> list[SecSelectedFundamentalFact]:
    collapsed, tied = _partition_equal_availability(revisions)
    if tied:
        raise AmbiguousSecFundamentalRevisionError(
            "SEC revisions with equal available_at disagree semantically"
        )
    return collapsed


def _partition_equal_availability(
    revisions: list[SecSelectedFundamentalFact],
) -> tuple[list[SecSelectedFundamentalFact], list[SecSelectedFundamentalFact]]:
    by_time: dict[datetime, list[SecSelectedFundamentalFact]] = defaultdict(list)
    for revision in revisions:
        by_time[revision.available_at].append(revision)

    collapsed: list[SecSelectedFundamentalFact] = []
    tied_revisions: list[SecSelectedFundamentalFact] = []
    for available_at in sorted(by_time):
        tied = by_time[available_at]
        if len({item.semantic_identity() for item in tied}) > 1:
            tied_revisions.extend(tied)
        else:
            collapsed.append(tied[0])
    return collapsed, tied_revisions


def _revision_conflict(
    tied: list[SecSelectedFundamentalFact],
    request: SecFundamentalQuery,
) -> SecFundamentalRevisionConflict:
    ordered = tuple(sorted(tied, key=lambda item: (item.available_at, item.observation_id)))
    anchor = ordered[0]
    return SecFundamentalRevisionConflict(
        asset_id=request.asset_id,
        source_id=anchor.source_id,
        frequency=anchor.frequency,
        field_name=anchor.field_name,
        period_end=anchor.period_end,
        tied_available_at=tuple(sorted({item.available_at for item in ordered})),
        candidates=tuple(item.model_copy(update={"superseded_count": 0}) for item in ordered),
    )


def _reject_json_constant(value: str) -> object:
    raise ValueError(f"non-standard JSON constant is not allowed: {value}")


def _string_value(mapping: Mapping[str, object], name: str) -> str:
    value = mapping.get(name)
    if not isinstance(value, str) or not value.strip():
        raise MalformedSecFundamentalObservationError(
            f"SEC record_key field {name!r} must be a non-empty string"
        )
    return value.strip()


def _optional_string(mapping: Mapping[str, object], name: str) -> str | None:
    value = mapping.get(name)
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip():
        raise MalformedSecFundamentalObservationError(
            f"SEC record_key field {name!r} must be a non-empty string when present"
        )
    return value.strip()


def _optional_fiscal_year(value: object) -> str | None:
    if value is None:
        return None
    if isinstance(value, bool):
        raise MalformedSecFundamentalObservationError("fiscal_year must not be boolean")
    if isinstance(value, int):
        return str(value)
    if isinstance(value, str) and value.strip():
        return value.strip()
    raise MalformedSecFundamentalObservationError(
        "fiscal_year must be a non-empty string or integer when present"
    )


def _uuid_value(mapping: Mapping[str, object], name: str) -> UUID:
    value = _string_value(mapping, name)
    try:
        return UUID(value)
    except ValueError as error:
        raise MalformedSecFundamentalObservationError(
            f"SEC record_key field {name!r} must be a UUID"
        ) from error


def _date_value(mapping: Mapping[str, object], name: str) -> date:
    value = _string_value(mapping, name)
    try:
        return date.fromisoformat(value)
    except ValueError as error:
        raise MalformedSecFundamentalObservationError(
            f"SEC record_key field {name!r} must be an ISO date"
        ) from error


def _is_utc(value: datetime) -> bool:
    return value.tzinfo is not None and value.utcoffset() == UTC.utcoffset(value)
